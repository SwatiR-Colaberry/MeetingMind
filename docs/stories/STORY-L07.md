# STORY-L07 — Sleep and a full disk leave a marked gap

As someone who records calls, I want a closed lid or a full disk to leave a clearly marked gap and to tell me, so that I never take a partial transcript for a complete one.

**Release:** r1 · Real-Time Transcription (after STORY-010)
**Owner:** User
**Local story:** lives only in this repo, not in `.colaberry/plan.json` or `progress.json`.
**Status:** draft for review, not built.
**Scenarios:** H3 and F2 in `docs/SCENARIOS.md`. **Requirement:** REQ-073.

## Order

1. Sleep (H3).
2. Disk full (F2).

## Acceptance

Sleep

- [ ] Given a call is being captured, when the computer sleeps and wakes with the same call still running, then capture resumes in the same meeting and the transcript shows one gap from sleep to wake
- [ ] Given the computer wakes and that call has ended, when the system checks, then the meeting is finished once with the gap, and nothing new is captured
- [ ] Given the app stops while the computer is asleep, when it starts again, then there is still exactly one gap for that time, not a second crash gap

Disk full

- [ ] Given free space falls below 1 GB during a call, when the system checks, then capture stops, the audio already saved is kept and transcribed, the rest is marked as a gap, and a private alert is shown once
- [ ] Given free space is already below 1 GB, when a call starts, then capture does not start and the same private alert is shown once
- [ ] Given transcription after the call fails for lack of space, when space is freed, then it can finish with no duplicate lines and no lost audio

Trust

- [ ] Given a sleep or low-disk stop, when it happens and when capture resumes, then each is in the audit log with times and no transcript text

## Proposed, change if you like

- **1 GB** as the low-space limit.
- After space is freed mid-call, capture does **not** restart by itself for that call.
