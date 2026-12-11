# STORY-003 — Decisions: notifications for meeting detection and transcript readiness

2026-12-04. Covers REQ-005 (notify when a meeting is detected and when its transcript is ready)
and SCENARIOS C3 (while screen sharing, use a private alert; after the call, list any gaps).
The story said "use OS notification APIs" and asked us to check with the project owner first,
because no notification API is named in the plan. These are the owner's answers.

## D1. "Meeting detected" uses the private alert; "transcript ready" is a macOS notification

**Question.** Show both notifications through the macOS notification centre, show both as the
private alert, or use the private alert for in-call events and a macOS notification for
after-call events?

**Decision (owner).** In a call, "meeting detected" always uses the **private alert**: a
small banner drawn by the menu-bar app, kept out of screen shares, with a short sound. After
the call, "transcript ready" is a normal **macOS notification**. If macOS notifications
are turned off or fail, the app shows the private alert instead. Each event is shown once,
keyed by meeting id and notification type.

**Why.** Project rule 2 (SCENARIOS): never tell the user only through something they may not
see. While presenting, Focus / Do Not Disturb often silences system notifications, and a
system banner can appear in the shared screen. macOS has no public API that says "the screen
is being shared", so the app cannot switch channels when sharing starts. Using the private
alert for every in-call event avoids needing to know. After the call the user is not
presenting, so a normal notification is fine, and it stays in Notification Centre as
history. The banner never blocks the screen or needs a click, so it does not interrupt the
meeting.

## D2. Build the "transcript ready" hook now; criterion 2 stays false until STORY-008

**Question.** Transcription (STORY-008) is not built, so nothing produces a "transcript ready"
event. Build STORY-008 first, mark criterion 2 passed using a test, or build the hook and leave
the criterion open?

**Decision (owner).** Build and test the "transcript ready" notification now, as a function
STORY-008 will call. Criterion 2 stays `passed: false` in `.colaberry/progress.json` until
STORY-008 really calls it when transcription finishes, and is ticked then.

**Why.** The criterion says "when the processing completes". Until there is processing,
ticking it would claim something the app does not do. A partly finished story is an expected,
honest state.

**Update 2026-12-11.** STORY-008 now calls the hook whenever a meeting's transcript is saved
(live or after the call). Criterion 2 is ticked; see docs/decisions/STORY-008-post-meeting.md.

## D3. The post-call gap reminder is one macOS notification

**Question.** After a call with capture gaps, show one notification, a window listing every
gap, or leave the reminder to STORY-004?

**Decision (owner).** When the call ends and it had gaps, show one macOS notification listing
them, e.g. "Not recorded: 2:38–2:41 PM (waiting for consent)". Show nothing when there were no
gaps.

**Why.** The engine already records every gap with its cause and times. One notification is
enough to remind the user, needs no click, and is in Notification Centre if missed. A window
that stays until dismissed would be more intrusive than the event needs.
