# STORY-L02: tell the people on a call apart (REQ-004)

Built one step at a time, each approved by the user before the next. The questions below are
reconstructed from the story file, the commits and the session handoff, so the wording is
paraphrased, not the user's exact words. Numbers are from real calls, counts only (no text kept).

## Q&A with the user (2026-12-16 and 2026-12-17)

**Q1. Which diarizer, and may anything leave this computer?**
Options: sherpa-onnx (local, no account or token); pyannote (needs a Hugging Face token and
PyTorch); a cloud service. **Decision:** sherpa-onnx, offline. Nothing is sent outside this
computer. Installed only after a read-only trial and with the user's OK.

**Q2. Inside the app, or a separate program?**
The app's Python is Apple 3.9.6 and must stay below 3.13 (it needs `audioop`), and a diarizer
that crashes or hangs must not take the app down. **Decision:** a separate program in its own
pinned virtual environment under `<data dir>/diarizer`, run with a time limit and one retry, like
whisper-cli. Upgrading the app's Python is a later, separate story.

**Q3. May MeetingMind download the models?**
**Decision:** no. `diarizer-setup` only checks. `scripts/install_diarizer.sh`, which the user
runs, downloads and checks each file against a fixed fingerprint.

**Q4. How strict should "same voice" be?**
Measured on three real calls: threshold 0.5 split one person into several voices. **Decision:**
0.8. A voice with under 5 s of speech is folded into the nearest voice.

**Q5. Two people talk at once: which voice gets the line?**
Measured on a made-up call with overlapping speech: "most overlap" got 64 of 95 lines right,
"the voice heard alone in the line" 68. **Decision:** the voice heard alone; only if none is, the
most overlap. No line is dropped, merged or reordered.

**Q6. Do labels or names carry over to other calls?**
**Decision:** no. No voiceprint is stored; a label or name lives inside one meeting. Remembering a
voice is a separate story and a privacy decision of its own. Only the Remote lines are split:
"You" is the microphone.

**Q7. How are names given, and which names are refused?**
**Decision:** rename in Meeting Details, for that meeting only, with an edit id so saving twice
changes nothing and a stale page is refused. A name is 1 to 40 characters, no control characters,
not "You" or "Remote", not a "Voice N" look-alike and not another voice's name (merging two voices
by renaming is refused; it is an idea for later).

**Q8. The call audio carries the user's own voice. What then?**
Without headphones the other side's speakers are heard by the microphone, and on some calls the
call audio also carries the user's own voice, so Voice 1 or Voice 2 is partly an echo of "You".
**Decision:** a call-audio line of 4 or more words that is a near copy (ratio 0.75) of a nearby
You line is marked as echo and shown dimmed; "You" wins, so a pair is never dimmed on both sides;
nothing is deleted. Counts on two real meetings: 7 and 43 call-audio lines marked. Whether any
is a real reply that was dimmed is for the user to check on the review page; if so, raise
`ECHO_YOU_RATIO`.

**Q9. Re-decide the labels after the rules improved?**
**Decision:** `tell_voices --relabel` changes only the speaker name on Voice N lines; hand
corrections and given names stay. The `.before-voices` backup is never restored for this, because
the user had corrected 9 lines since.

**Q10. Run it by hand or after every call?** Criteria 1 and 3 say "when the transcript is made",
and until now only the command did it. **Decision (2026-12-17, user):** wire it in. It runs when
the transcript is made, before the meeting shows as ready, if the program is installed. If it
is missing, fails or the transcript changed meanwhile, every line stays Remote and the reason is
logged and audited (`transcript.voices_failed`); the meeting is never held back. The command stays
for older meetings and for `--relabel`.

## Not decided here

Names read from the call window (the story's third part), merging two voices, and a longer
diarizer run on very long calls holding the meeting in "processing" (about 0.15 s of work per
second of audio, so roughly 9 minutes for an hour).
