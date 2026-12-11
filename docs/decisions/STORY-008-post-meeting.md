# STORY-008 — Decisions: the transcript after the call

2026-12-11. Covers REQ-085 (generate the transcript right after the meeting ends when real-time
processing was unavailable). Code: `meetingmind/post_meeting.py`. Tests:
`tests/test_post_meeting.py`, `tests/test_live_session.py` (busy).

## D1. One job for every ended meeting, whether the live pass worked or not

Every meeting that has ended and is still `processing` goes through the same job:

- the live pass saved a transcript: check it (every line has a time and a speaker), mark the
  meeting `done`, send "transcript ready";
- it did not (whisper or model missing, the save failed, a crash mid-meeting): transcribe the
  encrypted audio on disk, save it with its audit lines, mark it `done`, send "transcript ready".

**Why.** "Transcript ready" (STORY-003 criterion 2, decision D2 there) then fires in one place for
both paths, and `done` finally means "processing is over"; before this, every meeting stayed
`processing` for good.

## D2. When it runs: a background sweep, plus once after `record`

The app (`run`) sweeps every 5 s on its own thread, so whisper never holds up call detection. It
waits while the live pass still has the meeting (`TranscribingCapture.busy`), so a meeting is
never transcribed by both. A manual recording (`record`) runs the job once when it stops. The
`transcribe [MEETING-ID]` command does the same by hand when the app is not running; from another
process the only sign of a busy live pass is its working copy changing in the last 2 min.

## D3. Retries are capped, and two processes never run the same attempt

Each attempt is claimed by a `transcript.post_started` audit line whose key is unique per meeting
and attempt number. Whisper missing or failing on every window: `transcript.post_failed`, tried
again on the next sweep, at most 3 attempts, then the meeting is closed with
`meeting.no_transcript` and its reason. No readable audio at all is not retried.

## D4. Damaged audio

A part that cannot be read ends that source there (later parts cannot be placed in time without
its length); the rest is a `transcript.gap` line. A part cut off by a crash (no end record) keeps
every complete record; it is noted as a gap line with `truncated: true`. All the pre-2026-12-08
recordings are like this.

## D5. Bigger windows, best model

After the call speed matters less than accuracy: 30 s windows (whisper's own) and the best
downloaded model first (the user's `transcription-setup` choice), 120 s timeout per run.
Found on real data: judging silence by the whole window's average skipped a few seconds of soft
speech in a quiet 30 s window. `is_silent` now means "quiet in every second", for the live pass
too.

## D6. No notification for old meetings

"Transcript ready" is sent only for meetings that ended in the last hour. On first start the app
catches up the backlog (the meetings from 2026-12-01 to 12-07 that have audio and no transcript)
without filling Notification Centre.

## D7. Meeting history is a command for now

Criterion 2 ("available in the meeting history"): `python3 -m meetingmind history` lists every
meeting (local time, platform, length, transcript state: ready / being made / none with the reason
/ recording; "no speech heard" when it is empty), newest first; `--json` for the menu-bar app.
`review MEETING-ID` opens one. The dashboard with search and filters is STORY-019.

## Open

- A live transcript with whisper-failure gaps (`transcript.gap` windows) is accepted as it is;
  filling those windows from the audio afterwards is not built.
- Regenerating a meeting that already has a transcript is not offered.
