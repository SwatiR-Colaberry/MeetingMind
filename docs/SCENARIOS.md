# MeetingMind AI — Scenarios

What MeetingMind must do when a real call goes off the happy path. Each scenario names the
behaviour we decided, the requirement it sharpens, and the story whose tests must prove it.

- **Decided** — the behaviour is agreed; build and test it.
- **Open** — needs a decision before the story that owns it is built.

The requirement edits that follow from this file are in `docs/REQUIREMENTS.md`, marked
"Sharpened 2026-11-30". `.colaberry/plan.json` is the platform's and is not edited here.

## Two rules every scenario follows

1. **Never lose a recording silently.** Any time capture stops or pauses before the call ends,
   for any reason, MeetingMind writes a **capture gap**: start, end, cause, and who or what
   caused it. The transcript shows the gap where it happened ("Not recorded 2:38–2:41 PM:
   waiting for consent"), the summary mentions it, and the audit trail has a line for the
   pause and for the resume.
2. **Never tell the user only through something they may not see.** While the user is
   presenting or sharing their screen, system notifications are often silenced (Focus / Do
   Not Disturb) and the tray icon is out of sight. Anything that needs the user during a call
   uses the **private alert**: a small banner on the user's own screen that is excluded from
   the screen share (macOS and Windows both let an app keep a window out of capture), plus a
   short sound. After the call, a reminder lists every gap.

## Consent

| # | Scenario | Behaviour | State | Sharpens | Proved in |
|---|---|---|---|---|---|
| C1 | Someone joins after the consent notice | **Default: pause for everyone**, private alert ("Sam joined after the consent notice. Confirm they agreed, or capture stays paused"), tray dot amber, capture gap opened. Confirm → resume, gap closed. Stop → transcript ends at the join. Never resumes on its own. | Decided | REQ-018, REQ-020 | STORY-001, STORY-059 |
| C2 | The meeting notice already covers late joiners | **Setting:** "The meeting notice covers late joiners" (off by default). When on, and the invite or meeting chat says the call is transcribed, capture continues and the audit trail records which notice was relied on. | Decided | REQ-018 | STORY-001 |
| C3 | The presenter is screen-sharing when C1 happens | Private alert, not a system notification. The alert repeats every 60 s while paused. A post-call reminder lists the gap. | Decided | REQ-005, REQ-019 | STORY-003, STORY-004 |
| C4 | A participant says "please don't record this part" | The user presses Pause (a user gap, rule 1). Afterwards the user can delete a time range from the transcript and audio. | Open: is deleting a range enough, or must the app offer it immediately? | REQ-017 | STORY-046 |
| C5 | Webinar with hundreds of attendees | Individual consent is impossible; rely on the organiser's notice (C2) only if the user turns it on. Otherwise warn before capture starts. | Open | REQ-018 | STORY-001 |
| C6 | The user is a guest and the host forbids recording | MeetingMind cannot read host policy. The private alert at detection asks "Are you allowed to transcribe this call?" for meetings the user does not own. | Open | REQ-020 | STORY-001 |
| C7 | Participants in places with different consent laws | Out of scope for the build; the default (C1) is the strict choice. | Open | REQ-018 | — |

## Pause and resume

| # | Scenario | Behaviour | State | Sharpens | Proved in |
|---|---|---|---|---|---|
| P1 | The user pauses, then resumes | A user gap with both times and "paused by you". The transcript shows it inline; the summary says "Not recorded 11:15–11:19 (paused by you)"; nothing said during the gap is reported. | Decided | REQ-006, REQ-019 | STORY-046, STORY-059 |
| P2 | The user pauses and forgets | The private alert reminds after 5 minutes paused; the call ending closes the gap. | Decided | REQ-019 | STORY-046 |
| P3 | Paused, and the call ends | The gap's end is the call's end, never left open. | Decided | REQ-027 | STORY-001 |

## Detection

| # | Scenario | Behaviour | State | Proved in |
|---|---|---|---|---|
| D1 | Two calls at once | Capture only the call with active audio; the other is listed as "detected, not captured". | Open | STORY-001 |
| D2 | A call in a browser tab (Meet, Teams web) | Detected by the browser's audio activity plus the tab title where the OS allows; otherwise the user starts capture by hand. | Open | STORY-001, STORY-053 |
| D3 | A personal call is detected by mistake | Excluded apps are never captured (STORY-051); for others the detection alert has "Not a meeting". | Decided | STORY-001, STORY-051 |
| D4 | The meeting window stays open after the call | End = no call audio for 60 s and the platform's "in call" state gone; capture stops and the indicator turns off. | Decided | STORY-001 |
| D5 | Breakout rooms | One meeting; each room change is a line in the audit trail. | Open | STORY-001 |

## Devices and the computer

| # | Scenario | Behaviour | State | Proved in |
|---|---|---|---|---|
| H1 | Bluetooth headset drops mid-call | Switch to the next microphone within 2 s; a device gap for the seconds lost. | Decided | STORY-011, STORY-014 |
| H2 | Microphone permission revoked mid-call | Stop at once (never work around the OS), device gap, private alert. | Decided | STORY-015 |
| H3 | Laptop lid closed / computer sleeps | Gap from sleep to wake; resume only if the same call is still running. | Decided | STORY-010 |
| H4 | The platform's own recording runs too | Both run; MeetingMind adds nothing to the platform's recording. | Decided | STORY-001 |

## Failures

| # | Scenario | Behaviour | State | Proved in |
|---|---|---|---|---|
| F1 | The app crashes mid-call | Audio is written in short encrypted chunks; on restart, recover up to the last chunk and record a crash gap. | Decided | STORY-010 |
| F2 | Disk full | Stop capture before the disk is full, gap, private alert. | Decided | STORY-010 |
| F3 | Network drops | Local capture and local transcription carry on; only cloud steps wait. | Decided | STORY-010 |
| F4 | A 3-hour meeting | Processed in chunks; memory stays flat. | Decided | STORY-058 |

## Privacy

| # | Scenario | Behaviour | State | Proved in |
|---|---|---|---|---|
| V1 | Delete just the last 5 minutes | Range delete removes audio and transcript lines; the summary is regenerated. | Open (with C4) | STORY-020 |
| V2 | A password or card number is spoken | Flag likely secrets in the transcript for review; never send them to the cloud. | Open | STORY-029 |
| V3 | Exporting a transcript that includes someone who did not agree | Not possible: unconsented time is never captured (C1). | Decided | STORY-052 |
| V4 | A shared computer | Each OS user has their own encrypted store. | Decided | STORY-009 |
