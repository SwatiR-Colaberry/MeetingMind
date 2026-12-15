# STORY-L01: telling calls apart by their meeting code

The rule (user, 2026-12-10, Q8 in `STORY-046-manual-record.md`): **the microphone decides when a
call stops; the meeting code decides which call it is.** Same code within 5 minutes: the same
meeting, with a "left and rejoined" gap. A different code: a new meeting. No code: the time rule,
and the user can merge two meetings afterwards.

## Q&A with the user (2026-12-11)

**Q1. While waiting up to 5 minutes for a rejoin, what happens to the meeting?**
Options: (a) hold it open, paused, with a "left" gap; a rejoin resumes it, otherwise it ends at
the moment it was left; cost: for Meet calls with a code, the transcript and its "ready" notice
come about 5 minutes later; (b) end it at once and reopen it on a rejoin, throwing away a
transcript that may already have been made.
**Answer: (a), hold it open, paused.**

**Q2. What does "merge" do?**
Options: (a) link the later meeting to the earlier one, in one database step that can be undone;
history shows one meeting, Meeting Details shows both parts in order with a "left and rejoined"
mark; the audio and transcript files stay as they are; (b) combine the files: re-encrypt the
second meeting's audio into the first, shift and append its transcript, remove the second.
**Answer: (a), link them.**

## Design (mine, the user was not asked)

- **Only codes leave the helper.** `mmcapture call-codes` matches each window title against the
  Meet title format (`Meet - abc-defg-hij`, optionally `(n) ` in front) inside the helper and prints
  only `{bundle, kind, code}`; titles never reach Python, logs or the audit trail. Python checks
  every code against its format again and refuses anything else without repeating it.
- **What can be seen.** A Meet tab shows its code only while it is its window's front tab.
  Measured 2026-12-11: windows that are not on screen (minimised, another desktop) have empty
  titles, so their code is unknown too. Unknown is never a change. Two different codes on screen
  and ours not among them is unknown as well.
- **Who decides what.** The detector (`AudioActivityDetector`) decides the call id: a different
  code is a new id at once, even while the microphone stays on; a call whose code was seen is held
  330 s after its grace period, and the next microphone use with the same code, or with no code
  visible yet (the tab not in front), gets the same id back. The engine decides the meeting: after
  the end delay a call with a code is paused with a `left` gap, not ended; a rejoin resumes
  capture and closes the gap with "left and rejoined"; after 300 s it ends **at the moment it was
  left** (`end_meeting(at=...)`); a live call with a different code on the same app ends the other
  meeting now (`meeting.split`), at the moment it was left if it was waiting.
- **A rejoin before the code is visible** is taken as a rejoin. If a different code then appears,
  the split rule makes a new meeting from then on; the few seconds before land in the old one.
- **The wait is not a paused recording.** The menu bar shows nothing for a meeting that is only
  waiting for a rejoin (you are not in a call), and the after-call reminder does not list the
  wait that never ended in a rejoin. A rejoined gap is listed ("you left the call").
- **Failure paths.** Titles unreadable (no screen-capture permission) or the helper failing: the
  time rule, and one `call_codes.unavailable` audit line per change (plus `call_codes.recovered`).
  A rejoin whose capture will not restart keeps the gap open, is tried 3 times, then says so.
  A restart while waiting keeps the code (from `meeting.call_code`) and the deadline (the gap).
- **Audit lines** (criterion 6): `meeting.call_code` {code}, `meeting.left` {code, gap, window},
  `meeting.rejoined` {code, away_s}, `meeting.split` {code, new_code, new meeting, reason},
  `meeting.ended` (reason names the code; `ended_at` when earlier than the line),
  `meeting.merged` / `meeting.unmerged` {codes or "unknown", reason, by}. Every line has its time.
- **Merge.** `python3 -m meetingmind merge FIRST SECOND`, `merge --undo PART`. A table
  `meeting_parts` links a part to the meeting it continues. Refused: the same meeting, an open or
  deleted one, different apps, the later one given first, a part as the target, a meeting with
  parts of its own as the part. Deleting either meeting removes the link (`meeting.unmerged`,
  reason "deleted"). History lists the meeting once with its parts under it. Meeting Details of a
  merged meeting shows all parts in order, timed from the first start, with "left and rejoined:
  N min not recorded" on the first line of each later part; it is read-only (each part keeps its
  own file; a part opened on its own can still be corrected), and replay plays the part's audio.
- **Platform.** Meet in a browser is still recorded as platform `other`; the code tells calls
  apart, not which app. Discord's voice room name is not read: Discord is not recorded by default.

## Live test, 2026-12-11

Run against the real app and helper with a local test page in Safari (title "Meet - CODE",
microphone on), opened and closed on a timer. Rejoin in 104 s: one meeting with a gap. Another
tab for 2 min: no gap. A different code seconds later: split. A rejoin after 6 min: a new
meeting. Two Zoom meetings merged with the command. The audit trail verified clean.

It found one flaw: the end delay (60 s) was counted as part of the call. A call left at 22:49:38
was paused and ended at 22:50:38, and a split ended the first call at the moment the second was
noticed (20 s late). Fixed: a pause or end now takes the moment the microphone was last seen on
(`Store.open_gap(at=)`, the same rule as `end_meeting(at=)`; the audit line says `began_at`).
The 5-minute rejoin window now counts from that moment too, and `away_s` is the real time away.

## Open

- The real Meet window title was not checked (the test page imitates it); one real Meet call.
- Zoom meeting ids (Accessibility API or the calendar), Teams titles.
- The menu-bar app has no merge button yet; merging is the command above.

## Merge from Meeting Details (2026-12-14)

