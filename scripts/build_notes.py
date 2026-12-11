"""Build Notes page helper for /close-story: an outline of the page, a check before publishing,
and the header numbers from .colaberry/progress.json.

The Build Notes artifact is a small shell (index.html) plus style.css, app.js and one file per
tab (tabs/<tab>.html), kept in docs/build-notes/; see docs/build-notes-map.md. The tabs grow with
every story, so a close-out reads this outline instead and edits only the spots it changes.

    python3 scripts/build_notes.py outline docs/build-notes   # header, banner, releases, stories per tab
    python3 scripts/build_notes.py check docs/build-notes     # balanced HTML + the stories agree everywhere
    python3 scripts/build_notes.py tiles .colaberry/progress.json   # acceptance count and one line per started story

An edit script imports replace_once() so a stale anchor fails loudly instead of silently
not matching. Reads only the files it is given; writes nothing.
"""
from __future__ import annotations

import json
import re
import sys
from html import unescape
from html.parser import HTMLParser
from pathlib import Path

TABS = ("business", "how", "files", "errors", "reliability", "architecture")
# Tabs with no stories (the Project guide): checked for balanced HTML only.
PLAIN_TABS = ("guide",)
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
GROUP_HEAD = re.compile(r'<div class="group-head" id="(?P<tab>[a-z]+)-(?P<key>s\d{3}|s[A-Z]\d{2}|sup)">(?P<rest>.*?)</div>')
GH_STATE = re.compile(r'<span class="gh-state(?P<new> new)?">(?P<state>.*?)</span>')
JUMP = re.compile(r'<button type="button" class="jump(?P<new> new)?" data-target="(?P<target>[a-z]+-(?:s\d{3}|s[A-Z]\d{2}|sup))">')
RELEASE = re.compile(r"\{ id: '(?P<id>\w+)', name: '(?P<name>[^']*)', stories: \[(?P<stories>[^\]]*)\] \}")
STAT = re.compile(r'<div class="stat-value[^"]*">(?P<value>.*?)</div>\s*<div class="stat-label">(?P<label>.*?)</div>', re.S)


def replace_once(text: str, old: str, new: str, count: int = 1) -> str:
    """Replace `old` with `new`, failing unless `old` occurs exactly `count` times."""
    found = text.count(old)
    if found != count:
        raise ValueError(f"expected {count} match(es), found {found}: {old[:90]!r}")
    return text.replace(old, new)


def _plain(html: str) -> str:
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", "", html))).strip()


def _line(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def story_blocks(tab_html: str) -> list[dict]:
    """Each story's group in a tab file, in page order, with its line range and state."""
    heads = list(GROUP_HEAD.finditer(tab_html))
    total = tab_html.count("\n") + 1
    blocks = []
    for i, m in enumerate(heads):
        end = _line(tab_html, heads[i + 1].start()) - 1 if i + 1 < len(heads) else total
        state = GH_STATE.search(m.group("rest"))
        blocks.append({
            "id": f'{m.group("tab")}-{m.group("key")}',
            "key": m.group("key"),
            "lines": (_line(tab_html, m.start()), end),
            "state": _plain(state.group("state")) if state else "",
            "newest": bool(state and state.group("new")),
        })
    return blocks


def releases(app_js: str) -> list[tuple[str, str, list[str]]]:
    """The RELEASES list in app.js: (id, name, story numbers) in page order."""
    block = re.search(r"var RELEASES = \[(.*?)\];", app_js, flags=re.S)
    return [(m.group("id"), m.group("name"), re.findall(r"'(\w+)'", m.group("stories")))
            for m in RELEASE.finditer(block.group(1) if block else "")]


def outline(page: Path) -> str:
    shell = (page / "index.html").read_text()
    out = [f"Build Notes page in {page}"]
    for name in ["index.html", "style.css", "app.js"] + [f"tabs/{t}.html" for t in TABS + PLAIN_TABS]:
        p = page / name
        out.append(f"  {name:<24} {len(p.read_text().splitlines()) if p.exists() else 0:>5} lines")
    out.append("Header tiles (index.html):")
    for m in STAT.finditer(shell):
        out.append(f"  {_plain(m.group('value')):<10} {_plain(m.group('label'))[:110]}")
    banner = re.search(r'<div class="live-note"><span><strong>(.*?)</strong>', shell)
    out.append(f"Newest banner: {_plain(banner.group(1)) if banner else '(none)'}")
    commit = re.search(r"/commit/([0-9a-f]{7,40})", shell)
    out.append(f"Footer commit: {commit.group(1) if commit else '(none)'}")
    app_js = page / "app.js"
    out.append("RELEASES (app.js):")
    for rel_id, name, stories in releases(app_js.read_text() if app_js.exists() else ""):
        out.append(f"  {rel_id:<4} {name}: {' '.join(stories)}")
    for tab in TABS:
        p = page / "tabs" / f"{tab}.html"
        if not p.exists():
            out.append(f"tabs/{tab}.html: MISSING")
            continue
        html = p.read_text()
        out.append(f"tabs/{tab}.html stories (lines, state):")
        out.append("  " + "  ".join(
            f'{b["key"]}{"*" if b["newest"] else ""} {b["lines"][0]}-{b["lines"][1]}' for b in story_blocks(html)))
        if tab == "how":
            pill = re.search(r'<span class="pill">(\d+) / (\d+) passing</span>', html)
            out.append(f"  test pill: {pill.group(1)}/{pill.group(2)}" if pill else "  test pill: (none)")
        if tab == "architecture":
            numbers = [int(n) for n in re.findall(r'<span class="item-marker">(\d+)</span>', html)]
            out.append(f"  last question number: {max(numbers) if numbers else 0}")
    out.append("(* = marked newest; copy the newest story's block as the pattern: sed -n '<from>,<to>p' tabs/<tab>.html)")
    return "\n".join(out)


class _Balance(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, int]] = []
        self.problems: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag not in VOID:
            self.stack.append((tag, self.getpos()[0]))

    def handle_endtag(self, tag):
        if tag in VOID:
            return
        if not self.stack:
            self.problems.append(f"line {self.getpos()[0]}: </{tag}> closes nothing")
            return
        open_tag, line = self.stack[-1]
        if open_tag != tag:
            self.problems.append(f"line {self.getpos()[0]}: </{tag}> but <{open_tag}> from line {line} is open")
            if any(t == tag for t, _ in self.stack):  # recover: close up to the matching tag
                while self.stack and self.stack[-1][0] != tag:
                    self.stack.pop()
                self.stack.pop()
            return
        self.stack.pop()


