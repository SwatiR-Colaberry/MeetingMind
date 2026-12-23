# STORY-010 decisions — crash and network recovery (2026-12-23)

1. **Missed audio is transcribed after the call, not during it.** The restarted live pass goes on
   from the newest audio, so the live transcript keeps up. The skipped stretch is read from the
   encrypted audio when the call ends. Weighed: catching up live (would delay every new line).
2. **A crash gap starts at the last audio written to disk** (flushed about once a second), not at
   the restart. Weighed: a heartbeat in the database (a second record of the same fact).
3. **A manual recording is known to be dead by a file lock** its process holds; the system drops
   the lock when the process dies. Weighed: a process id file (ids are reused).
4. **A network drop needs no resume step.** Transcription runs on this Mac and the app has no
   network client (checked by a test). Cloud steps, when built, will need their own resume.
5. **After-call transcription cut off by a crash starts that meeting again** from its audio.
   Nothing is lost; the time already spent is.

## Not built

- F2 (stop capture before the disk is full) and H3 (a gap for sleep) in `docs/SCENARIOS.md`
  name this story. Neither is in its three acceptance criteria. Both are open.
- Not yet checked on a real call: everything above was tested and demoed with made-up audio.
