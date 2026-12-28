# MeetingMind data processing

<!-- Generated from meetingmind/data_processing.py. Do not edit by hand: change the
     list there, then run: python3 -m meetingmind data-processing --markdown > docs/DATA_PROCESSING.md -->

This page says what MeetingMind does with your data: what it processes on your
computer, what it sends to outside services, where it keeps it, and how it is
protected. The app shows the same list from the menu bar (Data processing…) and
with `python3 -m meetingmind data-processing`.

**Data leaving your computer today: yes, see below.**

Paths start at the data folder, `~/Library/Application Support/MeetingMind` (`<data dir>` below).
"Planned" means the app does not do this yet; it is listed so you can see what
is coming.

## Processed on your computer

| Data | Status | Why | Stored | Protection |
|---|---|---|---|---|
| Call audio (what the other people on the call say) | built | Captured from what your Mac plays (every app's sound except MeetingMind's own) by the mmcapture helper, through a Core Audio tap: audio only, never the screen. Only once macOS permissions are granted and a consent record is written for the meeting. | `<data dir>/audio/<meeting_id>/system_audio-*.mma` | Encrypted (AES-256-GCM). The key is kept in the macOS Keychain. |
| Your microphone audio | built | Captured alongside the call audio so your side of the call is included. When a line of either recording is replayed, ffmpeg on this computer reduces noise (and evens out volume if you turn that on) in a copy held in memory; the stored recording is not changed. | `<data dir>/audio/<meeting_id>/microphone-*.mma` | Encrypted (AES-256-GCM). The key is kept in the macOS Keychain. |
| Which call apps are running and whether call audio is flowing | built | Read every few seconds to notice that a call started or ended. | Not stored. Only the platform name (e.g. zoom) is kept with the meeting record. | Held in memory only. |
| Meeting records, consent answers, capture gaps, audit trail | built | Shows what was recorded, when, and with whose consent. | `<data dir>/meetingmind.db` (SQLite) | Not encrypted. Holds times, platform names, audio device names and events; no audio or words. |
| Your settings (transcription model, data processing choice, noise reduction) | built | Remembers your choices. Every change is written to the audit trail. | `<data dir>/settings.json` | Not encrypted. Holds no audio or words. |
| Activity indicator state and notifications | built | Shows the menu-bar indicator and macOS notifications. | `<data dir>/indicator.json` and `<data dir>/notifications/` | Not encrypted. Holds states and short messages; no audio or words. |
| App logs | built | Helps diagnose problems. Never sent anywhere. | `<data dir>/logs/` | Not encrypted. Holds events and errors; no audio or words. |
| Transcripts (the words spoken on the call, who said them, when) | built | Made live while a meeting is recorded, by whisper-cli (whisper.cpp) running on this computer with the 'small' model (STORY-006). Speakers are told apart by audio source: your microphone is 'You', the call audio is 'Remote'. If the speaker-separation program is installed, the two recordings are compared on this computer after the call, and 'You' lines that are only the call audio from your speakers are marked so the page dims them. Deleted with the meeting by `delete`, and when you say a call was not a meeting. | `<data dir>/transcripts/<meeting_id>.json` (and <meeting_id>.live.json while the meeting is being transcribed) | Encrypted (AES-256-GCM). The key is kept in the macOS Keychain. While speech-to-text runs, the words and audio of that moment are briefly in a private temporary folder on this computer, deleted afterwards. |
| Which voice on the call said which line (Voice 1, Voice 2, then a name you give) | built | Found after a call by a speaker-separation program (sherpa-onnx with two model files) running on this computer, when the transcript is made, if the program is installed (and again when you run `python3 -m meetingmind.tell_voices`). It reads the call audio and writes nothing: only the speaker name on each 'Remote' line changes, in that meeting's transcript. No voiceprint is kept, so a voice is never recognised in another call. You can rename a voice in Meeting Details. The old transcript is kept as <meeting_id>.json.before-voices and goes with the meeting when it is deleted. | `<data dir>/transcripts/<meeting_id>.json` (names), `<data dir>/transcripts/<meeting_id>.json.before-voices` (the file before); the program and its models in `<data dir>/diarizer/` | The transcript and its backup are encrypted (AES-256-GCM, key in the macOS Keychain). While the program runs, the decrypted call audio is in a private temporary folder on this computer, deleted afterwards. The program and model files hold no call data. |
| Transcript and the audio of one line, shown in your browser (Meeting Details) | built | Lets you replay a line and correct its words (STORY-007). Served by `python3 -m meetingmind review` on 127.0.0.1 only (this computer's private address; nothing on the network can reach it), behind a one-time token. Each correction is written to the audit trail. | Nothing new: corrections go into `<data dir>/transcripts/<meeting_id>.json,` keeping what speech-to-text heard next to your correction. | The audio of the one line played is decrypted in memory and never written to disk. |

## Sent to external services

| Data | Status | Why | Stored | Protection |
|---|---|---|---|---|
| Your Discord app's client ID and secret, and Discord's sign-in codes | built | Sent to: Discord (discord.com). Only if you run `python3 -m meetingmind discord-setup`, so MeetingMind can read whether you are muted (STORY-L08): sent when you sign in and when the sign-in is renewed. No audio, transcript or meeting details are sent. | The client secret and sign-in, in the macOS Keychain. | Sent over HTTPS. Kept only in the Keychain, never in a file or a log. |
| Audio or transcripts sent to a cloud AI service | **planned, not built** | Sent to: A cloud AI provider (none chosen yet). Not built. MeetingMind sends no audio or transcript off this computer. If a cloud option is added it will be off unless you turn it on. | Nothing is sent. | Not applicable: no audio or transcript leaves this computer. |

Speaker-separation files: MeetingMind never downloads these either. `python3 -m meetingmind diarizer-setup` only checks them; `scripts/install_diarizer.sh`, which you run yourself, downloads them from GitHub and checks each against a fixed fingerprint.

Whisper model files: MeetingMind never downloads anything. `python3 -m meetingmind transcription-setup`
shows a Hugging Face address where you can download a model yourself; what that site
sees is between you and it.

## Your setting and its history

`data_processing.mode` is `local-only` (the default) or `allow-cloud`. See it, change it, and see every change:

    python3 -m meetingmind data-processing
    python3 -m meetingmind data-processing --set local-only
    python3 -m meetingmind data-processing --history

Every change is written to the audit trail in `<data dir>/meetingmind.db` with the
old value, the new value and the time (UTC), before it takes effect: a change that
cannot be logged is not made. `allow-cloud` is refused, and the refusal logged, while no
cloud processing is built. Changes to the transcription model are logged the same
way.
