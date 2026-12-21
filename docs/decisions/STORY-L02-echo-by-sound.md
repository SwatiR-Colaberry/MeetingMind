# "You" lines that are the call audio are found by sound (2026-12-21)

**Problem.** Without headphones the microphone records the speakers. On a real meeting the user
was not speaking, yet those lines showed as "You". Word matching (`likely_echo`) missed them
because the two recordings are transcribed differently.

**Decision.** After a meeting, compare the sound of the two recordings (`meetingmind/echo_audio.py`).
A "You" line whose sound is at least 60% explained by the call audio is marked `heard_on_call` and
dimmed. Nothing is removed. Word matching stays as the fallback.

**Measured** (counts only), lines marked: 74 of 142 on 371b1cf0, 325 of 361 on 691875d9. The 60%
cut-off was chosen on these two meetings.

**Not proven.**
- Your voice over the speakers, quieter than what the speakers play, may be dimmed.
- If the call audio returns your own voice with a delay under 0.5 s, your line could be dimmed.
- Talking over someone is tested only with generated noise.

**Undo.** `python3 -m meetingmind.echo_audio MEETING-ID --clear`.

**Not offered instead.** Reading the call app's mute button: no dependable way, and it would not
cover being unmuted and quiet.
