# STORY-046 — Decisions: manual recording (`python3 -m meetingmind record`)

The user's questions and the answers given, 2026-12-01. `/close-story STORY-046` copies each
one into the Build Notes **Architecture** tab and into `.colaberry/enrichment/STORY-046.json`
`decisions`. Built ahead of call detection for a Discord call the same day, with everyone's
agreement.

## Q1. What if I only record my part — will that work?

**Answer.** Yes. `--mic-only` records the microphone alone. With wired earphones the other
people's voices do not reach the mic, so the recording holds only the user's side: the least
sensitive option, and it skips system audio, the one path not yet proven with Discord. The
cost: the transcript has no other speakers.

**Decision (user).** Default is **both sides** (microphone + system audio); `--mic-only` is
the fallback when system audio fails the pre-call check or nobody wants their voice kept.

## Q2. Should `record` remind the user to tell participants?

**Decision (user).** Only when other people are recorded. "The reminder is not for everyone:
I will only record myself during my part of the call."

- Both sides: prints a reminder to tell everyone; consent record
  `participant_consent = confirmed_by_user` ("user confirmed everyone agreed").
- `--mic-only`: no reminder; prints "Microphone only: your own voice" with a tip to use
  earphones; consent record `participant_consent = own_voice_only`.
- Either way `capture.started` names the consent record and its `participant_consent`.

For the 2026-12-01 Discord call the user records only their own voice, during their part.

## How it behaves

- Meeting: platform `discord` by default (`--platform`), call id `manual-<UTC timestamp>`,
  optional `--label`. `discord` was added to the store's platforms; REQ-001 to follow.
- If capture cannot start, the meeting is ended (never left open) with `capture.failed`.
- If the helper dies mid-call: a `crash` gap opens, capture restarts in a new segment, the gap
  closes (`capture.resumed`). After 3 failed restarts it stops trying, says NOT RECORDING, and
  the gap closes when the user presses Ctrl+C.
- Fixed on the way: a dead helper being replaced was never reaped (one zombie per restart).
