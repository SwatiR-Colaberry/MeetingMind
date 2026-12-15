# STORY-L01 — Tell calls apart: rejoined calls stay one meeting, back-to-back calls are separate

As a user who sometimes drops out of a call by mistake and often has back-to-back meetings, I want MeetingMind to keep a rejoined call as one meeting and start a new meeting for a different call, so that each transcript and summary covers exactly one call.

**Release:** r1 · Real-Time Transcription (after STORY-008)
**Owner:** User
**Blocked by:** STORY-008
**Local story:** the portal refused it (the build already has 60 stories; the cap is 50), so it
lives only in this repo. It is not in `.colaberry/plan.json` or `progress.json` and the
platform does not count it. Track it here and in `docs/STORIES.md`.

## The requirement this satisfies

- **REQ-001** (Functional, must): detect when a meeting starts. Sharpened 2026-12-10: one
  meeting per call, told apart by its meeting code where one can be seen.

## How to build it

The rule: **the microphone decides when a call stops; the meeting code decides which call it is.**
Read only the call code from the call app's window title (`Meet - abc-defg-hij`, a Discord voice
room) through `CGWindowListCopyWindowInfo`. Screen-capture access is already granted, so no new
permission is needed. Keep the last code seen while the microphone is in use; a hidden code
(another tab in front) is "unknown", not a change. Same code within 5 minutes: same meeting, with
a `left and rejoined` gap. Different code: new meeting. No code (Zoom today): the current
end-delay rule, plus merging afterwards.

Research and evidence: `docs/decisions/STORY-046-manual-record.md`, Q8 (probes 1 and 2).

## Failure paths you must handle

- The Meet tab is not in front for the whole call (no code ever seen): fall back to the time rule.
- The window title cannot be read (permission withdrawn): fall back to the time rule and log it.
- A merge of two meetings fails half way: neither meeting is changed.

## Acceptance — your stop condition

- [x] Given I am in a Google Meet call, when I leave and rejoin the same meeting code within 5 minutes, then it stays one meeting with a gap marked "left and rejoined" (since 2026-12-15: the recording closes 20 s after the call's last sign of life, about 35 s after leaving on a real Meet call, and the rejoin is merged into it automatically; a rejoin inside the 20 s simply carries on)
- [x] Given I leave a Google Meet call, when I join a meeting with a different code, even seconds later, then a new meeting starts
- [x] Given I leave a call, when I rejoin the same meeting code after more than 5 minutes, then a new meeting starts
- [x] Given I switch to another browser tab during a call, when the meeting code is hidden, then the meeting carries on unchanged
- [x] Given the meeting code cannot be seen (for example Zoom), when a new call starts after the previous one ended, then it is a new meeting and I can merge it with the previous meeting afterwards
- [x] Trust: every rejoin, split and merge is logged with the meeting codes (or "unknown"), the reason and the time, and only call codes are read, never other window titles

## Change after the 2026-12-15 desktop run

The user found the wait after leaving too long. A left call now closes within 20 s and the same
code within 5 minutes is merged by the engine (`auto_merge_window_s`). The hold-open design
(`rejoin_window_s`) is still a setting, off by default. Decision and limits:
`docs/decisions/STORY-L01-call-codes.md`. Demo: `python3 scripts/demo_story_l01.py`.
