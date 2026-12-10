# STORY-001 — Decisions: detecting a call by microphone use

2026-12-02. Closes the gap in criterion 1 ("when a meeting starts, the system detects it and
begins audio capture"): the process list only says an app is *open*, which for Discord,
Teams, WhatsApp, Webex, Skype and every browser is not the same as *in a call*.

## D1. The signal: a call app's microphone input is running

`mmcapture audio-activity` (macOS 14+) lists Core Audio's process objects: pid, bundle id,
whether input and output are running. A call app or browser whose input is running is in a
call (`in_call`); any audio running keeps the call alive (`call_audio`). No permission is
needed and no audio is read. Before macOS 14 the helper exits 5 and `run` falls back to the
process list, saying that only Zoom calls can be seen starting.

## D2. Helpers count as their app

Electron and Chromium apps do audio in helper processes (`com.hnc.Discord.helper.Renderer`,
`com.google.Chrome.helper`). Bundle ids match by prefix on a dot boundary, so a helper maps to
its app and a look-alike (`com.hnc.Discordia`) does not.

## D3. A browser call is platform `other`

Meet runs in a browser, but so do Zoom, Teams and Webex on the web, and the helper cannot see
which tab uses the mic. Labelling every browser call "meet" would be wrong often; the meeting
is recorded as `other` with the browser's name. Naming the tab needs a browser extension or
accessibility access: a later story.

## D4. A mute does not split a meeting

Some apps stop the microphone input on mute. The call id is kept for 60 s after the input
stops (the engine's own end-of-call silence is also 60 s); within that, unmuting continues the
same meeting. After it, the next microphone use is a new call with a new id.

Changed 2026-12-10 (STORY-046 Q5): the 60 s now holds only for apps that switch the microphone
off on mute, or may (browsers, WhatsApp: `Settings.mic_off_when_muted`). Every other app's call
closes 5 s after its last call signal.

## D5. Zoom keeps its process check

Zoom's CptHost exists exactly for the length of a meeting, even fully muted, so it is merged
in as a second sign of a Zoom call.

## Q1. Discord: the user sits in a voice room all day, muted

**Found.** A live poll showed Discord's microphone input running. The user: "we are always on
discord room but currently on mute". Discord keeps the input running while muted, so for
Discord "microphone in use" means "in the room", and auto-detection would record the whole
day as one meeting, everyone in the room included. Mute state cannot be read from Core Audio,
and telling speech from silence would mean reading audio, which detection never does.

**Decision (user).** Discord is **manual only**: `excluded_apps` defaults to `("discord",)`,
and Discord meetings are recorded with `python3 -m meetingmind record` (STORY-046). Zoom,
Teams, Webex, WhatsApp, Skype and browser calls stay automatic. Rejected: a length cap (a real
2-hour meeting and a muted room look the same) and alert-and-wait (an alert every session).

**Live test of criterion 1 (user).** A Zoom meeting started alone, so nobody else is recorded.

**Planned (user, 2026-12-02).** A live Google Meet test in a browser once most features are
built (transcription, summaries). It checks browser detection (platform `other`, D3) end to
end; if Meet should be named as `meet`, that is the time to add tab identification.

## Known limits

- Any app with mic access not on the list (FaceTime, Slack huddles) is not detected yet.
