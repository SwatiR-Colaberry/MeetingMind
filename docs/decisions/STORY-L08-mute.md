# STORY-L08: following the call app's mute button

## Decisions

1. **Follow the app's own mute button; no second button** (user, 2026-12-28). One button to
   remember is the point of the story.
2. **Unreadable means not kept** (user, 2026-12-28). A lost sentence of your own is better than
   one recorded while muted. Call audio always records.
3. **Read Discord through its local interface (RPC).** The macOS Accessibility route did not
   work (error -25211). Discord limits the permission to the app owner's testers (up to 50)
   unless it approves the app.
4. **Silence in place of the mic, not removal,** so both sides stay lined up in time.
5. **No Discord reader in the watcher.** Discord is never detected automatically (STORY-001, Q1),
   so a detected call is always an app that cannot be read: not kept, logged, warned once.
6. **One audit line per start or stop of keeping,** not per reason change. A line that would only
   say "not read yet" waits up to 3 s so it can give the real reason.

## Limits

- Only Discord is read. In Zoom, Meet and other apps your side is missing.
- A headset button Discord does not see, or the Mac's input volume, is not followed.
- How fast a change takes effect has not been measured against the proposed 1 second.
- If the reason changes while the mic stays not kept (muted, then Discord quit), no new line.
