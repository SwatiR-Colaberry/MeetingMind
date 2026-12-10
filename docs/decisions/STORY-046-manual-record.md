# STORY-046 — Decisions: manual recording (`python3 -m meetingmind record`)

The user's questions and the answers given, 2026-12-01. `/close-story STORY-046` copies each
one into the Build Notes **Architecture** tab and into `.colaberry/enrichment/STORY-046.json`
`decisions`. Built ahead of call detection for a Discord call the same day, with everyone's
agreement.

## Q1. What if I only record my part — will that work?

**Answer.** Yes. `--mic-only` records the microphone alone. With wired earphones the other
people's voices do not reach the mic, so the recording holds only the user's side: the least
sensitive option, and it skips system audio, the one path not yet proven with Discord. The
cost: the transcript has no other speakers.

**Decision (user).** Default is **both sides** (microphone + system audio); `--mic-only` is
the fallback when system audio fails the pre-call check or nobody wants their voice kept.

## Q2. Should `record` remind the user to tell participants?

**Decision (user).** Only when other people are recorded. "The reminder is not for everyone:
I will only record myself during my part of the call."

- Both sides: prints a reminder to tell everyone; consent record
  `participant_consent = confirmed_by_user` ("user confirmed everyone agreed").
- `--mic-only`: no reminder; prints "Microphone only: your own voice" with a tip to use
  earphones; consent record `participant_consent = own_voice_only`.
- Either way `capture.started` names the consent record and its `participant_consent`.

For the 2026-12-01 Discord call the user records only their own voice, during their part.

## How it behaves

- Meeting: platform `discord` by default (`--platform`), call id `manual-<UTC timestamp>`,
  optional `--label`. `discord` was added to the store's platforms; REQ-001 to follow.
- If capture cannot start, the meeting is ended (never left open) with `capture.failed`.
- If the helper dies mid-call: a `crash` gap opens, capture restarts in a new segment, the gap
  closes (`capture.resumed`). After 3 failed restarts it stops trying, says NOT RECORDING, and
  the gap closes when the user presses Ctrl+C.
- Fixed on the way: a dead helper being replaced was never reaped (one zombie per restart).

## Q3. Can the app itself start and stop a recording? (2026-12-09)

Asked after the first real Zoom call with the rebuilt app: the red dot stayed on for about a
minute after leaving, and the user is always in a muted Discord call (a company rule), which
MeetingMind never detects (`excluded_apps = ("discord",)`, engine.py).

**Decision (user).** Both, from the menu bar, for any call:

- **Start recording…** for a call MeetingMind does not detect (Discord and the like). It runs
  the same manual recording as `meetingmind record`, as a child of the app (`--parent-pid`, so
  it never records on after the app is gone). Platform `other`: the app cannot tell which call
  app it is. Offered only while nothing is recording.
- **Stop recording** ends what is recording now: the app's own manual recording (SIGTERM, the
  same as Ctrl+C), or a detected call (Zoom). For a detected call the app leaves a request file
  in `<data dir>/requests/`; the watcher acts on it at its next tick, ends the meeting
  ("stopped by user"), and ignores that call until it is over, so it is not picked up again
  while the user is still in it. A request older than 30 s is dropped with an audit line, so a
  click while the watcher was down cannot stop a later call.

## Q4. What does Start ask first? (2026-12-09)

**Decision (user).** Ask every time, with the same two choices as the terminal command (Q1, Q2):
"Both sides: everyone on the call agreed" (reminder, `confirmed_by_user`) or "Only my voice"
(microphone only, `own_voice_only`), or Cancel.

## Q5. Why does the red dot stay on after a call, and can it end sooner? (2026-12-09)

**Answer.** After the in-call signal goes, a call stays open for 60 s (`end_silence_s`), because
some apps switch the microphone off while muted and a mute must not split one meeting. What is
known: Meet in a browser, Webex and most desktop apps keep the microphone on while muted; some
browser apps with a "true" software mute switch it off. Zoom does not need the wait: its
in-call process (CptHost) runs until the user leaves, muted or not.

