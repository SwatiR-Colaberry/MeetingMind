# STORY-L02 — Tell the people on a call apart: Voice 1, Voice 2, then names

As a user reading a transcript of a call with several people, I want each person's lines marked as their own voice, and a name I can give them, so that I can tell who said what and tell one call from another.

**Release:** r1 · Real-Time Transcription (after STORY-006)
**Owner:** User
**Blocked by:** STORY-006
**Local story:** like STORY-L01, it lives only in this repo (the portal cap is 50). It is not in
`.colaberry/plan.json` or `progress.json`.
**Status:** built and closed 2026-12-17. Decisions: `docs/decisions/STORY-L02-voices.md`. Parts 1 and 2 are built; part 3 (names from the call window) is later.

## The requirement this satisfies

- **REQ-004** (Functional, must): identify individual speakers and distinguish their statements.
  Today the transcript has two speakers only, "You" (microphone) and "Remote" (system audio), so
  everyone else on a call reads as one. STORY-006 is ticked on that split; this story is the rest.

## How to build it (proposed, to be decided with the user)

1. **Voice 1, Voice 2 (first).** After the call, run diarization on the "Remote" audio and split
   it into stable labels, one per voice, for that call only. "You" stays as it is. Same transcript
   format (decision in `docs/decisions/STORY-006-transcription.md`: a diarizer can split Remote
   without changing the format).
2. **Rename in Meeting Details.** The user can rename "Voice 2" to a name for that call. No
   voiceprint is stored, so nothing identifies a person in a later call.
3. **Names from the call window (later, one app at a time, Meet first).** Read the active
   speaker's name from the window the way call codes are read. Needs a real test on each app.

## Failure paths you must handle

- Diarization is unavailable or fails: keep "Remote" and say so; never drop or reorder lines.
- Two people talk at once or sound alike: keep both lines in time order; never merge them silently.
- A rename is saved twice or the page is closed half way: no duplicate, no half-saved name.

## Decisions (2026-12-16, made with the user)

- **No voiceprints across calls.** Labels and names live inside one meeting only. Remembering a
  voice later is a separate story and a privacy decision of its own.
- **Diarizer: a local, offline one with no account or token** (first choice: sherpa-onnx; pyannote
  is the fallback, but it needs a Hugging Face token and PyTorch). Nothing is sent outside this
  computer. Install it only after a read-only trial on one recorded meeting with made-up or
  consented audio, and ask before installing.
- **Order:** Voice 1 / Voice 2 first, rename in Meeting Details second, names from the call window last.

## Acceptance — your stop condition

- [x] Given a call with three other people, when the transcript is made, then their lines are marked Voice 1, Voice 2 and Voice 3, and each person keeps the same label throughout the call
- [x] Given two voices overlap, when the transcript is read, then both lines are kept in time order
- [x] Given diarization fails, when the transcript is made, then it still has every line, marked Remote, and the failure is logged
- [x] Given I rename Voice 2 in Meeting Details, when I reload, then every Voice 2 line shows the new name, and saving twice changes nothing
- [x] Trust: no voiceprint or name is stored beyond that meeting, and nothing is sent outside this computer
