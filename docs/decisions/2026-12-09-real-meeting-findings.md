# Findings from the first real meeting on the menu-bar app (2026-12-08/09)

One real Zoom call, 21:35–00:08 IST, recorded by the menu-bar app, which was quit and started
again twice during the call. What it showed, and what was decided.

## Fixed the same night (STORY-006)

1. **No live transcript from the app.** The app starts the watcher with the Dock's PATH, which
   has no Homebrew folder, so `whisper-cli` was "not found" and the meeting was recorded with
   audio only. `transcription_settings.find_engine()` now also looks in `/opt/homebrew/bin`,
   `/usr/local/bin` and `/opt/local/bin`. Commit a9813fe.
2. **Replay played the wrong words.** After a restart that followed untranscribed audio, the
   transcript counted time from 0 instead of from the end of the recorded audio. Every line
   pointed 52.8 minutes too early. Checked with whisper on 5 lines: 0.00–0.25 match as
   played, 0.93–1.00 when shifted. The clock now starts after the recorded audio
   (`live_session._untranscribed_earlier`). That night's transcript was moved with
   `python3 -m meetingmind.retime` (audited; old file kept as `.before-retime`). Replay then
   matched the rows: 0.97–1.00 for Remote, 0.81–1.00 for You.

## Q47: How should MeetingMind capture the call's sound? (decided)

**What happened:** ScreenCaptureKit requires a video stream, even a 2×2 one. macOS therefore
treats MeetingMind as **sharing the screen**: a screen-sharing icon in the menu bar ("MeetingMind:
Currently Sharing") and a "share this window" button over every window's close buttons, for
the whole call. The user could not close windows by clicking. Nothing was recorded but audio.

**Options:** keep ScreenCaptureKit (decision 16, kept for r0 for macOS 13); or Core Audio
process taps (macOS 14.2+), audio-only, no screen-sharing indicator, permission "System Audio
Recording Only".

**Decision (user, 2026-12-09): switch to Core Audio process taps**, behind the same helper and
pipe so the Python side does not change. Drops macOS 13–14.1. Needs a rebuild and the new
permission granted once (tccutil reset after rebuild).

Note: Zoom and Discord were also listed as sharing that night; their own indicators are theirs.

**Seen again, and confirmed (user, 2026-12-09 afternoon):** during the STORY-006 restart check
(a short Zoom call), every window showed the blue badge over its close and minimise buttons; the
menu-bar indicator named MeetingMind, and the badges went when the call ended. The user asked
whether the badge could be removed and confirmed: audio only. To be built after STORY-006 is
closed, as its own commit under the capture story.

**Built (2026-12-09 evening, under STORY-001):** `native/macos/mmcapture.swift` now makes one
mono global tap that excludes only the helper itself (`CATapDescription(monoGlobalTapButExcludeProcesses:)`),
read through a private aggregate device that holds only the tap. Not tied to an output device,
so headphones do not stop it, and it hears browser helper processes without the old per-app
list. The pipe protocol is unchanged, so `meetingmind/mac_capture.py` is unchanged. Two things
to know:
- macOS has no public call to check or ask for "System Audio Recording Only". The helper loads
  the TCC framework's own preflight and request at run time; if they ever cannot be loaded it
  answers "unknown", which counts as not granted. Without the permission a tap delivers silence,
  so this check is the only signal.
- A tap delivers buffers all the time, silence included (ScreenCaptureKit delivered only while
  something played). System audio now has the same 5-second "no audio" watchdog as the
  microphone, and its byte positions now follow the clock.

## Q48: What to do about echo? (decided 2026-12-10)

**What happened:** 316 of 412 "You" lines repeated a "Remote" line spoken at the same moment.
Without headphones the microphone hears the other side through the speakers. No line overlapped
in time with another from the same source; the doubling is echo, not a timing fault.

**Options:**
- A. Leave it; advise headphones (today's state).
- B. Mark a "You" line that repeats a simultaneous "Remote" line as likely echo, shown dimmed,
  kept in the file.
- C. Leave such lines out of the transcript (the audio stays), with an audit count.
- D. Echo cancellation on the microphone before transcription (macOS voice processing),
  which changes what is recorded.

**Recommendation:** B now (nothing is lost, and the user decides per line in Meeting
Details), D later if B is not enough.

**Decision (user, 2026-12-10):** B, built after STORY-008.

**Built (2026-12-11, STORY-006 follow-up).** `transcript.likely_echo()`; the Meeting Details
page shows such lines dimmed with "likely echo — the microphone picked up Remote", and a
"Hide likely echo (N)" box. Nothing is removed and the line can still be replayed and corrected.
Design choices (mine, the user was not asked):
- **Worked out when the transcript is read, not stored.** The file format (version 1) is
  unchanged, every older transcript gets the marks, and a better rule later needs no migration.
- **The lag differs per meeting.** On the real transcripts the microphone's copy trailed the
  Remote line by about 0 s (371b1cf0, a8152cab, de08e44a), 3.3 s (650b1be8), 5 s (7a8a3fc7) and
  10.6 s (f1e7b02f, this meeting), so "spoken at the same moment" found almost nothing here.
  The lag is estimated per meeting (median over You lines of 4+ words that nearly equal a
  Remote line starting within 15 s); a You line is likely echo when 80% of its words are in the
  Remote text at that lag ±2.5 s. Lines under 3 words must equal a Remote line exactly.
- **No confident pair, no marks.** A "Yes." on both sides on its own is never called echo.
- Result on real data: f1e7b02f 303 of 412 (316 counted by hand), 650b1be8 59/73,
  a8152cab 25/30, de08e44a 8/33 (incl. "Yes, I can hear you clearly"); meetings recorded with
  headphones get none.
- **Open:** a per-line "not echo" override (needs stored state); the 3–11 s offset between the
  two streams in some meetings is itself a timing fault worth a look (replay of a line is not
  affected, each source is timed on its own).