The user asked for a merge button. A menu bar item was rejected: the menu bar app has no meeting
list, so it would need a picker in Swift and a rebuild for a rare action. Built in Meeting
Details instead (decided with the user):
- `GET /api/transcript` carries `merge`: meetings that could be merged (same app, ended, not
  deleted, nearest in time), the parts already merged in (each with Undo), and the meeting this
  one is part of.
- `POST /api/merge {other_id}` and `POST /api/unmerge {part_id}` call the same store methods as
  the command, so the same rules and audit lines apply (`merged_by` says "in Meeting Details").
  The earlier meeting becomes the one shown. Asking twice changes nothing.
- The page asks before merging, refuses while corrections are unsaved, and shows a refusal's
  reason. `Store.merge_problem` is the one place that says why two meetings cannot merge.

### After the first real use (2026-12-14)

The user found the page confusing: it did not say what was already merged or which meeting to
pick, and an unrelated test call was merged into a Zoom call from three days earlier (undone
since). Changed:
- The page says "Combine" and "Separate", lists the recordings in a combined call, and labels
  each choice with its time, length and distance from this call. No commands or ids on screen.
- The page offers only recordings within 12 hours (`OFFER_WITHIN_S`). The `merge` command still
  allows any distance.
- A recording may be combined between two parts if it overlaps none of them. Before, one that
  had been separated from the middle could never be put back.
- Still open: a combined call is read-only, and the page cannot open its second recording to
  correct it. The redesign mockup is in `docs/mockups/`, not yet applied.

### Meeting Details redesign (2026-12-14)

The user found the transcript hard to read, saw a mockup (`docs/mockups/meeting-details.html`)
and approved it. Lines from one speaker read as one paragraph; click a sentence to play or
correct it. Editing is still a textarea per line and the text stays selectable.
This changes the default of Q48: likely echo, and lines that are only sounds, are now hidden
until "Show echo and noise" is ticked. Nothing is removed from the transcript.

## Google Meet label after the desktop verification run (2026-12-15)

A Claude desktop run joined real Meet calls in Chrome. The code was read and logged and the
leave and gap were right, but `history` said "browser" and the page "Other app", because the
platform comes from the process list. Decided (mine; the user approved the commit): a browser
call that has a `meeting.call_code` is shown as Google Meet with its code, in `history` and in
the Meeting Details header. The stored platform stays "other", because the open-call lookup and
the merge check use platform and call id. Meet is the only kind of code read today. Not done:
the Meet call title, and the "You and Remote" wording. Commit 0fb5338.

## A left call closes within 20 seconds, and the same code merges by itself (2026-12-15)

In the desktop verification run the user found the wait after leaving a call too long: a
browser call stayed open 60 s after the microphone stopped, then 5 more minutes held "paused"
in case the same code came back, and Meet itself lets a person rejoin at once. Asked which
design to use, the user chose: the recording closes within 20 s of the microphone stopping,
and a later recording of the same meeting code is merged into the earlier one automatically.
- `mute_end_silence_s` is 20 s (was 60 s). A mute of more than 20 s now ends the recording;
  the meeting code brings the call back as a part of the same meeting, so nothing is lost
  except the muted stretch, shown as "left and rejoined: N min not recorded".
- `rejoin_window_s` is 0: a coded call is no longer held paused; it ends like any other call.
- `auto_merge_window_s` is 300 s: when a coded meeting ends, it is merged into an earlier ended
  meeting of the same app and code that ended no more than 300 s before it began. The earlier
  meeting is the one the merge page shows; a chain of rejoins merges into the first. A refused
  merge is written to the audit trail ("meeting.auto_merge_skipped"), never dropped.
- The merge is the same link the user makes by hand, so "Separate" undoes it.
- First real timing: see "Timed on a real call" below.

### Timed on a real call (2026-12-15, after restarting the app)

A Meet call (code kqp-gdmu-xss) in Chrome, the app restarted on the new code. Local times:
detected and capture started 22:54:01; the microphone stopped 22:54:33; `capture.stopped` and
`meeting.ended` ("no call audio and no in-call state for 20s") 22:55:08. So the recording
closed 35 s after the microphone stopped, not 20 s. The engine counts the call's audio as a
sign of life as well as the microphone, and the last sign was about 14 s after the microphone
stopped (most likely the Meet tab's audio output; not confirmed), then the 20 s delay ran.
Options were to cut the browser delay to 5 s (about 19 s in practice, but more splits when
someone is muted and silent for more than 5 s) or keep 20 s. The user chose to keep 20 s.
So "closes within 20 s" means 20 s after the call's last sign of life, about 35 s after leaving
in practice. The automatic merge was then tried on a real rejoin of the same code: the first meeting ended 22:55:08, the second began 22:58:43 and closed 22:59:55. History showed "+ rejoined 4 min later"; the trail has `meeting.merged` with merged_by `automatic`, away_s 214, both codes the same and the reason "the same meeting code came back within the rejoin window"; Meeting Details showed "2 recordings combined" and "Left and rejoined: 4 min not recorded". That first rejoin had no speech; line order was checked on the later run below.

### Test A and Test E on the new code (2026-12-15)

A fresh run on the new code (2026-12-15, code mkm-gciv-sdj, spoken test sentences): left for about 90 s, rejoined; merged as automatic (84 s away); Meeting Details showed the first sentence, "Left and rejoined: 1 min not recorded", then the second sentence, in order. Separate then Combine were clicked in Meeting Details: both worked, the trail logged the undo and the manual merge (merged by the user), and the integrity check found no problems. Not run: another tab in front (Test D), and whether the "detected a call" notice showed again on the rejoin.
