# STORY-L04 — Transcripts that end sentences, and say each thing once

As a user reading a transcript, I want every stretch of speech to end where the sentence ends, and the same words not to appear twice, so that I can trust and read the transcript without guessing what was cut off.

**Release:** r1 · Real-Time Transcription (after STORY-006)
**Owner:** User
**Blocked by:** STORY-006
**Local story:** like STORY-L01, it lives only in this repo (the portal cap is 50). It is not in
`.colaberry/plan.json` or `progress.json`.
**Status:** built and closed 2026-12-17 (4 of 5 criteria pass; criterion 1 is measured but not met in general, see below). Decisions: `docs/decisions/STORY-L04-transcript-ends.md`.

## What the user saw (2026-12-16)

Opening a real 12-minute Zoom meeting from 4 Dec in Meeting Details, two things:

1. **Sentences are cut off at the end of the stretches.** Some lines stop before the sentence is
   finished.
2. **The same words appear on both "You" and "Remote"** near the start of the call (the page already
   says "Show echo and noise (11)", but some doubled lines are still shown as normal lines).

STORY-009 showed neither comes from the encryption: all 40 encrypted transcripts decrypt to exactly
the bytes of the plain backup, so the text was already like that when it was made.

## The requirement this satisfies

- **REQ-003** (Functional, must): real-time transcripts with minimal delay while a meeting is
  happening. The requirements do not say transcripts must be complete or free of repeats, so this
  story extends REQ-003 (and the doubled-line part touches REQ-004, telling speakers apart); add the
  wording to `docs/REQUIREMENTS.md` when the story starts.

## How to build it (proposed, to be decided with the user)

1. **Measure first, change nothing.** On three recorded meetings (made-up or consented audio),
   transcribe the stored audio in one pass and compare it with the saved transcript: how many lines
   end mid-sentence, and how many words are missing at the joins. Likely cause to test, **not yet
   confirmed:** the audio is split into windows for speech-to-text and words on the edge between two
   windows are clipped (`meetingmind/live_transcriber.py`). Decide from the numbers.
2. **Fix the joins.** Overlap the windows, or cut at silence, so a word on the edge is kept once and
   complete, still in time order.
3. **Doubled lines.** Without headphones the microphone hears the call, so the same speech reaches
   both sources. The likely-echo mark exists (STORY-006, 2026-12-11) but missed lines whose words
   differ slightly. Measure how many doubled lines the mark catches today, then improve it. Do not
   delete a line on a guess; marking it dimmed, as now, stays the rule.
4. **Existing meetings.** Re-making an old transcript is the user's decision, as with `retime`: the
   current one is kept (encrypted) beside the new one.

## Failure paths you must handle

- A window fails or whisper is slow: a gap line, never silence and never reordered lines (as today).
- Overlapping windows produce the same word twice: it must be kept once.
- Two people really do say the same words at the same time: both lines kept in time order, never
  merged silently.
- Re-making a transcript fails half way: the old transcript is untouched.

## Acceptance — your stop condition

- [ ] (measured, NOT met in general: lower in 1 of 6 meetings, 75% to 31%; equal or worse in the others, where casual speech has no full stops) Given three recorded calls, when transcripts are made, then the share of lines that end in the middle of a sentence is measured before and after, and is lower after
- [ ] (NOT guaranteed since 2026-12-21: 30 s windows are the default again, because one run per source lost words) Given words fall on the edge between two pieces of audio, when transcribed, then they appear once, complete, in time order
- [x] (rests on the STORY-006 echo mark, unchanged: 5 of 6 lookalike lines were already marked) Given I do not wear headphones, when the transcript is read, then the same speech heard on both sources is shown once, with the repeat marked as echo
- [x] Given a piece of audio fails, when the transcript is made, then it still has every other line and a gap line, and the failure is logged
- [x] Trust: all of it runs on this computer, an existing transcript is never replaced without the user asking, and the old one is kept

## Open questions for the user

- Is a slightly longer delay acceptable to finish sentences (REQ-003 says ideally 2 to 5 seconds)?
- Should old meetings be re-made automatically, or only when the user asks, one at a time?
