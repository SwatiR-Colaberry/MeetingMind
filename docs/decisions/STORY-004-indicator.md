# STORY-004 — indicator decisions

Requirement: REQ-019 (sharpened 2026-11-30): four states — recording, paused, transcribing,
off — repeated in the private alert when the tray is out of sight (SCENARIOS C3).

Decided with the user on 2026-12-07.

## Design (proposed, accepted)

- Python works out one indicator state from what is really happening: a meeting capturing →
  recording; a meeting paused → paused; a transcription job running → transcribing; otherwise
  off. Recording wins over paused, and paused over transcribing, so a live call is never
  hidden behind a background job.
- The watcher writes the state to `<data dir>/indicator.json` (atomic replace) every tick, with
  the time it was written, so the app can tell a fresh state from a stale one.
- Every change of state writes one audit line, `indicator.changed`, with the old state, new
  state and timestamp (criterion 3). No meeting titles or names go into it.
- The menu-bar app reads the file every second (like the notification outbox), sets the icon
  and the menu's status line, and logs each change it shows.
- **Stale or unreadable file → "state unknown" warning, never "off".** If the watcher dies,
  the app cannot prove capture stopped, so it must not claim it did.

## D1 — criterion 2 (transcription) waits for a real transcriber

Question: no transcriber exists yet (STORY-006/008). How should criterion 2 be handled?
Answer: build the "transcribing" state and the hook a transcriber calls (start/end), prove it
with a test-only fake job, and **leave criterion 2 false** until a real transcriber calls the
hook. Same pattern as STORY-003 D2.

## D2 — look of the states

Question: how should the four states look in the menu bar?
Answer: only recording is coloured.

| State        | Icon                                  | Menu line                  |
|--------------|---------------------------------------|----------------------------|
| recording    | red filled record circle              | "● Recording"              |
| paused       | pause circle (template)               | "Paused: not recording"    |
| transcribing | text bubble (template)                | "Transcribing on this Mac" |
| off          | waveform (template), as before        | "Watching for calls"       |
| unknown      | warning triangle                      | "State unknown (see log)"  |

## D3 — mirror in the private alert only when the icon is hidden

Question: when should the screen-share-safe badge repeat the state?
Answer: only when the menu-bar icon is hidden (the existing hidden-icon check: full menu bar
or notch), and only while the state is not "off".

## D4 — the indicator must keep updating while a message window is open (found in the demo)

Found on 2026-12-07 in the live demo: with the hidden-icon window open, the app showed no
state change at all. The windows use `NSAlert.runModal()`, which runs the main loop in modal
mode, and the outbox/indicator timer was scheduled for the default mode only.

Measured on this Mac, app launched from a shell, icon forced hidden, "recording" written every
second for 12 s with the window open:

| Build          | Result                                             |
|----------------|----------------------------------------------------|
| without fix    | never shown (no "indicator shown", no badge)       |
| with fix       | shown within 1 s, badge shown                      |

Fix: the timer is also added to the `.common` run-loop modes (one line in menubar.swift). It
also keeps STORY-003 notifications flowing while a window is open (same timer).

Question: the automated test does not reproduce the freeze (launched from the Python test
harness, the timer keeps firing even without the fix; the first-launch message did not freeze
it from a shell either). Spend more time making the test reproduce it, or record it honestly?
Answer (user): keep the fix and the test as a behaviour guard, and record here that the bug and
the fix were proven by the manual measurement, not by an automated test.

## Real-app check (2026-12-07, after the close)

The first try showed no red icon. Cause: `build/MeetingMind.app` was built on 2026-12-04, before
the STORY-004 Swift code, and was never rebuilt; the binary had none of the indicator strings.
The automated tests compile the Swift source on their own, so they passed without touching
`build/`. The code was fine; nothing in STORY-004 changed.

After `scripts/build_menubar.sh`, `lsregister -f build/MeetingMind.app` (a new bundle is not
known to macOS until registered, and `tccutil` refuses it) and `tccutil reset ScreenCapture`:

| Check                                   | Result                                                  |
|-----------------------------------------|---------------------------------------------------------|
| 20 s `record --mic-only`, twice         | icon `record.circle.fill` (red) within 1 s, back to `waveform` within 1 s of stop; seen by the user |
| real Zoom call (user alone)             | detected, "detected a call" alert, capture started, indicator `recording`; call ended → meeting ended (415 s), indicator `off` |
| `indicator.json` during a screen share  | always under 2.2 s old, never "unknown"                 |
| badge                                   | not checked: the menu bar icon was visible, so no badge is expected |

All test meetings from this check were deleted with `meetingmind delete`.

## Open item (found 2026-12-07)

**A manual `record` is saved as platform "discord" unless `--platform` is given**
(`runner.py`, `--platform` default). The meeting list then names Discord for a recording that
had nothing to do with it. Harmless for capture; misleading in the record. Fix when a story
touches manual recording: a neutral "manual" platform, or make `--platform` required.
