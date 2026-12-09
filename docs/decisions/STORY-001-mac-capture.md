# STORY-001 — Decisions: real audio capture on macOS

The user's questions and the answers given, 2026-12-01. `/close-story STORY-001` copies each
one into the Build Notes **Architecture** tab (one design question each) and into
`.colaberry/enrichment/STORY-001.json` `decisions`. Update the status when something changes.

## Q1. Does ScreenCaptureKit have to be installed on every system?

**Answer.** No. It is part of macOS, like the camera framework. What matters:

- **macOS version.** ScreenCaptureKit exists from macOS 12.3, but captures audio only from
  macOS 13 (Ventura). macOS 15 can also capture the microphone in the same stream; on 13 and
  14 the microphone is recorded separately (AVAudioEngine). Minimum: **macOS 13**.
- **One permission.** On first run macOS asks the user to allow "Screen & System Audio
  Recording" in System Settings. Unavoidable, and in line with the consent rules.
- **Our helper ships with the app.** The small Swift helper is compiled once and shipped,
  signed and notarized. Users need no Xcode or developer tools.
- **Alternative considered:** Core Audio process taps (macOS 14.2+). Audio-only permission
  (less alarming than "screen recording") and can capture just the call app. Costs macOS 13
  support. Not chosen for r0; can be added later behind the same adapter.

## Q2. What about other operating systems — Linux, Windows, anything else?

**Answer.** Every desktop OS can capture call audio with something built in; phones cannot.

| OS | Capture | User sees | Call detection |
|---|---|---|---|
| macOS 13+ | ScreenCaptureKit (or process taps on 14.2+), via a Swift helper | One permission prompt | Process list; only Zoom shows an in-call signal |
| Windows 10/11 | WASAPI loopback + microphone; per-app capture on 10 2004+; usable from Python | Microphone privacy prompt only | Best: Windows lists which app uses the mic |
| Linux | PulseAudio / PipeWire monitor source + microphone; usable from Python | Usually none; Flatpak/Snap need a portal | Weakest: process names and audio streams |
| ChromeOS | Chrome extension (`tabCapture`) only | Extension permission | Browser-tab calls only |
| iOS / iPadOS | Not possible: Apple blocks recording other apps' call audio | — | — |
| Android | Mostly blocked: since Android 10 call apps can refuse capture, most do | — | — |

- Desktop: one capture adapter per OS behind the existing `AudioCapture` interface; engine,
  consent and audit trail shared (REQ-501).
- Phones need a meeting bot that joins the call (Zoom/Teams/Meet APIs): a different product
  shape, kept out of r0.
- Browser calls (Meet, web Teams) can be captured on every OS by a browser extension; this
  also answers SCENARIOS D2.

**Decision (user, 2026-12-01): build macOS first, then move on to the other OSes.**
REQ-179 and REQ-501 already require Windows, macOS and Linux with per-OS capture, so the
requirements did not change.

## Q3. Why do we need encryption, and why would it take half a day?

**Why.**
- **Required:** REQ-016 "The system must encrypt stored transcripts and audio recordings" is
  a hard rule in STORY-000.
- **Sensitive data:** recordings of other people (client, HR, medical, legal calls). A lost
  laptop, a cloud backup, a sync folder or any other app could play plain audio files.
- **Consent:** people agreed to transcription, not to a playable copy of their voice.
- **Retrofitting is worse:** plain files written before STORY-009 would stay exposed.
- FileVault only protects a powered-off laptop; while logged in, any app can read the files.

**Why about half a day** (a cautious estimate; the encryption itself is a few lines):
1. AES-256-GCM encryption: quick.
2. Key kept in the OS secure store, created on first run and reused.
3. A crash-safe file format: encrypted 1-second chunks, so a crash loses at most a second,
   each chunk bound to its position so chunks cannot be reordered or swapped.
4. A way to read it back for transcription, with round-trip tests.
5. Failure-path tests: missing key, tampered chunk.

**Decision (user, 2026-12-01): encrypt now**, rather than plain files until STORY-009 or no
audio on disk.

## Q4. Will it take half a day for every laptop the app is used on?

**Answer.** No. The half day is building it once. On each laptop the app creates its own key
on first run and keeps it in that machine's secure store; users do nothing.

The question exposed a design flaw: encryption inside the Swift helper would have to be
rebuilt for Windows and Linux (three copies). **Revised design:**

- The Swift helper only captures and streams raw audio to Python over a pipe; it never writes
  audio to disk.
- The shared Python layer encrypts (`cryptography`, AES-256-GCM) and writes the files.
- The key lives in each OS's secure store via `keyring` (macOS Keychain, Windows Credential
  Manager, Linux Secret Service).
- Windows and Linux then add only a small capture part; encryption, file format and key
  handling are written and tested once (REQ-501).

**Trade-off:** first third-party Python packages (`cryptography`, `keyring`); until now the
project used only the standard library.

**Decision (user, 2026-12-01): go ahead with the revised design** (Swift helper streams,
Python encrypts with `cryptography`, key in the OS store via `keyring`).

