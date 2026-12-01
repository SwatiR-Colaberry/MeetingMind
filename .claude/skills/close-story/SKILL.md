---
name: close-story
description: Close out a finished MeetingMind story - review the code for bugs and gaps, fix each with a test, run all tests and the secrets scan, update progress.json, the story file and enrichment, commit and push with the Story trailer, then write the story into every tab of the Build Notes artifact. Use when a story's build is finished or the user says "close STORY-nnn".
argument-hint: STORY-nnn
---

The story to close is $ARGUMENTS. If no story id was given, stop and ask which story.

Work in this order. Stop and ask before anything that edits `.colaberry/plan.json` by hand,
touches another story's files, deletes data, or talks to a real outside system in a way that
cannot be undone (sending, posting, recording people).

## 1. Review: bugs and gaps

Read first: `docs/stories/$ARGUMENTS.md` (every acceptance criterion), the story in
`.colaberry/plan.json` (`acceptance`, `failure_paths`, `task_guidance`, `fulfills`) and each
requirement it fulfils in `docs/REQUIREMENTS.md`.

Then review every file changed for this story (`git diff origin/main` plus untracked files;
if the story is already pushed, the commits that name it: `git log --grep "Story: $ARGUMENTS"`).
Four lenses, each one a separate pass:

1. **Correctness bugs.** Wrong logic, off-by-one, bad edge cases (empty, missing, duplicate,
   very large, unicode, time zones), race conditions, wrong error message.
2. **The CLAUDE.md rules.** Every external call has an explicit timeout and capped retries;
   every side effect is idempotent (run it twice: no duplicate); no empty or silent `catch`
   (`.catch(() => null)`, `except: pass`); no secrets in code, logs or commits.
3. **Criteria gaps.** Build a table: criterion -> code that does it -> test that proves it.
   A criterion with no code or no test is a gap, not a pass.
4. **Failure-path gaps.** Each `failure_paths` entry in the plan must have handling code and a
   test. Each must fail loudly and recoverably, never quietly.

Prove each suspected bug before fixing it: write the failing test (or a reproduction) first.
For a large diff, also run `/code-review` on it and verify each of its findings the same way.

## 2. Fix and test

- Fix what the review proved, each with a test. Keep each fix small and reversible.
- Run everything; all must pass:
  - `node --test` (JavaScript tests in `tests/*.test.mjs`; not `node --test tests/`, which runs nothing on Node 24)
  - `python3 -m unittest discover -s tests -q` (Python tests), plus any suite the story added (pytest, etc.)
  - `python3 scripts/scan_secrets.py` must end `clean`
- Run a short demo of each acceptance criterion where it can be run, and keep its output for
  the Build Notes proof panel. Use made-up data; never record a real person or real meeting.

## 3. Repo records

- `.colaberry/progress.json`: for this story set each criterion's `passed` to what is really
  true, fill `files_touched` and `tests_added`, write `notes` (what was checked, what is not).
  Do not touch the `verification` block or add criteria.
- `docs/stories/$ARGUMENTS.md`: tick only the criteria that pass.
- `.colaberry/enrichment/$ARGUMENTS.json`: facts, decisions and limits, each with evidence that
  is a committed file; `projectTruthBaseRevision` as in `.colaberry/manifest.json`. Copy the
  shape of `.colaberry/enrichment/STORY-000.json`.
- `command-center/data-model.json` if the story changed the data model.
- Any doc the story made untrue (`grep -rn` for the feature's name in `docs/`).

## 4. Commit and push

Stage explicit paths only (never `git add -A`; no `.env`, no `tmp/`). Commit as
`$ARGUMENTS: <what was done>` with `Story: $ARGUMENTS` on its own line. Push to `origin main`.

## 5. Build Notes artifact

The page is https://claude.ai/code/artifact/ec8129d6-dd58-45a1-a8aa-6d38d90140e3 and its
source is `docs/build-notes/`. Follow `docs/build-notes-map.md` ("Close-out steps"). In short:

1. `Artifact` `status` with the URL. If a newer version was published from elsewhere,
   `read` it and merge those edits into `docs/build-notes/` first.
2. `python3 scripts/build_notes.py outline docs/build-notes` and
   `python3 scripts/build_notes.py tiles .colaberry/progress.json`. Do not read the tabs whole.
3. For each tab, view only the newest story's block (`sed -n '<from>,<to>p'`) and copy its pattern.
4. Add this story to all six story tabs, with what really happened:
   - **Business**: Solves / For / So that, and the repo-claim vs portal badge.
   - **How it works**: Mermaid chart plus hand-drawn SVG fallback, numbered steps, a proof
     panel with the test and demo output. Update the whole-suite pill and "Latest run".
   - **Files created**: every file added or changed, one line each on what it is for.
   - **Errors made**: every bug the review found and fixed (what happened, why it mattered,
     how it was fixed). If none, say the review found none.
   - **Reliability**: fails when / retries / recovery / not handled.
   - **Architecture**: new design questions, numbered after the last number in the outline.
     Every question in `docs/decisions/$ARGUMENTS*.md` (the user's own questions during the
     build) becomes one design question here, with its full answer, the options weighed and
     the user's decision. Also add each decision to the enrichment `decisions`, and stage the
     decisions file in the step 4 commit.
   - **Project guide**: only if a tool or a headline fact changed.
5. Header in `index.html`: acceptance and test tiles, phase, a tile for this story, the
   "Newest" banner (the previous entry becomes "Earlier, ..."), footer commit and date. The
   previous newest story loses its `new` class in every tab.
6. Fix any earlier text this story made untrue (`grep -n` in the tabs).
7. `python3 scripts/build_notes.py check docs/build-notes` must print `check: ok`.
8. Publish with `file_path` = `docs/build-notes/index.html`, `root` = `docs/build-notes`, and
   `files` = only the changed files. Same file path keeps the same link; from a new session
   pass `url` too.
9. Commit the page change (`docs/build-notes/`) with the same `Story: $ARGUMENTS` trailer and push.

## 6. Report back

- What the review found and fixed (each with its test), and any gap left open.
- Test counts and the scan result.
- Which records and which Build Notes tabs changed, with the artifact link.
- The commit sha(s).
- Your confidence (%) that every criterion truly passes, and what would raise it.
- Anything that needs the user's decision or a change in the portal.
