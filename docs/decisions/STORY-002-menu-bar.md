# STORY-002 — Decisions: menu-bar app and start at login

2026-12-02. Covers REQ-025 (start automatically, if enabled) and REQ-026 (run quietly in the
menu bar). The story said "use OS-specific APIs" and asked us to check with the project owner
first, because no such API is named in the plan. These are the owner's answers.

## D1. The menu-bar icon is a small Swift app

**Question.** Draw the menu-bar icon from a small Swift app, or from Python with the
rumps/PyObjC packages?

**Decision (owner).** A small Swift app, `MeetingMind.app`, built with `swiftc` the same way as
the `mmcapture` helper. It shows a menu-bar icon and no Dock icon (`LSUIElement`), and it runs
`python3 -m meetingmind run` as a child process.

**Why.** Swift is already in the toolchain for `mmcapture`, so this adds no third-party Python
package. All native macOS code stays in `native/macos/`. STORY-004 (the clear indicator for
active capture) can later change the same icon instead of adding a second one.

## D2. Start at login uses a per-user LaunchAgent

**Question.** Register auto-start with a LaunchAgent plist, or with Apple's `SMAppService`
login-item API?

**Decision (owner).** A LaunchAgent: `~/Library/LaunchAgents/com.meetingmind.agent.plist`,
written by `python3 -m meetingmind autostart on` and deleted by `autostart off`.

**Why.** It needs no code signing. It can be undone by deleting one file, so the user can
always turn auto-start off. It is easy to test, because the plist is just a file. macOS lists
it under System Settings → General → Login Items, where the user can see and switch it off.
`SMAppService` needs a properly bundled and signed app and is harder to undo from the command
line.

## D3. REQ-025 says "at login", not "at boot"

**Question.** macOS shows the menu bar only after a user has logged in, and a menu-bar app
cannot run before that. May we reword REQ-025?

**Decision (owner).** Yes. REQ-025 now reads "start automatically when the user logs in, if
enabled by the user." A reboot still passes, because macOS logs the user in afterwards (or
the user logs in) and the app starts then.

**Why.** The old wording promised something no menu-bar app can do. A requirement that cannot
be met as written is fixed, not quietly worked around.

## D4. Logout sends a quit request, not SIGTERM

**Finding (live restart test).** At logout macOS quit the app with a quit Apple event. The app
only handled SIGTERM, so it exited without stopping the watcher. The `--parent-pid` safety net
caught it (the watcher logged "parent gone"), but only by the backup path.

**Decision (owner).** Handle the quit request exactly like the Quit menu item: the app
implements `applicationShouldTerminate`, logs "macOS asked MeetingMind to quit", sends the
watcher SIGTERM and waits for it, then exits.

**How it is tested.** `test_a_macos_quit_request_stops_the_watcher_first` sends a real quit
request by process id (`NSRunningApplication.terminate` via osascript). It reaches only the test
build and needs no Accessibility access. It failed before the fix and passes after.

## D5. The menu says when it cannot record, and offers to fix it

**Question.** The watcher already refuses to record without the microphone or Screen & System
Audio Recording permission, but the menu said "Watching for calls" regardless. Should the menu
say so, and offer a way to grant them?

**Decision (owner).** Yes, plus a one-time message that the app lives in the menu bar.
- The app runs `meetingmind permissions --json` at launch, when the menu opens and every
  60 s. A missing permission turns the icon into a warning, and the menu reads
  "Not recording: permissions missing (microphone, system audio)".
- Until the first check answers, the menu says "checking permissions…". If the check fails,
  it says "permissions unknown". It never shows a plain "Watching for calls" without a
  confirmed answer.
- "Grant permissions…" shows the macOS prompts. macOS will not ask twice, so for anything still
  missing it opens System Settings at that permission and says what to turn on.
- The "running in the menu bar" message shows once, only after the icon is confirmed
  visible. `<data dir>/menubar-intro-shown` remembers that it was shown.

**Why.** "Watching for calls" while unable to record is a quiet lie, and the user would only
find out after a meeting went unrecorded.