def balance_problems(html: str) -> list[str]:
    parser = _Balance()
    parser.feed(html)
    parser.close()
    return parser.problems + [f"<{t}> from line {line} never closed" for t, line in parser.stack]


def check(page: Path) -> list[str]:
    """Every problem found; an empty list means the page is fine to publish."""
    problems = []
    files = {"index.html": page / "index.html", **{f"tabs/{t}.html": page / "tabs" / f"{t}.html" for t in TABS + PLAIN_TABS}}
    texts = {}
    for name, path in files.items():
        if not path.exists():
            problems.append(f"{name}: missing")
            continue
        texts[name] = path.read_text()
        # the shell's first line is the host's skeleton (<html><head>…<body>), closed by the host
        html = texts[name]
        if name == "index.html":
            html = re.sub(r"^<!doctype html><html><head>.*?</head><body>", "", html, flags=re.I | re.S)
            html = html.replace("</body></html>", "")
        problems += [f"{name}: {p}" for p in balance_problems(html)]
    stories = {}
    for tab in TABS:
        html = texts.get(f"tabs/{tab}.html")
        if html is None:
            continue
        blocks = story_blocks(html)
        stories[tab] = [b["key"] for b in blocks]
        targets = [m.group("target") for m in JUMP.finditer(html)]
        ids = {b["id"] for b in blocks}
        problems += [f"tabs/{tab}.html: jump to {t} has no story group" for t in targets if t not in ids]
        problems += [f"tabs/{tab}.html: story {b['id']} has no jump button" for b in blocks if b["id"] not in targets]
        if sum(1 for m in JUMP.finditer(html) if m.group("new")) > 1:
            problems.append(f"tabs/{tab}.html: more than one jump button marked new")
    if stories:
        first = next(iter(stories.values()))
        problems += [f"tabs/{tab}.html: stories differ from tabs/{TABS[0]}.html: {sorted(set(keys) ^ set(first))}"
                     for tab, keys in stories.items() if set(keys) != set(first)]
        app_js = page / "app.js"
        listed = {k for _, _, ks in releases(app_js.read_text()) for k in ks} if app_js.exists() else set()
        problems += [f"app.js: STORY-{k[1:]} is in the tabs but in no release" for k in first
                     if k != "sup" and k[1:] not in listed]
    return problems


def tiles(progress_path: Path) -> str:
    """Header numbers from progress.json: the repo's claim (passed flags) beside the portal's state."""
    data = json.loads(progress_path.read_text())
    lines, done, total = [], 0, 0
    for story in data.get("stories", []):
        crit = story.get("criteria", [])
        passed = sum(1 for c in crit if c.get("passed"))
        state = (story.get("verification") or {}).get("state") or "unknown"
        if passed or state not in ("not_started", "unknown"):
            done += passed
            total += len(crit)
            lines.append(f"  {story['id']}  {passed}/{len(crit)} claimed  portal: {state}")
    head = f"Acceptance (started stories): {done}/{total} claimed across {len(lines)} stories"
    return "\n".join([head] + lines)


def main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[1] not in ("outline", "check", "tiles"):
        print(__doc__.strip().split("\n\n")[2])
        return 2
    page = Path(argv[2])
    if not page.exists():
        print(f"not found: {page}")
        return 2
    if argv[1] == "tiles":
        print(tiles(page))
        return 0
    if argv[1] == "outline":
        print(outline(page))
        return 0
    problems = check(page)
    for p in problems:
        print(p)
    print("check: ok" if not problems else f"check: {len(problems)} problem(s)")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