**Decision (user, 2026-12-10).** "Keep the recording on for a few seconds for all apps; only
for apps that switch off the recording when they go on mute, keep the 60-second wait."

- A call closes 5 s after its last call signal (`Settings.end_silence_s`), for Zoom, Teams,
  Webex and Skype: Zoom through CptHost; the others warn "you are muted" when you speak, so
  they keep the microphone running while muted.
- 60 s (`mute_end_silence_s`) for `mic_off_when_muted = ("other", "whatsapp")`: a browser call
  cannot be told apart by site, and some call sites switch the microphone off on mute;
  WhatsApp is not measured. An app shown to keep its microphone on can be taken off the list.
- One setting drives both waits: the detector's grace period (`grace_for=end_delay_s`) and the
  engine's end-of-call rule, so the two cannot disagree.
- Manual recordings are unchanged: they end only on Stop (Q3) or when their process exits.

## Q6. Should Start be offered when no call app is in a call? (2026-12-09)

Asked after trying Start with only Discord open: Start was offered whatever was running, and
recorded the microphone call or no call. STORY-046 lists "start without a detected meeting" as
a failure path.

**Decision (user).** Offer Start only while a call app or browser has the microphone running
(Discord included: it is not auto-detected, but it is a call). Otherwise it is greyed out:
"Start recording… (no call app is using the microphone)".

- The watcher already reads which apps hold the microphone every tick; it now writes the call
  apps among them into `indicator.json` (`calls_using_mic`), which the app reads every second.
  No extra process when the menu opens.
- Unknown is not "no call": when the watcher is not reporting, its reading failed, or it is the
  process-list fallback (no microphone information), Start stays offered.
- Found on the way: the menu enables its items itself, so `isEnabled = false` was ignored
  (also for "Grant permissions…" while waiting for macOS). Greying out is now done in
  `validateMenuItem`.

Also seen: a recording of 11 s stopped from the menu showed no grey dot. Expected: its
transcript was finished within the same second, and the menu checks the state once a second.

## Q7. Pause and Resume were missing: build them now? (2026-12-10)

Found by the `/close-story` review: STORY-046's criteria 2 and 3 (pause, then resume from
where it left off) had no control the user could reach. The engine could pause (a "user" gap)
and the icon could show a pause mark, but the menu had only Start and Stop.

Options: build Pause and Resume now and close with all three criteria, or close with 1 of 3
and add them later.

**Decision (user).** Build them now.

- **Pause recording** / **Resume recording** in the menu, for a recording started from the menu
  (the app sends its child SIGUSR1 / SIGUSR2) and for a detected call (a `pause` / `resume`
  request file, like Stop).
- A pause is a `user` capture gap: the transcript and summary show it (P1, P2), the meeting
  stays one meeting, and capture goes on in it after Resume. The watcher never resumes a user
  pause by itself.
- After 5 minutes paused, one reminder per pause (`pause_reminder`): "still paused".
- A pause that does not take becomes a stop (never "paused" while audio is still kept); a
  resume that fails leaves the call paused and says so.
- A recording run by `meetingmind record` in a terminal cannot be paused or stopped from the
  menu; the user is told to use that terminal (review finding: Stop used to do nothing there
  and say nothing).

## Real-app check of Pause and Resume (2026-12-10)

