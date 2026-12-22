# STORY-L06: decisions (2026-12-22)

## Q&A with the user

**Q1. Should the transcript be marked ready before the voices step runs?**
Options: (a) ready first, voices and echo marks follow a few minutes later; (b) keep waiting for
voices (simpler, but about 11 minutes late after a 73-minute call).
**Decision: (a).** The user answered "yes to both".

**Q2. Should I first measure how the voices step affects a call that starts straight afterwards?**
Read-only check on the longest stored meeting: 4,353 s of call audio. Voices step 639 s (0.147 s
per audio second). A 30 s whisper window took 2.6-3.7 s during it, against 4.0 s idle. So a
back-to-back call is not slowed; only the wait was the problem. Numbers only, no transcript text.

## Design decisions

- `meeting.enrich_pending` is written before the meeting is set "done"; `meeting.enriched` after
  the step. A crash between them is found and finished by the next sweep, under the same
  per-meeting lock as `process()`. Both steps were already idempotent.
- A failure the steps already handle (diarizer fails, transcript changed) is logged and counts as
  finished, as before. An error nobody expected is audited per attempt (`meeting.enrich_failed`)
  and tried at most `MAX_ATTEMPTS` (3) times, then closed with `gave_up`.
- Meetings made ready before this change have no `enrich_pending` line and are left alone.

## Review findings fixed at close (2026-12-22)

- An unexpected error (for example a `RuntimeError` from the diarizer) in the step travelled up to
  `run_pending` and was recorded as a failed transcript (`post_failed`) on a meeting that was
  already ready, and could then be retried every sweep. Fixed with `_enrich_safely`. Test:
  `test_an_unexpected_error_in_the_step_is_not_a_failed_transcript_and_is_capped`.
- The crash test used `MemoryError`, which is an `Exception` and would be caught; it now uses a
  `BaseException` (`Killed`) to stand for the app dying.

## Limits, stated plainly

- Not yet seen on a real fresh call.
- If you correct a line (rename a speaker) while the step runs, the step refuses to overwrite it
  and counts as finished; run `tell-voices` by hand.
- The menu-bar app must be restarted to pick the change up.
