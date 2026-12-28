# STORY-L08 — When I am muted, I am not recorded

As someone on a call, I want MeetingMind to stop keeping my microphone when I mute in the call app, so that what I say while muted is never recorded and I only have one button to remember.

**Release:** r1 · Real-Time Transcription
**Owner:** User
**Local story:** lives only in this repo, not in `.colaberry/plan.json` or `progress.json`.
**Status:** approved 2026-12-28, not built.

## The rule, for every app

My microphone is kept only when MeetingMind can confirm I am not muted. In an app it cannot read yet, my mic is not kept at all, and call audio still records.

Order of support: Discord (this story), then Zoom, then Google Meet. Each app is tested before it counts as supported.

## What was tested (2026-12-28)

Discord's local interface (RPC) reported mute and deafen changes through its own change notices, on this Mac. Deafening while unmuted reports `mute=no, deaf=yes`, so both flags count. The macOS Accessibility route did not work (error -25211).

## Acceptance

Following Discord

- [ ] Given a Discord call is being captured, when I mute or deafen in Discord, then microphone audio from that time is not kept or transcribed, and the other side of the call keeps recording
- [ ] Given I was muted or deafened, when I am neither, then microphone audio is kept again in the same meeting, at the right place in time
- [ ] Given I am already muted when capture starts, when the first audio arrives, then none of my microphone audio is kept

When the state cannot be read

- [ ] Given a Discord call is being captured, when the mute state cannot be read (not yet known, Discord closed, sign-in refused or expired), then microphone audio is not kept, call audio keeps recording, and a private warning is shown once
- [ ] Given the state could not be read, when it can be read again, then the microphone follows it again without restarting the meeting

Knowing what happened

- [ ] Given a Discord call is being captured, when I look at the menu bar, then it shows whether my microphone is being kept
- [ ] Given the microphone stops or starts being kept, when it happens, then the audit log has one line with the time and reason, and no transcript text
- [ ] Given a call in an app MeetingMind cannot read yet, when it is captured, then microphone audio is not kept, call audio keeps recording, and a private warning is shown once

Sign-in

- [ ] Given I approved MeetingMind in Discord once, when it starts again, then it does not ask again, and the client secret and sign-in are held in the Mac's Keychain, never in the repo or a log

## Proposed, change if you like

- "Not kept" means silence is saved in place of the mic audio, so the two sides stay lined up.
- A Discord call is one recorded with platform `discord` (the default for `record`).
- Until Discord is set up, a Discord call is treated like any app that cannot be read.
- `record --mic-only` (a meeting in the room, no call app) keeps the mic as today: there is no mute button to follow.
- A change takes effect within 1 second.

## Limits

- Only Discord is read in this story. Until Zoom and Google Meet are supported, my side is missing from those calls.
- Discord limits this permission to the app owner's testers (up to 50) unless Discord approves the app.
- Mute done elsewhere (a headset button that Discord does not see, or the Mac's input volume) is not followed.
