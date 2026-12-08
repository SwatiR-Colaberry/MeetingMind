# STORY-007 — Manual transcript correction and audio replay (REQ-021)

## Q45: Where does the correction screen live?

**Decision (user, 2026-12-08): a local web page.** A small Python server (standard library only)
serves a Meeting Details page for one meeting. On the page:

- every transcript line has a ▶ button that plays that line's audio;
- clicking a line makes its text editable;
- Save stores the edits.

It is opened by a runner command for now; a menu-bar item can open the same page later, and the
STORY-018 dashboard (Meeting Details workspace) can reuse it.

Options considered:

| Option | What it needs | Why not / why |
|---|---|---|
| **Local web page** (chosen) | Python standard library `http.server`; the browser plays the audio | No new dependency and no Swift rebuild (the menu-bar app stays untouched); the browser gives text selection, editing and audio playback for free; reusable by STORY-018 |
| Native window in the menu-bar app | A large SwiftUI addition | Every change needs a rebuild and a Screen & System Audio permission reset; slower to iterate |
| Command line only | Nothing | Does not really let a user "select a segment and correct the transcript" |

**Safety of the local server:**

- It listens on `127.0.0.1` only, never on the network.
- Each start makes a random one-time token; every request must carry it, so another web page
  open in the browser cannot read the audio or write the transcript.
- Audio is decrypted in memory for the one line being played and sent as WAV; decrypted audio is
  never written to disk.

**How corrections are stored:**

- A corrected line keeps what speech-to-text heard as `original_text` next to the new `text`, so
  a human edit and the machine's output stay distinguishable (guardrail: tell what was said
  apart from what was generated).
- The corrected transcript is saved through the existing `transcript.save()` (written aside,
  audited, then moved into place).
- Each changed line writes one `transcript.corrected` audit entry: the line's times, speaker, and
  sha256 of the text before and after (not the words themselves, as `transcript.saved` does).
  Saving the same edits again adds nothing.

**Failure paths (from the story):**

- Audio fails to replay (missing or damaged file, wrong key, time not recorded): the line shows
  a clear message; its text can still be edited.
- Corrections are not saved: the edits stay on the page, an error is shown, and a
  `transcript.save_failed` audit entry is written.
- The interface does not allow text selection: a test checks that every line is selectable and
  editable.

## Q46: The STORY-005 "no network code" guard and the local server

**Decision (user, 2026-12-08): one named, local-only exception, listed in the transparency
report.** The STORY-005 test that keeps "nothing leaves this computer" honest fails on any
network import. The review server needs `http.server` (to listen) and `urllib.parse` (to split
URL strings). Both are allowed in `review_server.py` only, as those exact import lines; any
client import (`http.client`, `urllib.request`, `requests`, ...) anywhere still fails the test.

- A new local flow, `transcript-review`, is in `meetingmind/data_processing.py` and the
  regenerated `docs/DATA_PROCESSING.md`, so the user sees this server in the report.
- A test checks that the flow is listed and that the server binds to `127.0.0.1` only.
- Files outside STORY-007 changed, with the user's approval: `meetingmind/data_processing.py`,
  `tests/test_data_processing.py`, `docs/DATA_PROCESSING.md`.

## Build choices for the `review` command (Claude, step 6; not user questions)

- **It stops by itself after 30 minutes unused** (`--idle-minutes` changes it). Only requests
  that carry the key count as use, so a refused request cannot keep the port open. While the
  page has unsaved edits, typing sends a ping at most once a minute, so a long correction
  session is not cut off as "unused" (found in the close-out review). If it stops anyway, the
  page keeps the edits and says to copy them before closing.
- **The link, which holds the key, is printed only when no browser could open it.** It goes to
  the user's own terminal and never into the request log.
- **A missing meeting or transcript is an error before any port opens.** A meeting still
  being recorded points to `python3 -m meetingmind live`.