In the rebuilt app, on a recording started from the menu and on a detected Google Meet call:
red dot -> pause mark -> red dot, one meeting, one closed `user` capture gap ("paused by the
user from the menu"). Criteria 2 and 3 are claimed from this.

## Q8. Dropped calls and back-to-back calls (OPEN, R&D, 2026-12-10)

How it works today (read from `meetingmind/adapters.py`, not yet tried live): calls are tracked
per app. Calls in different apps are separate meetings. In the same app, if the microphone is
quiet for longer than the end delay (5 s; 60 s for browsers and WhatsApp), the meeting ends and
the next use of the microphone starts a new one. A shorter quiet spell keeps the same meeting.

Two problems:
- **Dropped by mistake:** leave a Zoom call and rejoin after 10 s, and you get two meetings.
- **Back to back:** two Meet calls less than 60 s apart become one meeting. That trade-off was
  accepted so that muting does not split a call. Telling the calls apart needs the tab title,
  the URL or the call's own id (a new feature).

The user wants R&D and a rule simple enough to explain to others. Not decided yet.

### Q8 R&D log

**Probe 1 (2026-12-10): can we see which call it is?** `CGWindowListCopyWindowInfo` returns
window titles once screen-capture access is granted (the app already has it for system audio).
No new permission is needed. Seen on the user's Mac, no call running:
- Discord: `Conference Room (Plano) | Colaberry Virtual Office - Discord`. The voice room
  name is a usable call id.
- Firefox and Safari: the title of each window's *front* tab only. A Meet tab that is not in
  front cannot be seen this way.
- Zoom: no meeting window while not in a meeting.

Still to learn, with a live call:
- The Meet tab title during a call (expected `Meet - abc-defg-hij`, which carries the code).
- The Zoom meeting window title (expected the generic `Zoom Meeting`, so no id).
- Whether Safari and Chrome tab addresses can be read with AppleScript. This needs the one-time
  "Automation" permission; Firefox has no AppleScript support for addresses at all.

**Probe 2 (2026-12-10, live, times IST): Meet in Firefox and Zoom, with the app running.**

What happened against what MeetingMind made:

| Real calls | Window title seen | MeetingMind made |
|---|---|---|
| Meet `xjb-sibj-rjd` 18:38, went to other tabs 18:39:48 to 18:40:32, left and rejoined about 18:41:12 | `Meet - xjb-sibj-rjd` while the tab was in front; other tab titles while away; still the code on the "you left" page | one `other` meeting, 18:38:29 to 18:45:01, with no gap |
| A different Meet `dcn-puue-fqj` 18:42:20 to 18:44:06 | `Meet - dcn-puue-fqj` | merged into the same meeting (wrong) |
| Zoom meeting, ended for all | no title at all | `zoom` meeting 18:43:46 to 18:44:46 |
| A new Zoom meeting (the old id was "invalid": a meeting ended for all cannot be rejoined) | no title | a second `zoom` meeting 18:45:32 to 18:46:16 (right) |

Findings:
1. The Meet code is in the tab title, but only while that tab is in front. Away from it, the
   code is simply unknown; it has not changed.
2. The title does not show when a call ends (the "you left" page keeps the code). The
   microphone does. So the microphone says *when*, and the title says *which call*.
3. Today, two different Meet calls 2 minutes apart became one meeting. Reading the code would
   have split them at 18:42:20.
4. A dropped-and-rejoined Meet (the same code within 60 s) correctly stayed one meeting, but no
   gap was recorded for the time away.
5. Zoom shows no window title this way, so Zoom needs another source (the Accessibility API, or
   the calendar) or the time rule. Rejoining an ended Zoom meeting is impossible anyway, so
   "Zoom: a new mic session after the end delay is a new meeting" is mostly right.
6. Discord shows the voice room name.

**Decision (user, 2026-12-10):** build the rule as a new story after STORY-008 (proposed for r1):
the microphone decides *when* a call stops and the meeting code decides *which call* it is. The
same code within **5 minutes** is the same meeting, with a "left and rejoined" gap. A different
code is always a new meeting. With no code (Zoom today), a new session after the end delay is a
new meeting, and the user can merge two meetings afterwards. Only call codes are read, never other
window titles. Zoom keeps its local data encrypted, so a Zoom meeting id would need the
Accessibility API or the calendar; that is research for later. The user will try rejoining a Zoom
meeting by its personal meeting id. The test meetings of 2026-12-10 are kept for testing STORY-008.
