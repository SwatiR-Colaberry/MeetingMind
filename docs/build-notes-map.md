# Build Notes page: map for story close-outs

The Build Notes artifact (https://claude.ai/code/artifact/ec8129d6-dd58-45a1-a8aa-6d38d90140e3) is the
plain-English build report that `/close-story` (`.claude/skills/close-story/SKILL.md`) updates at the
end of each story. Its source lives in `docs/build-notes/`, so every change is in git. It is a small
shell plus one file per tab, so a close-out reads a short outline and edits only what it changes.

## What lives where

| File in `docs/build-notes/` | Holds | Changes at a story close |
|---|---|---|
| `index.html` | Title, header tiles (acceptance, tests, phase, one tile per story), the "Newest" banner, tab buttons, empty tab panels, footer | Always: tiles, banner, footer |
| `style.css` | All the page's CSS (one release colour per `data-release`: cc, r0 to r9, sup) | Rarely |
| `app.js` | Loads the tabs (3 tries each), then folding, tabs, charts and links. Holds `RELEASES` (mirrors `.colaberry/plan.json`) | Only if the plan's releases change |
| `tabs/business.html` | Mission, roadmap of releases, then one group per story | Always |
| `tabs/how.html` | Whole-suite proof panel (test pill, "Latest run"), then per story: flow chart, steps, proof | Always |
| `tabs/files.html` | One file table per story | Always |
| `tabs/errors.html` | Every bug found and fixed, per story | Always |
| `tabs/reliability.html` | Fails when / retries / recovery / not handled, per story | Always |
| `tabs/architecture.html` | Numbered design questions, per story | Always (numbering continues) |
| `tabs/guide.html` | Tools, and explain-it questions (G1, G2 ...). No stories; `check` only balances its HTML | When a tool or headline fact changes |

Each story is a group in every story tab, in build order, before the Supporting group (`<tab>-sup`):

```html
<div class="group-head" id="<tab>-sNNN"><span class="gh-id">STORY-NNN</span><span class="gh-title">…</span><span class="gh-state new">Newest &middot; closed <date> &middot; N/N claimed</span></div>
<div class="storyblock" data-release="rN"> … </div>
```

(The Architecture tab puts a `<div class="rows">` of numbered `<details class="item">` after the head
instead of a storyblock.) Each tab's jump bar has one button per story (`data-target="<tab>-sNNN"`);
the newest story's button and `gh-state` carry `new`. The script folds groups by release using
`RELEASES` in `app.js`.

## Tools: `scripts/build_notes.py`

- `outline docs/build-notes`: header tiles, banner, footer commit, `RELEASES`, each story's line range
  per tab (newest marked `*`), the test pill and the last architecture number.
- `check docs/build-notes`: balanced HTML in the shell and every tab, the same stories in all six story
  tabs, every jump button pointing at a group and back, at most one newest jump per tab, every story in
  a release. Exit 0 means safe to publish.
- `tiles .colaberry/progress.json`: acceptance count and one line per started story, repo claim beside
  the portal's state.
- `replace_once(text, old, new)`: import it in a scratch edit script so a stale anchor fails loudly.

## Close-out steps (step 5 of `/close-story`)

1. **Sync.** `Artifact status` (or `read`) on the URL. If someone published a newer version elsewhere,
   merge it into `docs/build-notes/` before editing.
2. **Outline.** `outline` and `tiles` as above.
3. **Pattern.** For each tab, `sed -n '<from>,<to>p' docs/build-notes/tabs/<tab>.html` on the newest
   story's range. That block is the template.
4. **Stale text.** `grep -n` the tabs for wording this story makes untrue ("not yet", the feature name).
5. **Edit.** One scratch script using `replace_once`, or Edit calls:
   - `index.html`: tiles, the story's tile, banner (previous entry becomes "Earlier, …"), footer commit and date.
   - Previous newest story: in every tab its `gh-state` and jump button lose `new`; its state becomes
     what `progress.json` says (for example `Verified &middot; 3/3`).
   - This story, every tab: a jump button (with `new`) before the Supporting button, and its group
     inserted before `<div class="group-head" id="<tab>-sup">`.
   - `tabs/how.html`: the test pill and "Latest run".
   - `tabs/architecture.html`: number new questions after the last number.
6. **Check.** `python3 scripts/build_notes.py check docs/build-notes` must print `check: ok`.
7. **Publish.** `Artifact` with `file_path` = `docs/build-notes/index.html`, `root` = `docs/build-notes`,
   `files` = only the changed files (plus `url` from a new session). Then commit `docs/build-notes/`.

## Viewing locally

The tabs are fetched, so serve the folder: `python3 -m http.server 8031 --bind 127.0.0.1 -d docs/build-notes`,
then open `http://127.0.0.1:8031/`.
