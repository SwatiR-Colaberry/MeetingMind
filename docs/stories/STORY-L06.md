# STORY-L06 — Ready first, voices after

As someone who reads a transcript after a long call, I want "transcript ready" as soon as the text is saved, with speaker names and echo dimming added a few minutes later, so that a long call does not keep me waiting.

**Release:** r1 · Real-Time Transcription (after STORY-L04)
**Owner:** User
**Local story:** lives only in this repo, not in `.colaberry/plan.json` or `progress.json`.
**Status:** closed 2026-12-22; its last criterion was checked on a real call on 2026-12-23.

## Why

Measured 2026-12-22 on a 73-minute call (4,353 s of call audio): the voices step took 639 s
(0.147 s per audio second). "Transcript ready" came that much late, plus the echo check. While it
ran, a 30 s whisper window took 2.6-3.7 s against 4.0 s idle, so a call starting straight after is
not slowed. Only the wait hurt.

## How it works

- `_done` writes `meeting.enrich_pending`, sets the meeting "done", sends "transcript ready", then
  runs `_enrich` (voices, echo), which ends with `meeting.enriched`.
- A crash or quit before `meeting.enriched` leaves the pending line without its end. The next
  sweep (`finish_enrichment`, under the same per-meeting lock) finishes it. Voices and echo are
  idempotent: a labelled line is no longer Remote, a mark already set changes nothing.
- A failure in either step is logged and audited as before, and counts as finished: it is not
  retried for ever (run `tell-voices` or `echo_audio` by hand).
- The meeting history says "voices still being added" until `meeting.enriched` exists.

## Acceptance

- [x] Given a call has ended and its transcript is saved, when voices are still being found, then the meeting is already "done" and "transcript ready" has been sent (test)
- [x] Given the app stops during the voices step, when it starts again, then the step is finished once, with no second notification and no second diarizer run (test)
- [x] Given the diarizer fails, when the meeting is made ready, then it stays ready, every Remote line stays Remote, the failure is logged and audited, and it is not retried each sweep (test)
- [x] Given the step is unfinished, when the history is read, then it says voices are still being added (test)
- [x] Given an unexpected error in the step, when the meeting is made ready, then it is audited per attempt, tried 3 times, never recorded as a failed transcript (test)
- [x] Given a real fresh call, when it ends, then "ready" arrives first and the voices follow (checked 2026-12-23 on a short call: voices finished about 10 s after "ready")
