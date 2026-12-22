# STORY-L04: transcripts that end sentences, and say each thing once (REQ-003, REQ-004)

The user saw sentences cut off and the same words on both You and Remote in a real 12-minute Zoom
meeting. STORY-009 had shown the text was already like that when saved (not the encryption). Built
one step at a time, each approved by the user before the next. The questions below
are written up from the sessions; the user read them back on 2026-12-18 and the decisions match,
except that the user wants to re-check Q3 (see the 2026-12-18 note under it).

## Q&A with the user (2026-12-16 and 2026-12-17)

**Q1. Where do the cut-offs come from: the live 3 s windows or the after-the-meeting 30 s windows?**
Measured on six recorded meetings (counts only, no text shown). The after-the-meeting 30 s windows
cut sentences and made whisper lose punctuation (no context across windows). The live 3 s pass was
not the cause.
**Decision:** fix the after-the-meeting pass only. No change to the live pass (not needed).

**Q2. How to fix the joins: overlap the windows, cut at silence, or send each source whole?**
Options weighed: overlapping windows (needs de-duplicating words on the overlap, a new bug
surface); cutting at silence (`choose_cut` takes the quietest 100 ms with no minimum level, so it
cuts inside continuous speech); one whole run per source (no joins at all, whisper keeps context).
**Decision:** one whole run per source. The run's time limit grows with the audio length. If it
fails, the 30 s windows are used as before and the fallback is logged; a window that still fails is
a gap line.

**Q3. Did it help?** On meeting 6cbb7c53, You lines not ending in `.` `?` `!` fell from 9 of 12 to
4 of 13 (75% to 31%). In other meetings one-pass was equal or worse, because casual speech has no
full stops, so the 32% baseline is mostly speech style. Words lost within 0.7 s of a join were 0 to
10 per meeting. **Decision:** keep the change; say honestly that the gain is large in one meeting
and not measurable in the others.
**2026-12-18 check, meeting 7a8a3fc7 (counts only, nothing saved):** 33 lines saved (30 s windows),
48 with one run per source, 0 gaps either way. You lines with no end mark: 5 of 17 (29%) before,
10 of 24 (42%) after; other speakers: 9 of 16 before, 18 of 24 after. One-pass was worse on this
measure here, which fits "equal or worse" above. Whether sentences are cut mid-thought was not
checked (needs reading the text). **Open:** the user will look at this meeting's lines on the
review page and then confirm or reverse keeping one-pass.

**2026-12-21, reversed by the user: 30 s windows are the default again.** Meeting 7a8a3fc7 was made
again with one run per source and compared on the review page. Word counts (no text shown): call
audio 574 to 263 overall, and 239 to 11 between 3:30 and 7:00, with no gap reported. That speech
survived only as the microphone's pickup of the speakers, shown as You. The checks above counted
lines and end marks, not words, so they could not catch this. The cause was not investigated.
**Decision:** `one_pass` is off by default for new meetings and for `remake`; the code stays as an
opt-in. The old transcript of 7a8a3fc7 was put back (the one-pass one is kept as `.one-pass`).
Other meetings made with one-pass: 6cbb7c53 has more words than its old version (971 against 873);
371b1cf0 has more than a fresh 30 s run (1244 against 1188). Neither was changed. Equal counts do
not prove the same words. This reverses the Decision under Q2.

**Q4. Should the echo mark be improved?** 5 of 6 lookalike You lines were already marked; the one
miss was in a near-silent meeting. **Decision:** no change. Criterion 3 rests on the existing mark
(STORY-006). A line is never deleted on a guess; marking it dimmed stays the rule.

**Q5. Re-make old transcripts automatically, or only when asked?**
**Decision:** only when the user asks, one meeting at a time (`python3 -m meetingmind.remake`).
The old file is kept byte for byte, still encrypted, as `.before-remake`. A transcript with
hand-corrected lines is refused unless `--force`, because the new one is made from the audio and
does not carry the corrections (the kept copy does).

**Q6. May decrypted audio touch the disk for the measurement and the re-make?**
whisper-cli cannot read audio from memory (a named pipe hung). **Decision (user approved):** a
private temporary folder, deleted straight after. Done for the L04 measurement and the re-make of
6cbb7c53 (22 to 26 lines, 0 gaps).

**Q7 (2026-12-21). Other people's words show under You, and the user's own voice under Remote. Is that
acceptable for now?** You is what the microphone picks up and Remote is the call's audio from the
Mac, so sound from speakers can reach the microphone. Why the user's voice is in Remote has not
been checked (one possibility: the call sending it back from another participant's device). Not
caused by one-pass or 30 s windows: the sources are the same either way. **Status:** reported,
no change made; the user's answer is pending. The user says they were on speakers and
alone in the room, so others' words under You are most likely speaker sound reaching the microphone.

## Review findings fixed at close (2026-12-17)

- **A transcript edited while whisper ran could be overwritten.** `remake` copied the backup from
  disk separately from the bytes it had hashed, and saved without checking again. A hand correction
  made during a long run would have been replaced by the new transcript, and the backup would have
  held the corrected copy. It now reads and hashes the transcript again just before saving and
  refuses (`changed while it was being made again; nothing was replaced`). Test:
  `test_a_transcript_changed_while_whisper_ran_is_not_replaced`.
- **Two behaviours had no test:** the logged fallback (`test_the_fallback_is_logged`) and the time
  limit growing with the audio length (`test_a_whole_run_gets_time_in_proportion_to_its_length`).
  The code was right; the tests were added.

## Limits, stated plainly

- The share of mid-sentence lines is lower after in one measured meeting, equal or worse in the
  others (speech style). Criterion 1 asks for "lower after": it is measured, lower in 1 of 6 meetings
  and not lower in the others, so it is left unticked in the story file.
- When the whole run fails, the 30 s windows can still cut a sentence (the old behaviour, logged).
- Tests for `remake.py` were written after the code; they did not fail first.
- Test D (another tab in front during a real call) was NOT CHECKED.

## Decision, 2026-12-22: criteria 1 and 2 stay open

- Criterion 1 (mid-sentence ends) is a poor measure for casual speech, which has few full stops.
  It is not reworded to pass.
- Criterion 2 (word on a window edge kept once) is not guaranteed with 30 s windows. A staggered
  double pass would take about 2x the time and risk doubled lines. Change nothing unless missed
  words keep bothering the user.
- Story stays at 3/5 in the local list (STORY-L01..L05 are not in the portal counts).