## Q5. Why do we need mmcapture.swift?

**Answer.** Python cannot reach macOS audio capture directly.

- **System audio** (the other people in the call) is available only through Apple's
  ScreenCaptureKit, which only Swift or Objective-C can call. Python 3.9 has no standard or
  reliable pip route to it.
- **Microphone permission** is granted by macOS to a native program; a small native helper is
  the supported way to ask for and hold it.
- **Isolation:** if the helper crashes (a driver glitch, a device change), only the helper
  dies. The Python engine sees it, records a crash gap and restarts it (up to 3 times).
- **Small and contained:** it only captures and streams. Consent, rules, encryption, storage
  and the audit trail stay in the shared Python layer.
- **Mac only:** Windows (WASAPI) and Linux (PulseAudio/PipeWire) are reachable from Python, so
  they need no native helper.

**Alternatives rejected:** PyObjC bridging (fragile with ScreenCaptureKit's async API);
virtual audio drivers such as BlackHole (every user installs a driver and changes sound
settings).

**Changed 2026-12-09 (Q47, docs/decisions/2026-12-09-real-meeting-findings.md):** system audio
now comes from a Core Audio process tap (macOS 14.2+), not ScreenCaptureKit. ScreenCaptureKit
needs a video stream, so macOS showed MeetingMind as sharing the screen and put a badge over
every window's close buttons for the whole call. The tap is audio only; its permission is
"System Audio Recording Only". The reasons for a Swift helper above still hold (Core Audio taps
are as far out of Python's reach), and the helper's pipe protocol did not change. macOS 13 to
14.1 are no longer supported.

## Q6. Is there an alternative to the Swift helper already installed on our systems?

**Answer.** No. Nothing built into macOS records the other people in the call. Checked on the
development Mac, 2026-12-01:

| Already present | Captures call audio? |
|---|---|
| `screencapture -g` (built into macOS) | Microphone only (your own voice), and only inside a screen video recording. No system audio. |
| `ffmpeg` (Homebrew, not part of macOS) | Input devices only. The other people's audio needs a virtual loopback driver such as BlackHole, installed and configured by every user. |
| PyObjC (Python bridge to Apple frameworks) | Not installed. Could be added with pip, but bridging ScreenCaptureKit's async callbacks is fragile and the packages are large. |
| Swift compiler (Apple Command Line Tools) | Already installed; it builds the helper. Users never need it: they get the compiled, signed binary. |

**Decision:** keep the Swift helper; it is the only route that needs nothing extra on users'
machines.

## Found in live testing (2026-12-01) — for the "Errors made" tab

**System audio recorded silence from a browser.** The first helper captured audio with a
*display* filter. macOS chimes (afplay) came through, but YouTube in Safari recorded as
pure silence (peak 0 for 10 s) while the microphone could hear it. Safari plays web audio
from a background process (`com.apple.WebKit.GPU`), and the display filter left it out.
(First written up as Firefox, which was also running; the user corrected it: the video played
in Safari. Firefox plays from background `plugin-container` processes too; untested.) Found with the
helper's `MMCAPTURE_DEBUG=1` log, which showed the raw buffers from macOS were already silent
before any conversion. **Fix:** an *application* filter built from the running apps (raw peak
0.01 -> 0.73; a 12 s check then peaked at 32313 of 32767), refreshed every 10 s so an app
opened mid-call is added. Proof: `scripts/check_mac_capture.py` on this Mac. Not covered by
unit tests: it needs real ScreenCaptureKit.

**Helper sent "stopped" twice.** A `stop` command was followed by stdin closing, which
called stop() again. Fixed: stop runs once.

**Helper pipes were never closed** (ResourceWarnings in tests). Fixed: the reader closes
both pipes when the helper exits.

**Setup notes from the live test:** the permission goes to the app that launches the helper
(VS Code during development) and needs a restart of that app; with wired EarPods the mic
hears little of the call, which is why system audio is captured as its own track.

**Top audio folder was readable by other users (755).** `os.makedirs(mode=0o700)` sets the
mode only on the last folder it creates, so `audio/` itself kept the default. Not exposed in
practice (its parent is 700), but fixed so it does not depend on the parent: MacCapture
makes the audio root 700 on every start. Test: `test_audio_root_folder_is_private`.

**First Zoom run (2026-12-01):** detection, consent and capture start worked on a real Zoom
call (audit: meeting.detected, consent.verified, capture.started; 77 s encrypted per track).
The Zoom system-audio track was silent (peak 0): the user was alone in the meeting, so Zoom
played nothing. Zoom system audio needs a second participant to prove. The run was quit
before the 60 s end rule ran, so the end of the call was not yet shown.

**Second Zoom run (2026-12-01): criteria 1 and 2 shown on a real call, and a trust bug found.**
With a phone in the call, Zoom's audio came through (system track peak 16823; mic 105.8 s),
and 60 s after Leave Meeting the trail wrote `capture.stopped` (call ended) and
`meeting.ended`. But the second call was merged into the first run's meeting (still open,
because that run was quit mid-call): one 645 s meeting with a 1 s crash gap, when capture had
really been off for about 8 minutes. Two causes and fixes:
- Every Zoom call had the same id (`zoom-active`). **Fix:** the id comes from the pid of
  Zoom's in-call process (`zoom-call-<pid>`); Zoom starts a new one per meeting.
- Quitting wrote nothing, so the gap began when the restart noticed it. **Fix:**
  `Engine.shutdown()` opens a `quit` gap for every capturing meeting at the moment of quitting.
  A restart during the same call resumes it like a crash gap; otherwise the gap stays open
  until the meeting ends.
Tests: `SeparateCallsAndQuitTests` (4) and `test_quitting_records_the_gap_before_stopping_capture`.
The merged meeting from this run stays in the local test database as it was written: the
audit trail is append-only. **Not handled:** a hard kill (power loss, `kill -9`) writes no
quit gap, so its gap still starts when the restart notices it.

**Third Zoom run (2026-12-01): quit and restart in the same call work; Ctrl+C killed the
helper.** A new call got its own meeting (`zoom-call-56708`); Ctrl+C opened a `quit` gap and a
restart in the same call resumed the same meeting (true gap 10:45:53 -> 10:46:00); both tracks
recorded both sides (mic peak ~12000, Zoom ~15000-17000). But every quit also logged
`capture.halt_error: capture did not pause within 5.0s: dead`: Ctrl+C in a terminal signals
the whole foreground process group, so the helper was killed before MeetingMind could pause
it. **Fix:** the helper starts in its own session (`start_new_session=True`); it still stops if
MeetingMind dies, because its stdin closes. The error now says "the helper exited" instead of
a misleading timeout. Tests: `test_helper_runs_in_its_own_process_group`,
`DiesOnPauseTest`.

## Q7. How should criterion 1 be recorded, when only the Zoom app is detected?

**Asked at close-out, 2026-12-01.** Criterion 1 ("Given a supported platform is in use, when a
meeting starts, the system detects it and begins audio capture") was proven on real Zoom
desktop calls only.

**User's answer:** "I join Google Meet from the browser, the same sometimes happens for Zoom,
and we also join from Discord." So detection that covers only the Zoom desktop app misses
most of the user's real calls: Meet in a browser, Zoom in a browser, and Discord (not yet in
REQ-001's platform list).

**Proposed approach:** detect calls by microphone use. macOS 14+ Core Audio reports, per
process, whether it is using the microphone (input) and playing audio (output); a process
doing both is in a call. One method covers every browser tab, Discord, Teams, Webex, Skype
and WhatsApp. The platform label comes from the app's bundle id, and for browsers from the
window title (ScreenCaptureKit, already permitted). Also closes SCENARIOS D2.

**User, 2026-12-01:** "People might use other browsers like Google Chrome, Firefox or others,
so keep this in mind as well." **Design consequence:** nothing browser-specific. Detection asks
macOS which *app* uses the microphone, so Safari, Chrome, Firefox, Edge, Brave and Arc are all
covered alike; a browser's helper processes (Chrome/Edge renderers, Firefox plugin-container,
Safari's com.apple.WebKit.GPU) are mapped to their parent app. The platform label (Meet, Zoom,
Teams, Discord on the web) comes from the browser's window title, read the same way for any
browser. A browser in a call with an unknown title is still detected, as platform "browser".

**Decision (user, 2026-12-01): close STORY-001 now with criterion 1 left false** (criteria 2
and 3 pass), and build call detection by microphone use, for every browser and Discord, as
the next step in a fresh session. Discord is to be added to REQ-001.

**Outcome, 2026-12-02.** Built as `mmcapture audio-activity` (see
`docs/decisions/STORY-001-mic-detection.md`). Two changes from the proposal: browser calls are
labelled `other`, not from the window title (the front tab is not always the call's tab, so the
title could name the wrong service); naming Meet is left for the planned live Meet test. And
Discord is manual-only by the user's decision (an always-on muted voice room holds the mic).
A solo Zoom meeting was detected and captured live; criterion 1 is recorded as passed.

## Open item (found 2026-12-04, during STORY-003 testing)

**Stopping system-audio capture from the macOS screen-sharing menu is not noticed.** On a real
Zoom call the user shared their screen, then used the macOS menu-bar sharing indicator to stop
MeetingMind's system-audio recording. No `capture.stopped` audit line was written and no capture
gap was opened. Audio levels (no content was read) show nothing was lost that time: it happened
at the very end of the call. But had it happened mid-call, the far side of the call would have
gone unrecorded with no gap to tell the user.

**What a fix needs:** the capture helper should report when macOS ends its system-audio stream
(ScreenCaptureKit's stream-stopped callback), and the engine should open a `crash`-type gap and
alert the user, the same as any other lost capture. Not fixed yet; listed as a limit in
`.colaberry/enrichment/STORY-003.json`.
