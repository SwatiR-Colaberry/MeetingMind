// MeetingMind.app: the menu-bar app (STORY-002, REQ-025 and REQ-026).
//
// It shows one menu-bar icon (no Dock icon) and runs the watcher as a child process:
//     <python> -m meetingmind --data-dir <dir> run --startup manual|automatic --parent-pid <me>
// The watcher's output and this app's own lines go to <data dir>/logs/meetingmind.log.
//
//   MeetingMind [--startup manual|automatic]
//       manual (the default) when the user opens the app; automatic only from the login
//       LaunchAgent that `python3 -m meetingmind autostart on` writes. The watcher writes the
//       mode to the audit trail as app.started.
//
// Only one copy runs at a time: it holds an exclusive lock on <data dir>/menubar.lock, and a
// second copy logs "already running" and exits 0. So the login agent plus a manual open never
// start two watchers.
//
// Quit (the menu item, a macOS quit request, or SIGTERM) sends SIGTERM to the watcher so it
// can record its quit gap, waits up to QUIT_WAIT_S, then SIGKILLs it. At logout and restart
// macOS sends a quit request (an Apple event), which AppKit hands to applicationShouldTerminate.
//
// If the watcher stops on its own it is restarted after 2, 4 and 8 s, at most 3 times in 10
// minutes. Then the icon turns into a warning triangle, the menu says why, and "Restart
// watcher" lets the user try again. If python cannot be started at all, that happens at once.
//
// "Start at login" in the menu runs `autostart on|off` (meetingmind/autostart.py) with a
// timeout; its checkmark is whether the LaunchAgent file exists. Two seconds after launch the
// app checks its icon is really visible (a full menu bar hides icons silently) and, if not,
// logs a warning and shows one small window saying so. MM_FORCE_ICON_HIDDEN and MM_NO_ALERTS
// are for tests.
//
// Permissions: the app runs `meetingmind permissions --json` at launch, when the menu opens and
// every PERMS_RECHECK_S. If the microphone or system audio (System Audio Recording Only) is
// not allowed, the icon shows a warning, the menu says "Not recording: permissions missing" and
// offers "Grant permissions…": that shows the macOS prompts, then opens System Settings at the
// first permission still missing. The watcher keeps running either way; it already refuses to
// record without permission (engine.py), so the menu only has to say so honestly.
//
// The first time the icon is confirmed visible, one small window says MeetingMind runs in the
// menu bar; <data dir>/menubar-intro-shown records that it was shown.
//
// Test switches: MM_NO_ALERTS (no windows, no System Settings), MM_PERMS_RECHECK_S, MM_ALERT_SHOW_S, and
// MM_TEST_HOOKS, with which SIGUSR1 stands in for choosing "Grant permissions…" and SIGUSR2
// for "Data processing…", and <data dir>/test-menu-action ("start" or "stop") for Start and
// Stop recording, whose consent answer then comes from MM_TEST_RECORD_CHOICE.
//
// Where things are: Info.plist keys MMRepoRoot and MMPython (set by scripts/build_menubar.sh),
// overridable with the environment variables MM_REPO, MM_PYTHON and MM_DATA_DIR (used by
// tests/test_menubar.py).
//
// Exit codes: 0 quit or already running, 2 bad usage, 3 cannot open the data folder or log.

import AppKit
import Foundation
import UserNotifications

let QUIT_WAIT_S = 5.0
let STARTUP_MODES = ["manual", "automatic"]
// A watcher that stops on its own is restarted after these waits, at most this many times in
// RESTART_WINDOW_S; then the icon turns to a warning and the user decides (Restart watcher).
// MM_RESTART_DELAYS="0.1,0.1,0.1" shortens the waits for tests/test_menubar.py.
let RESTART_DELAYS_S: [Double] = {
    if let v = ProcessInfo.processInfo.environment["MM_RESTART_DELAYS"] {
        let parsed = v.split(separator: ",").compactMap { Double($0) }
        if !parsed.isEmpty { return parsed }
    }
    return [2, 4, 8]
}()
let RESTART_WINDOW_S = 600.0
let AUTOSTART_TIMEOUT_S = 15.0
let ICON_CHECK_AFTER_S = 2.0
// The python side tries the helper 3 times with 5 s each; this covers that plus startup.
let PERMS_CHECK_TIMEOUT_S = 25.0
let DATA_PROCESSING_TIMEOUT_S = 15.0
let PERMS_REQUEST_TIMEOUT_S = 170.0                     // python waits 150 s for the user
let PERMS_RECHECK_S: Double = {
    if let v = ProcessInfo.processInfo.environment["MM_PERMS_RECHECK_S"], let d = Double(v) {
        return d
    }
    return 60
}()
let PERM_NAMES = ["microphone": "microphone", "system_audio": "system audio"]
let PERM_ORDER = ["microphone", "system_audio"]
let PERM_SETTINGS = [
    "microphone": "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone",
    // System audio is a Core Audio tap (Q47): its "System Audio Recording Only" list sits in the
    // Screen & System Audio Recording pane, which this anchor opens.
    "system_audio": "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
]
let NO_ALERTS = ProcessInfo.processInfo.environment["MM_NO_ALERTS"] != nil
let TEST_HOOKS = ProcessInfo.processInfo.environment["MM_TEST_HOOKS"] != nil
let AGENT_PLIST = FileManager.default.homeDirectoryForCurrentUser.path
    + "/Library/LaunchAgents/com.meetingmind.agent.plist"   // see meetingmind/autostart.py

// ---- configuration -------------------------------------------------------------------------

func setting(_ env: String, _ plistKey: String, _ fallback: String) -> String {
    if let v = ProcessInfo.processInfo.environment[env], !v.isEmpty { return v }
    if let v = Bundle.main.object(forInfoDictionaryKey: plistKey) as? String, !v.isEmpty { return v }
    return fallback
}

func startupMode() -> String {
    let args = Array(CommandLine.arguments.dropFirst())
    var mode = "manual"
    var i = 0
    while i < args.count {
        if args[i] == "--startup", i + 1 < args.count {
            mode = args[i + 1]; i += 2
        } else if args[i].hasPrefix("-psn_") {
            i += 1                                      // added by older Finder launches
        } else {
            FileHandle.standardError.write("MeetingMind: unknown argument \(args[i])\n".data(using: .utf8)!)
            exit(2)
        }
    }
    if !STARTUP_MODES.contains(mode) {
        FileHandle.standardError.write("MeetingMind: --startup must be manual or automatic\n".data(using: .utf8)!)
        exit(2)
    }
    return mode
}

let home = FileManager.default.homeDirectoryForCurrentUser.path
let dataDir = setting("MM_DATA_DIR", "MMDataDir", home + "/Library/Application Support/MeetingMind")
let repoRoot = setting("MM_REPO", "MMRepoRoot", FileManager.default.currentDirectoryPath)
let python = setting("MM_PYTHON", "MMPython", "/usr/bin/python3")
let logPath = dataDir + "/logs/meetingmind.log"
let introMarker = dataDir + "/menubar-intro-shown"

// ---- the log -------------------------------------------------------------------------------

func openLog() -> Int32 {
    do {
        try FileManager.default.createDirectory(atPath: dataDir + "/logs",
                                                withIntermediateDirectories: true,
                                                attributes: [.posixPermissions: 0o700])
    } catch {
        FileHandle.standardError.write("MeetingMind: cannot create \(dataDir)/logs: \(error)\n".data(using: .utf8)!)
        exit(3)
    }
    let fd = open(logPath, O_WRONLY | O_APPEND | O_CREAT, 0o600)
    if fd < 0 {
        FileHandle.standardError.write("MeetingMind: cannot open \(logPath): errno \(errno)\n".data(using: .utf8)!)
        exit(3)
    }
    return fd
}

let logFD = openLog()
let logHandle = FileHandle(fileDescriptor: logFD, closeOnDealloc: false)

func log(_ message: String) {
    let stamp = ISO8601DateFormatter().string(from: Date())
    logHandle.write("\(stamp) [MeetingMind app] \(message)\n".data(using: .utf8)!)
}

// ---- one copy at a time --------------------------------------------------------------------

func takeSingleInstanceLock() -> Bool {
    let fd = open(dataDir + "/menubar.lock", O_RDWR | O_CREAT, 0o600)
    if fd < 0 {
        log("cannot open the lock file (errno \(errno)); quitting rather than risk two watchers")
        return false
    }
    // Held until this process ends; the kernel releases it even after a crash. fd stays open.
    return flock(fd, LOCK_EX | LOCK_NB) == 0
}

// ---- activity indicator (STORY-004) --------------------------------------------------------
//
// The watcher writes <data dir>/indicator.json every tick: {"state", "since", "written_at"}
// (meetingmind/indicator.py; decisions in docs/decisions/STORY-004-indicator.md). The app
// reads it every OUTBOX_POLL_S and shows the state in the icon and the menu's status line:
// recording (red), paused, transcribing; "off" shows the usual watching/permissions state.
// A file written more than INDICATOR_STALE_S ago, or one that cannot be read, shows "State
// unknown", never "off": if the watcher has stopped reporting, the app cannot prove that
// capture stopped. A file older than the current watcher is a leftover from a previous run:
// it is ignored for INDICATOR_STALE_S after the watcher starts, then counts as stale.
// Each change of the state shown is logged: "indicator shown: <state>".

let indicatorPath = dataDir + "/indicator.json"
let INDICATOR_STALE_S: Double = {
    if let v = ProcessInfo.processInfo.environment["MM_INDICATOR_STALE_S"], let d = Double(v) { return d }
    return 10.0
}()
let INDICATOR_STATES = ["recording", "paused", "transcribing", "off"]
/// The small mark shown to the LEFT of the waveform for an activity state. Decided 2026-12-08:
/// swapping the whole icon for a full-size symbol was too big, so the waveform always stays.
/// nil in a Look: its symbol is shown on its own (the warning triangle).
enum Marker: String { case redDot = "red dot", pauseMark = "pause mark", greyDot = "grey dot" }
struct Look {
    let symbol: String; var marker: Marker? = nil; let red: Bool; let fallback: String
    let text: String
}
let INDICATOR_LOOK: [String: Look] = [
    "recording": Look(symbol: "waveform", marker: .redDot, red: true, fallback: "● REC",
                      text: "● Recording"),
    "paused": Look(symbol: "waveform", marker: .pauseMark, red: false, fallback: "MM ||",
                   text: "Paused: not recording"),
    "transcribing": Look(symbol: "waveform", marker: .greyDot, red: false, fallback: "MM …",
                         text: "Transcribing on this Mac"),
    "unknown": Look(symbol: "exclamationmark.triangle", red: false, fallback: "MM?",
                    text: "State unknown: the watcher is not reporting (see log)"),
]

/// The marker as a small coloured glyph. Text, not an image: text colours are resolved when
/// drawn, so the pause mark follows light and dark menu bars like the template waveform does.
func markerTitle(_ marker: Marker) -> NSAttributedString {
    let glyph: String, color: NSColor, size: CGFloat
    switch marker {
    case .redDot: glyph = "●"; color = .systemRed; size = 8
    case .greyDot: glyph = "●"; color = .systemGray; size = 8
    case .pauseMark: glyph = "❚❚"; color = .labelColor; size = 6
    }
    return NSAttributedString(string: glyph, attributes: [
        .font: NSFont.systemFont(ofSize: size), .foregroundColor: color])
}

func parseUTC(_ text: String) -> Date? {
    let f = DateFormatter()
    f.locale = Locale(identifier: "en_US_POSIX")
    f.timeZone = TimeZone(identifier: "UTC")
    f.dateFormat = "yyyy-MM-dd'T'HH:mm:ss.SSS'Z'"
    return f.date(from: text)
}

/// One reading of indicator.json: the state with its write time, or why it cannot be used.
/// callsOnMic: the call apps with the microphone running (STORY-046, Q6); nil when the watcher
/// cannot tell (no reading, or an older watcher that does not write it).
func parseIndicator(_ data: Data) -> (state: String, writtenAt: Date, callsOnMic: [String]?)? {
    guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
          let state = obj["state"] as? String, INDICATOR_STATES.contains(state),
          let written = obj["written_at"] as? String, let at = parseUTC(written)
    else { return nil }
    return (state, at, obj["calls_using_mic"] as? [String])
}

// ---- the microphone (STORY-L08) -------------------------------------------------------------
//
// The recorder writes <data dir>/mic.json about once a second: {"kept", "written_at", "pid"}.
// While recording, the status line adds what it says. No file: nothing to add (only my voice).
// A file that is old, unreadable or says null shows "mic unknown", never "kept". A file left
// by a process that is gone is ignored.

let micPath = dataDir + "/mic.json"

func readMic(now: Date = Date()) -> String? {
    if !FileManager.default.fileExists(atPath: micPath) { return nil }
    guard let data = FileManager.default.contents(atPath: micPath),
          let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
    else { return "mic unknown" }
    if let pid = obj["pid"] as? Int, kill(pid_t(pid), 0) != 0, errno == ESRCH { return nil }
    guard let kept = obj["kept"] as? Bool, let written = obj["written_at"] as? String,
          let at = parseUTC(written), abs(now.timeIntervalSince(at)) <= INDICATOR_STALE_S
    else { return "mic unknown" }
    return kept ? "mic kept" : "mic not kept"
}

// ---- notifications (STORY-003) -------------------------------------------------------------
//
// Python queues each notification as one JSON file in <data dir>/notifications/outbox/
// (meetingmind/notify.py); the audit trail already has its notification.sent line. Every
// OUTBOX_POLL_S the app shows each file and deletes it, and logs "notification shown". A file
// older than NOTE_MAX_AGE_S (queued while the app was not running) is logged as expired and
// deleted unshown; an unreadable one is moved to notifications/bad/ so it cannot loop.
//
// The private alert (SCENARIOS rule 2, decision D1) is a small banner at the top right of the
// user's screen with a short sound. It never takes focus, hides after PRIVATE_ALERT_S or on a
// click, and is marked sharingType = .none so it is left out of screen shares.
//
// The "system" channel (after the call: transcript ready, gap reminder) is a macOS notification.
// macOS asks the user once, the first time one is needed. If notifications are off, refused,
// fail, or get no answer within SYSTEM_NOTE_TIMEOUT_S, the private alert shows it instead, so
// the user always gets it. The file id is the notification id: a repeat replaces, never adds.
// The first time, macOS has not asked yet: the app asks without waiting and shows that one via
// the private alert. MM_NO_ALERTS: logged, not drawn. MM_TEST_NOTIFY=deny|fail|notasked
// simulates notifications turned off, a failure, or permission not asked yet.

let OUTBOX_POLL_S = 1.0
let NOTE_MAX_AGE_S = 600.0
let PRIVATE_ALERT_S: Double = {
    if let v = ProcessInfo.processInfo.environment["MM_ALERT_SHOW_S"], let d = Double(v) { return d }
    return 8
}()
let outboxDir = dataDir + "/notifications/outbox"
let badNotesDir = dataDir + "/notifications/bad"
let SYSTEM_NOTE_TIMEOUT_S = 5.0
let TEST_NOTIFY = ProcessInfo.processInfo.environment["MM_TEST_NOTIFY"]
let NOTE_TITLES = [
    "detected": "Meeting detected",
    "transcript_ready": "Transcript ready",
    "gap_reminder": "Parts of the call were not recorded",
    "late_joiner": "Someone joined after the consent notice",
    "recorded_elsewhere": "Recorded from a terminal",
    "pause_reminder": "Still paused",
    "mic_not_kept": "Your microphone is not recorded",
    "resume_failed": "Recording did not resume",
]

struct Note {
    let id: String
    let type: String
    let channel: String
    let message: String
    let createdAt: Date
}

enum NoteError: Error, CustomStringConvertible {
    case bad(String)
    var description: String { if case .bad(let why) = self { return why }; return "" }
}

func parseNote(_ data: Data, id: String) throws -> Note {
    guard let obj = try JSONSerialization.jsonObject(with: data) as? [String: Any] else {
        throw NoteError.bad("not a JSON object")
    }
    guard let type = obj["type"] as? String, let channel = obj["channel"] as? String,
          let message = obj["message"] as? String, let created = obj["created_at"] as? String
    else { throw NoteError.bad("type, channel, message or created_at missing") }
    let f = ISO8601DateFormatter()
    f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    guard let when = f.date(from: created) else { throw NoteError.bad("bad created_at \(created)") }
    return Note(id: id, type: type, channel: channel, message: message, createdAt: when)
}

/// The banner. Alerts that arrive together are shown one after another, never dropped.
final class PrivateAlert: NSObject {
    var panel: NSPanel?
    var queue: [Note] = []
    var hideWork: DispatchWorkItem?

    func show(_ note: Note) {
        queue.append(note)
        if panel?.isVisible != true { showNext() }
    }

    func showNext() {
        guard !queue.isEmpty else { return }
        let note = queue.removeFirst()
        let width: CGFloat = 360
        let title = NSTextField(labelWithString: NOTE_TITLES[note.type] ?? "MeetingMind")
        title.font = NSFont.boldSystemFont(ofSize: 13)
        let body = NSTextField(wrappingLabelWithString: note.message)
        body.font = NSFont.systemFont(ofSize: 12)
        body.maximumNumberOfLines = 4
        body.preferredMaxLayoutWidth = width - 28
        let bodyHeight = min(body.fittingSize.height, 70)
        let height = 14 + 18 + 4 + bodyHeight + 14

        let p = NSPanel(contentRect: NSRect(x: 0, y: 0, width: width, height: height),
                        styleMask: [.borderless, .nonactivatingPanel], backing: .buffered,
                        defer: false)
        p.level = .statusBar
        p.sharingType = .none                           // left out of screen shares
        p.isFloatingPanel = true
        p.hidesOnDeactivate = false
        p.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary]
        p.backgroundColor = .clear
        p.isOpaque = false
        p.hasShadow = true
        let bg = NSVisualEffectView(frame: NSRect(x: 0, y: 0, width: width, height: height))
        bg.material = .hudWindow
        bg.state = .active
        bg.wantsLayer = true
        bg.layer?.cornerRadius = 12
        bg.layer?.masksToBounds = true
        title.frame = NSRect(x: 14, y: height - 14 - 18, width: width - 28, height: 18)
        body.frame = NSRect(x: 14, y: 14, width: width - 28, height: bodyHeight)
        bg.addSubview(title)
        bg.addSubview(body)
        bg.addGestureRecognizer(NSClickGestureRecognizer(target: self, action: #selector(hide)))
        p.contentView = bg
        if let screen = NSScreen.main {
            let v = screen.visibleFrame
            p.setFrameOrigin(NSPoint(x: v.maxX - width - 12, y: v.maxY - height - 8))
        }
        panel = p
        p.orderFrontRegardless()
        if let sound = NSSound(named: "Glass") { sound.play() } else { NSSound.beep() }
        let work = DispatchWorkItem { [weak self] in self?.hide() }
        hideWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + PRIVATE_ALERT_S, execute: work)
    }

    @objc func hide() {
        hideWork?.cancel()
        panel?.orderOut(nil)
        panel = nil
        showNext()
    }
}

// ---- the state badge (STORY-004, decision D3) ----------------------------------------------
//
// When the menu-bar icon is hidden (notch, full menu bar) the user cannot see the indicator,
// so a small badge at the bottom right of the screen repeats it while the state is not "off".
// Like the private alert it is left out of screen shares (sharingType = .none). It cannot be
// clicked away and lets clicks through: it goes when the state is "off" or the icon is back.
// MM_NO_ALERTS: logged, not drawn.

final class StateBadge {
    var panel: NSPanel?
    var label: NSTextField?
    var shown: String?                                  // the state on the badge, nil: none

    func show(_ state: String, _ look: Look) {
        if shown == state { return }
        shown = state
        if NO_ALERTS {
            log("badge shown: \(state) (not drawn: MM_NO_ALERTS)")
            return
        }
        let text = (look.red ? "● " : "") + "MeetingMind: " + look.text
            .replacingOccurrences(of: "● ", with: "")
        if let label = label, panel != nil {
            label.stringValue = text
            label.textColor = look.red ? .systemRed : .labelColor
            log("badge shown: \(state)")
            return
        }
        let field = NSTextField(labelWithString: text)
        field.font = NSFont.boldSystemFont(ofSize: 12)
        field.textColor = look.red ? .systemRed : .labelColor
        let width = min(field.fittingSize.width, 420) + 24
        let height: CGFloat = 28
        let p = NSPanel(contentRect: NSRect(x: 0, y: 0, width: width, height: height),
                        styleMask: [.borderless, .nonactivatingPanel], backing: .buffered,
                        defer: false)
        p.level = .statusBar
        p.sharingType = .none                           // left out of screen shares
        p.ignoresMouseEvents = true
        p.hidesOnDeactivate = false
        p.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary]
        p.backgroundColor = .clear
        p.isOpaque = false
        p.hasShadow = true
        let bg = NSVisualEffectView(frame: NSRect(x: 0, y: 0, width: width, height: height))
        bg.material = .hudWindow
        bg.state = .active
        bg.wantsLayer = true
        bg.layer?.cornerRadius = 8
        bg.layer?.masksToBounds = true
        field.frame = NSRect(x: 12, y: (height - 16) / 2, width: width - 24, height: 16)
        bg.addSubview(field)
        p.contentView = bg
        if let screen = NSScreen.main {
            let v = screen.visibleFrame
            p.setFrameOrigin(NSPoint(x: v.maxX - width - 12, y: v.minY + 12))
        }
        panel = p
        label = field
        p.orderFrontRegardless()
        log("badge shown: \(state)")
    }

    func hide(_ why: String) {
        guard shown != nil else { return }
        shown = nil
        panel?.orderOut(nil)
        panel = nil
        label = nil
        log("badge removed (\(why))")
    }
}

// ---- the app -------------------------------------------------------------------------------

final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate,
                         NSMenuItemValidation,
                         UNUserNotificationCenterDelegate {
    let mode: String
    var statusItem: NSStatusItem!
    var statusLine: NSMenuItem!
    var restartItem: NSMenuItem!
    var grantItem: NSMenuItem!
    var startRecItem: NSMenuItem!
    var stopRecItem: NSMenuItem!
    var pauseRecItem: NSMenuItem!
    var resumeRecItem: NSMenuItem!
    var recorderPaused = false                          // the menu's own recording, paused (Q7)
    var recorder: Process?                              // a recording started from the menu
    var stoppingRecorder = false
    var callsOnMic: [String]? = nil                     // nil: unknown (see parseIndicator)
    var loginItem: NSMenuItem!
    var missingPerms: [String]? = nil                   // nil: not checked yet, or unknown
    var checkingPerms = false
    var granting = false
    var recheckTimer: Timer?
    var watcher: Process?
    var quitting = false
    var restarts: [Date] = []                           // automatic restarts, recent first-in
    var outboxTimer: Timer?
    var lastOutboxError: String?
    var handledNotes: Set<String> = []                  // shown or set aside, but not deletable
    let privateAlert = PrivateAlert()
    var askingPermission = false
    var indicatorState: String? = nil                   // nil: this watcher has not reported yet
    var micShown: String? = nil                         // STORY-L08, only while recording
    var watcherStartedAt: Date?
    var shownSymbol: String?
    let badge = StateBadge()
    var iconHidden: Bool?                               // last answer of iconIsHidden()

    init(mode: String) { self.mode = mode }

    func applicationDidFinishLaunching(_ note: Notification) {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        setIcon(warning: false)
        let menu = NSMenu()
        statusLine = NSMenuItem(title: "Starting…", action: nil, keyEquivalent: "")
        statusLine.isEnabled = false
        menu.addItem(statusLine)
        restartItem = NSMenuItem(title: "Restart watcher", action: #selector(restartByHand),
                                 keyEquivalent: "")
        restartItem.isHidden = true
        menu.addItem(restartItem)
        grantItem = NSMenuItem(title: "Grant permissions…", action: #selector(grantPermissions),
                               keyEquivalent: "")
        grantItem.isHidden = true
        menu.addItem(grantItem)
        startRecItem = NSMenuItem(title: "Start recording…", action: #selector(startRecordingChosen),
                                  keyEquivalent: "")
        menu.addItem(startRecItem)
        stopRecItem = NSMenuItem(title: "Stop recording", action: #selector(stopRecordingChosen),
                                 keyEquivalent: "")
        stopRecItem.isHidden = true
        menu.addItem(stopRecItem)
        pauseRecItem = NSMenuItem(title: "Pause recording", action: #selector(pauseRecordingChosen),
                                  keyEquivalent: "")
        pauseRecItem.isHidden = true
        menu.addItem(pauseRecItem)
        resumeRecItem = NSMenuItem(title: "Resume recording",
                                   action: #selector(resumeRecordingChosen), keyEquivalent: "")
        resumeRecItem.isHidden = true
        menu.addItem(resumeRecItem)
        menu.addItem(NSMenuItem.separator())
        loginItem = NSMenuItem(title: "Start at login", action: #selector(toggleLogin),
                               keyEquivalent: "")
        menu.addItem(loginItem)
        menu.addItem(withTitle: "Open log", action: #selector(openLogFile), keyEquivalent: "")
        menu.addItem(withTitle: "Data processing…", action: #selector(showDataProcessing),
                     keyEquivalent: "")
        menu.addItem(withTitle: "Back up my key…", action: #selector(backUpKey),
                     keyEquivalent: "")
        menu.addItem(NSMenuItem.separator())
        menu.addItem(withTitle: "Quit MeetingMind", action: #selector(quit), keyEquivalent: "q")
        for item in menu.items { item.target = self }
        menu.delegate = self
        statusItem.menu = menu
        refreshLoginItem()
        log("menu bar icon shown (startup \(mode))")
        checkPermissions()                              // first, so the status says "checking"
        startWatcher()
        recheckTimer = Timer.scheduledTimer(withTimeInterval: PERMS_RECHECK_S, repeats: true) {
            [weak self] _ in self?.checkPermissions()
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + ICON_CHECK_AFTER_S) { [weak self] in
            self?.checkIconVisible()
        }
        checkOutbox()
        outboxTimer = Timer.scheduledTimer(withTimeInterval: OUTBOX_POLL_S, repeats: true) {
            [weak self] _ in
            self?.checkOutbox()
            self?.checkIndicator()
            self?.checkTestMenuAction()
        }
        // Also in the modal modes: a message window (runModal) must not freeze notifications or
        // the indicator. Found in the STORY-004 demo: with the hidden-icon window open, a
        // recording was never shown.
        if let t = outboxTimer { RunLoop.main.add(t, forMode: .common) }
    }

    // ---- notifications (STORY-003) ---------------------------------------------------------

    func checkOutbox() {
        let fm = FileManager.default
        var isDir: ObjCBool = false
        if !fm.fileExists(atPath: outboxDir, isDirectory: &isDir) { return }   // nothing queued yet
        let names: [String]
        do {
            names = try fm.contentsOfDirectory(atPath: outboxDir)
        } catch {
            let why = "cannot read the notification outbox: \(error)"
            if why != lastOutboxError { log(why); lastOutboxError = why }   // once, not every second
            return
        }
        lastOutboxError = nil
        for name in names.sorted() where name.hasSuffix(".json") && !name.hasPrefix(".") {
            let id = String(name.dropLast(5))
            let path = outboxDir + "/" + name
            if handledNotes.contains(id) {             // shown, but deleting it failed
                try? fm.removeItem(atPath: path)       // retried each poll; failure already logged
                continue
            }
            let note: Note
            do {
                note = try parseNote(try Data(contentsOf: URL(fileURLWithPath: path)), id: id)
            } catch {
                setAsideBadNote(name, path: path, why: "\(error)")
                continue
            }
            let age = Date().timeIntervalSince(note.createdAt)
            if age > NOTE_MAX_AGE_S {
                log("notification expired, not shown: \(note.type) (queued \(Int(age)) s ago)")
            } else {
                deliver(note)
            }
            do {
                try fm.removeItem(atPath: path)
            } catch {
                log("could not delete shown notification \(name): \(error); it will not be shown again")
                handledNotes.insert(id)
            }
        }
    }

    func deliver(_ note: Note) {
        if note.channel == "system" { deliverSystem(note) } else { showPrivate(note) }
    }

    func showPrivate(_ note: Note) {
        if NO_ALERTS {
            log("notification shown: \(note.type) via private alert (not drawn: MM_NO_ALERTS)")
            return
        }
        privateAlert.show(note)
        log("notification shown: \(note.type) via private alert")
    }

    func systemFailed(_ note: Note, why: String) {
        log("macOS notification failed (\(why)); shown via private alert: \(note.type)")
        showPrivate(note)
    }

    /// A macOS notification, or the private alert if that cannot be done (see the top).
    /// The current setting is read first (instant, no prompt). Only "allowed" sends a macOS
    /// notification; the SYSTEM_NOTE_TIMEOUT_S covers reading the setting and sending, never
    /// the time the user spends on the permission prompt.
    func deliverSystem(_ note: Note) {
        if let sim = TEST_NOTIFY {
            switch sim {
            case "deny": systemFailed(note, why: "notifications turned off for MeetingMind (test)")
            case "notasked": askedThisTime(note)
            default: systemFailed(note, why: "test failure")
            }
            return
        }
        if NO_ALERTS {
            log("notification shown: \(note.type) via macOS notification (not drawn: MM_NO_ALERTS)")
            return
        }
        let center = UNUserNotificationCenter.current()
        center.delegate = self                          // so it shows even if the app is active
        var finished = false                            // only read and written on main
        let timeout = DispatchWorkItem { [weak self] in
            if finished { return }
            finished = true
            self?.systemFailed(note, why: "no answer within \(Int(SYSTEM_NOTE_TIMEOUT_S)) s")
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + SYSTEM_NOTE_TIMEOUT_S, execute: timeout)
        let done: (String?) -> Void = { [weak self] error in
            DispatchQueue.main.async {
                if finished {
                    // The private alert already showed it: take the late one back, never two.
                    if error == nil {
                        center.removeDeliveredNotifications(withIdentifiers: [note.id])
                        log("late macOS notification removed (already shown via private alert): \(note.type)")
                    }
                    return
                }
                finished = true
                timeout.cancel()
                if let e = error {
                    self?.systemFailed(note, why: e)
                } else {
                    log("notification shown: \(note.type) via macOS notification")
                }
            }
        }
        center.getNotificationSettings { [weak self] settings in
            let status = settings.authorizationStatus
            DispatchQueue.main.async {
                guard let self = self, !finished else { return }
                switch status {
                case .notDetermined:
                    finished = true
                    timeout.cancel()
                    self.askPermission(center)
                    self.askedThisTime(note)
                case .denied:
                    done("notifications turned off for MeetingMind")
                default:                                // authorized, provisional, ephemeral
                    let content = UNMutableNotificationContent()
                    content.title = NOTE_TITLES[note.type] ?? "MeetingMind"
                    content.body = note.message
                    content.sound = .default
                    let request = UNNotificationRequest(identifier: note.id, content: content,
                                                        trigger: nil)
                    center.add(request) { error in done(error.map { $0.localizedDescription }) }
                }
            }
        }
    }

    /// First notification ever: macOS has not asked the user yet. Ask, without waiting for the
    /// answer, and show this one via the private alert so it is not held up by the prompt.
    func askedThisTime(_ note: Note) {
        log("asked macOS for notification permission; shown via private alert this time: \(note.type)")
        showPrivate(note)
    }

    func askPermission(_ center: UNUserNotificationCenter) {
        if askingPermission { return }                  // one prompt, however many notes arrive
        askingPermission = true
        center.requestAuthorization(options: [.alert, .sound]) { [weak self] granted, error in
            DispatchQueue.main.async {
                self?.askingPermission = false
                if let error = error {
                    log("notification permission request failed: \(error.localizedDescription)")
                } else {
                    log("notification permission: \(granted ? "allowed" : "not allowed") by the user")
                }
            }
        }
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter,
                                willPresent notification: UNNotification,
                                withCompletionHandler handler:
                                    @escaping (UNNotificationPresentationOptions) -> Void) {
        handler([.banner, .list, .sound])
    }

    func setAsideBadNote(_ name: String, path: String, why: String) {
        let fm = FileManager.default
        do {
            try fm.createDirectory(atPath: badNotesDir, withIntermediateDirectories: true,
                                   attributes: [.posixPermissions: 0o700])
            let target = badNotesDir + "/" + name
            if fm.fileExists(atPath: target) { try fm.removeItem(atPath: target) }
            try fm.moveItem(atPath: path, toPath: target)
            log("notification file unreadable (\(why)); moved to notifications/bad/\(name)")
        } catch {
            log("notification file unreadable (\(why)) and could not be moved: \(error); skipping it")
            handledNotes.insert(String(name.dropLast(5)))
        }
    }

    // ---- the one-time "running in the menu bar" message ------------------------------------

    /// Shown once, and only when the icon is really visible: otherwise the hidden-icon window
    /// says what is wrong, and this waits for a launch where the icon can be seen.
    func showIntroOnce() {
        if FileManager.default.fileExists(atPath: introMarker) { return }
        if !FileManager.default.createFile(atPath: introMarker, contents: Data(),
                                           attributes: [.posixPermissions: 0o600]) {
            log("cannot write \(introMarker) (errno \(errno)); the menu bar message may show again")
        }
        if NO_ALERTS {
            log("one-time menu bar message not shown (MM_NO_ALERTS)")
            return
        }
        log("showing the one-time menu bar message")
        let alert = NSAlert()
        alert.messageText = "MeetingMind is running in the menu bar"
        alert.informativeText = "Look for the waveform icon at the top right of your screen. "
            + "MeetingMind has no window and no Dock icon. Click the icon to see what it is "
            + "doing, to turn Start at login on or off, or to quit."
        alert.addButton(withTitle: "OK")
        present(alert)
    }

    // ---- is the icon really on screen? ------------------------------------------------------

    /// On a notched MacBook a full menu bar hides icons without any message. A MeetingMind
    /// nobody can see breaks REQ-026's point, so say so once: in the log and in a small window.
    func checkIconVisible() {
        let forced = ProcessInfo.processInfo.environment["MM_FORCE_ICON_HIDDEN"] != nil
        let (visible, detail) = iconPlacement()
        log("menu bar icon placement: \(detail)")
        iconHidden = !visible || forced
        updateBadge()
        if visible && !forced {
            log("menu bar icon is visible")
            showIntroOnce()
            return
        }
        log("WARNING: menu bar icon is hidden (menu bar full, or hidden by a menu-bar manager)")
        showHiddenIconWindow()
    }

    /// Where the icon really is. macOS reports a window behind the notch as "visible", so the
    /// frame is checked against the notch gap (between the two auxiliary top areas) and the
    /// screen as well.
    func iconPlacement() -> (Bool, String) {
        guard let button = statusItem.button, let window = button.window else {
            return (false, "no icon window")
        }
        let f = window.frame
        var parts = ["frame x=\(Int(f.minX)) y=\(Int(f.minY)) w=\(Int(f.width)) h=\(Int(f.height))",
                     "image \(button.image == nil ? "missing" : "loaded")",
                     "occlusion \(window.occlusionState.contains(.visible) ? "visible" : "hidden")"]
        var visible = window.occlusionState.contains(.visible) && f.width >= 1
        let screen = window.screen ?? NSScreen.screens.first(where: { $0.frame.intersects(f) })
        if let s = screen {
            parts.append("screen x=\(Int(s.frame.minX))..\(Int(s.frame.maxX))")
            if !s.frame.contains(NSPoint(x: f.midX, y: f.midY)) { visible = false }
            if let left = s.auxiliaryTopLeftArea, let right = s.auxiliaryTopRightArea {
                let notch = (left.maxX, right.minX)
                parts.append("notch x=\(Int(notch.0))..\(Int(notch.1))")
                if f.maxX > notch.0 && f.minX < notch.1 { visible = false }
            }
        } else {
            parts.append("on no screen")
            visible = false
        }
        return (visible, parts.joined(separator: ", "))
    }

    func showHiddenIconWindow() {
        if ProcessInfo.processInfo.environment["MM_NO_ALERTS"] != nil {
            log("hidden-icon window not shown (MM_NO_ALERTS)")
            return
        }
        let alert = NSAlert()
        alert.messageText = "MeetingMind is running, but its menu-bar icon is hidden"
        alert.informativeText = "The menu bar is too full to show it. Quit some menu-bar apps "
            + "to make room. Until then, the log shows what MeetingMind is doing:\n" + logPath
        alert.addButton(withTitle: "OK")
        alert.addButton(withTitle: "Open log")
        present(alert) { [weak self] r in
            if r == .alertSecondButtonReturn { self?.openLogFile() }
        }
    }

    // ---- Data processing (REQ-067) -----------------------------------------------------------

    /// "Data processing…": what is processed on this computer and what is sent out, from
    /// `python3 -m meetingmind data-processing` (the same list as docs/DATA_PROCESSING.md).
    /// If the list cannot be read, the window says so and offers the document instead; it never
    /// shows a blank or partial list.
    /// STORY-L05: "Back up my key…". Opens Terminal running `key-backup`, which keeps every
    /// guarantee of STORY-L03: it needs a person at a terminal, refuses if the key does not open
    /// the saved files, shows the phrase once and clears the screen, and audits only that it was
    /// shown. This app never sees the phrase and nothing here writes it anywhere.
    @objc func backUpKey() {
        log("Back up my key chosen by the user")
        func quoted(_ t: String) -> String { "'" + t.replacingOccurrences(of: "'", with: "'\\''") + "'" }
        let shell = "cd \(quoted(repoRoot)) && \(quoted(python)) -m meetingmind --data-dir "
            + "\(quoted(dataDir)) key-backup"
        let script = shell.replacingOccurrences(of: "\\", with: "\\\\")
            .replacingOccurrences(of: "\"", with: "\\\"")
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
        p.arguments = ["-e", "tell application \"Terminal\" to activate",
                       "-e", "tell application \"Terminal\" to do script \"\(script)\""]
        p.standardOutput = logHandle
        p.standardError = logHandle
        do {
            try p.run()
        } catch {
            log("could not open Terminal for the key backup: \(error)")
            tell("Key backup did not open", "Run this in Terminal instead:\npython3 -m meetingmind key-backup")
        }
    }

    @objc func showDataProcessing() {
        log("Data processing chosen by the user")
        runMeetingMind(["data-processing"], timeout: DATA_PROCESSING_TIMEOUT_S) {
            [weak self] out, why in
            guard let self = self else { return }
            let text = (out ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            if text.isEmpty {
                let reason = why.isEmpty ? "empty answer" : why
                log("data processing unavailable: \(reason)")
                self.showDataProcessingWindow(nil, reason: reason)
            } else {
                log("data processing shown: \(text.split(separator: "\n").first ?? "")")
                self.showDataProcessingWindow(text, reason: "")
            }
        }
    }

    func showDataProcessingWindow(_ text: String?, reason: String) {
        if NO_ALERTS {
            log("data processing window not drawn (MM_NO_ALERTS)")
            return
        }
        let alert = NSAlert()
        if let text = text {
            alert.messageText = "What MeetingMind does with your data"
            alert.informativeText = "Everything under \"Processed on this computer\" stays on "
                + "this Mac. Anything sent to an outside service is listed under \"Sent to "
                + "external services\"."
            let scroll = NSScrollView(frame: NSRect(x: 0, y: 0, width: 640, height: 380))
            scroll.hasVerticalScroller = true
            let view = NSTextView(frame: scroll.bounds)
            view.isEditable = false
            view.font = NSFont.monospacedSystemFont(ofSize: 11, weight: .regular)
            view.string = text
            view.autoresizingMask = [.width]
            scroll.documentView = view
            alert.accessoryView = scroll
        } else {
            alert.alertStyle = .warning
            alert.messageText = "Data processing information is unavailable"
            alert.informativeText = "MeetingMind could not read its data processing list ("
                + reason + "). The policy document has the same information, and the log "
                + "says what went wrong."
        }
        alert.addButton(withTitle: "OK")
        alert.addButton(withTitle: "Open policy document")
        present(alert) { [weak self] r in
            if r == .alertSecondButtonReturn { self?.openPolicyDocument() }
        }
    }

    func openPolicyDocument() {
        let doc = URL(fileURLWithPath: repoRoot).appendingPathComponent("docs/DATA_PROCESSING.md")
        if !NSWorkspace.shared.open(doc) { log("could not open \(doc.path)") }
    }

    // ---- Start at login ----------------------------------------------------------------------

    func menuWillOpen(_ menu: NSMenu) {
        refreshLoginItem()
        refreshRecordItems()
        checkPermissions()                              // the menu updates when it answers
    }

    /// The checkmark is whatever is on disk, so a change made with the command line shows too.
    func refreshLoginItem() {
        loginItem.state = FileManager.default.fileExists(atPath: AGENT_PLIST) ? .on : .off
    }

    /// Runs `python3 -m meetingmind autostart on|off --app <this app>`, which writes or deletes
    /// the LaunchAgent and the settings.changed audit line. One try, with a timeout: the user
    /// clicked it and sees the result.
    @objc func toggleLogin() {
        let action = loginItem.state == .on ? "off" : "on"
        loginItem.isEnabled = false
        let p = Process()
        p.executableURL = URL(fileURLWithPath: python)
        p.arguments = ["-m", "meetingmind", "--data-dir", dataDir, "autostart", action,
                       "--app", Bundle.main.bundlePath]
        p.currentDirectoryURL = URL(fileURLWithPath: repoRoot)
        p.standardOutput = logHandle
        p.standardError = logHandle
        let done = DispatchSemaphore(value: 0)
        p.terminationHandler = { _ in done.signal() }
        do {
            try p.run()
        } catch {
            log("could not run autostart \(action): \(error)")
            loginFinished(action, ok: false, why: "could not run")
            return
        }
        log("Start at login: turning \(action)")
        DispatchQueue.global().async {
            var why = ""
            if done.wait(timeout: .now() + AUTOSTART_TIMEOUT_S) == .timedOut {
                kill(p.processIdentifier, SIGKILL)
                _ = done.wait(timeout: .now() + 2)
                why = "timed out after \(Int(AUTOSTART_TIMEOUT_S)) s"
            } else if p.terminationStatus != 0 {
                why = "exit \(p.terminationStatus)"
            }
            DispatchQueue.main.async { self.loginFinished(action, ok: why.isEmpty, why: why) }
        }
    }

    func loginFinished(_ action: String, ok: Bool, why: String) {
        loginItem.isEnabled = true
        refreshLoginItem()
        let isOn = loginItem.state == .on
        if ok && isOn == (action == "on") {
            log("Start at login is now \(action)")
        } else {
            log("Start at login: turning \(action) failed (\(why)); it is \(isOn ? "on" : "off")")
            setStatus("Start at login could not be turned \(action) (see log)")
        }
    }

    // ---- permissions ---------------------------------------------------------------------

    /// Runs `python3 -m meetingmind <args>` with a timeout; stdout comes back, stderr goes to
    /// the log. `done` runs on the main queue with the output, or nil and why it failed.
    func runMeetingMind(_ args: [String], timeout: Double,
                        done: @escaping (String?, String) -> Void) {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: python)
        p.arguments = ["-m", "meetingmind", "--data-dir", dataDir] + args
        p.currentDirectoryURL = URL(fileURLWithPath: repoRoot)
        let out = Pipe()
        p.standardOutput = out
        p.standardError = logHandle
        let ended = DispatchSemaphore(value: 0)
        p.terminationHandler = { _ in ended.signal() }
        do {
            try p.run()
        } catch {
            done(nil, "could not run python: \(error)")
            return
        }
        DispatchQueue.global().async {
            // Wait first, read after: every answer is a few KB at most (data-processing is the
            // longest, ~4 KB), far below the pipe's 64 KB buffer, and a read before the wait
            // would block past the timeout on a hang.
            var why = ""
            var text: String? = nil
            if ended.wait(timeout: .now() + timeout) == .timedOut {
                kill(p.processIdentifier, SIGKILL)
                _ = ended.wait(timeout: .now() + 2)
                why = "timed out after \(Int(timeout)) s"
            } else {
                if p.terminationStatus != 0 { why = "exit \(p.terminationStatus)" }
                text = String(data: out.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8)
            }
            do { try out.fileHandleForReading.close() } catch {
                log("could not close the pipe from meetingmind \(args.first ?? ""): \(error)")
            }
            DispatchQueue.main.async { done(why.isEmpty ? text : nil, why) }
        }
    }

    /// Which permissions are missing, from `permissions --json`; nil if it cannot be read.
    func missingFrom(_ output: String?) -> [String]? {
        guard let line = output?.split(separator: "\n").last,
              let obj = try? JSONSerialization.jsonObject(with: Data(line.utf8)),
              let perms = obj as? [String: String] else { return nil }
        return PERM_ORDER.filter { perms[$0] == "denied" }
    }

    func checkPermissions() {
        if checkingPerms || granting || quitting { return }
        checkingPerms = true
        runMeetingMind(["permissions", "--json"], timeout: PERMS_CHECK_TIMEOUT_S) {
            [weak self] out, why in
            guard let self = self else { return }
            self.checkingPerms = false
            guard let missing = self.missingFrom(out) else {
                // Unknown is not "granted": keep what the menu says now, and say why here.
                log("could not check permissions (\(why.isEmpty ? "unreadable answer" : why)); "
                    + "the menu keeps its last known state")
                if self.watcher != nil && !self.quitting { self.showWatchingState() }
                return
            }
            self.applyPermissions(missing)
        }
    }

    func applyPermissions(_ missing: [String]) {
        if missing != missingPerms {
            log("permissions: " + (missing.isEmpty ? "all granted"
                                                   : "missing " + permNames(missing)))
        }
        missingPerms = missing
        grantItem.isHidden = missing.isEmpty
        if watcher != nil && !quitting { showWatchingState() }
    }

    func permNames(_ keys: [String]) -> String {
        keys.map { PERM_NAMES[$0] ?? $0 }.joined(separator: ", ")
    }

    // ---- activity indicator (STORY-004) -----------------------------------------------------

    /// Reads indicator.json and, when the state changed, shows and logs it.
    func checkIndicator(now: Date = Date()) {
        guard watcher != nil, !quitting, let started = watcherStartedAt else { return }
        let fm = FileManager.default
        var state: String? = nil
        var why = ""
        var fresh: [String]? = nil                      // only a fresh file says who uses the mic
        let grace = now.timeIntervalSince(started) <= INDICATOR_STALE_S
        if !fm.fileExists(atPath: indicatorPath) {
            if !grace { state = "unknown"; why = "no indicator.json since the watcher started" }
        } else if let data = fm.contents(atPath: indicatorPath), let r = parseIndicator(data) {
            let age = now.timeIntervalSince(r.writtenAt)
            if r.writtenAt < started && grace {
                state = nil                             // last run's file; this watcher is starting
            } else if abs(age) > INDICATOR_STALE_S {
                state = "unknown"
                why = "indicator.json last written \(Int(age)) s ago (says \(r.state))"
            } else {
                state = r.state
                fresh = r.callsOnMic
            }
        } else {
            state = "unknown"
            why = "indicator.json cannot be read"
        }
        if fresh != callsOnMic {
            callsOnMic = fresh
            log("call apps using the microphone: " + (fresh.map {
                $0.isEmpty ? "none" : $0.joined(separator: ", ") } ?? "unknown"))
            refreshRecordItems()
        }
        let mic = state == "recording" ? readMic(now: now) : nil
        if mic != micShown {
            micShown = mic
            log("microphone: \(mic ?? "nothing shown")")
            if state == indicatorState { showWatchingState() }
        }
        if state != indicatorState {
            indicatorState = state
            log("indicator shown: \(state ?? "none yet")" + (why.isEmpty ? "" : " (\(why))"))
            showWatchingState()
        }
        updateBadge()
    }

    /// Is the icon out of sight right now? Logged only when the answer changes.
    func iconIsHidden() -> Bool {
        let forced = ProcessInfo.processInfo.environment["MM_FORCE_ICON_HIDDEN"] != nil
        let (visible, detail) = iconPlacement()
        let hidden = !visible || forced
        if hidden != iconHidden {
            iconHidden = hidden
            log("menu bar icon is now \(hidden ? "hidden" : "visible") (\(detail))")
        }
        return hidden
    }

    /// D3: repeat the state on the badge while the icon is hidden and the state is not off.
    func updateBadge() {
        guard let s = indicatorState, s != "off", let look = INDICATOR_LOOK[s] else {
            badge.hide(indicatorState == "off" ? "state is off" : "no state to show")
            return
        }
        if iconIsHidden() {
            badge.show(s, look)
        } else {
            badge.hide("the menu bar icon is visible")
        }
    }

    /// The watcher is running: say whether it can record.
    func showWatchingState() {
        refreshRecordItems()
        if let s = indicatorState, s != "off", let look = INDICATOR_LOOK[s] {
            // Activity wins over the permissions line: a live recording is never hidden.
            setIcon(look)
            setStatus(look.text + (s == "recording" ? micShown.map { " · " + $0 } ?? "" : ""))
            return
        }
        if missingPerms == nil {
            // Not "Watching for calls" until the check answers: that would imply it can record.
            setIcon(warning: false)
            setStatus(checkingPerms ? "Watching for calls; checking permissions…"
                                    : "Watching for calls; permissions unknown (see log)")
        } else if let missing = missingPerms, !missing.isEmpty {
            setIcon(warning: true)
            setStatus("Not recording: permissions missing (\(permNames(missing)))")
        } else {
            setIcon(warning: false)
            setStatus("Watching for calls")
        }
    }

    /// Shows the macOS prompts (only for what was never asked); for anything still missing,
    /// opens System Settings at that permission, because macOS will not ask twice.
    @objc func grantPermissions() {
        if granting { return }
        granting = true
        grantItem.isEnabled = false
        grantItem.title = "Waiting for macOS…"
        log("Grant permissions chosen by the user")
        runMeetingMind(["permissions", "--request", "--json"], timeout: PERMS_REQUEST_TIMEOUT_S) {
            [weak self] out, why in
            guard let self = self else { return }
            self.granting = false
            self.grantItem.isEnabled = true
            self.grantItem.title = "Grant permissions…"
            guard let missing = self.missingFrom(out) else {
                log("Grant permissions: could not ask macOS (\(why.isEmpty ? "unreadable answer" : why))")
                self.tell("Could not ask macOS for permissions",
                          "Nothing was changed. The log says why:\n" + logPath)
                return
            }
            self.applyPermissions(missing)
            guard let first = missing.first, let url = PERM_SETTINGS[first] else {
                log("Grant permissions: all granted")
                return
            }
            let names = self.permNames(missing)
            log("Grant permissions: still missing \(names); opening System Settings at \(first)")
            if NO_ALERTS {
                log("System Settings not opened (MM_NO_ALERTS): \(url)")
                return
            }
            NSWorkspace.shared.open(URL(string: url)!)
            self.tell("Allow MeetingMind in System Settings",
                      "Still missing: \(names). In Privacy & Security, turn MeetingMind on under "
                      + "Microphone, and under Screen & System Audio Recording in the \"System Audio "
                      + "Recording Only\" list. If macOS offers "
                      + "\"Quit & Reopen\", choose it. The menu updates within a minute.")
        }
    }

    /// Shows a window without holding up the app. runModal inside a main-queue block (a timer,
    /// a process callback) stops every other main-queue block until the user clicks: status
    /// updates, restarts and even Quit waited. A run-loop callback does not hold the queue.
    func present(_ alert: NSAlert, then: ((NSApplication.ModalResponse) -> Void)? = nil) {
        RunLoop.main.perform(inModes: [.default]) {
            NSApp.activate(ignoringOtherApps: true)
            let response = alert.runModal()
            then?(response)
        }
    }

    func tell(_ title: String, _ text: String) {
        if NO_ALERTS { return }
        let alert = NSAlert()
        alert.messageText = title
        alert.informativeText = text
        alert.addButton(withTitle: "OK")
        present(alert)
    }

    /// waveform while watching; a warning triangle when the watcher is not running.
    func setIcon(warning: Bool) {
        setIcon(Look(symbol: warning ? "exclamationmark.triangle" : "waveform", red: false,
                     fallback: warning ? "MM!" : "MM",
                     text: warning ? "MeetingMind: not watching" : "MeetingMind"))
    }

    /// The symbol always follows light and dark menu bars (template); an activity state adds a
    /// small marker to its left, and only the recording dot is red.
    func setIcon(_ look: Look) {
        guard let button = statusItem.button else { return }
        let name = look.symbol
        let image = NSImage(systemSymbolName: name,
                            accessibilityDescription: "MeetingMind: " + look.text)
        image?.isTemplate = true
        button.image = image
        if image == nil {
            // Without an image the button would be zero-width, i.e. invisible: show text instead.
            button.imagePosition = .noImage
            button.title = look.fallback
            log("icon image \(name) not available; showing text")
        } else if let marker = look.marker {
            button.attributedTitle = markerTitle(marker)
            button.imagePosition = .imageRight          // the title (marker) sits left of it
        } else {
            button.title = ""
            button.imagePosition = .imageOnly
        }
        // VoiceOver reads the state, not the marker glyph ("black circle").
        button.setAccessibilityLabel("MeetingMind: " + look.text)
        let shown = image == nil ? "text \(look.fallback)"
            : look.marker.map { "\(name) with \($0.rawValue)" } ?? name
        if shown != shownSymbol {
            shownSymbol = shown
            log("icon: \(shown)")
        }
    }

    // ---- Start and Stop recording from the menu (STORY-046, decisions Q3 and Q4) --------------
    //
    // Start runs the manual recording (`meetingmind record`, the same as in a terminal) as a
    // child of this app, after the user says who agreed. Stop ends that child with SIGTERM (its
    // Ctrl+C), or, for a call the watcher detected, leaves a request file the watcher acts on at
    // its next tick (<data dir>/requests/, meetingmind/user_requests.py).

    /// Recording now, as far as the app knows: its own child, or the watcher says so.
    var recordingNow: Bool {
        recorder != nil || indicatorState == "recording" || indicatorState == "paused"
    }

    /// Q6: Start is offered only while a call app (Discord included) has the microphone
    /// running. Known to be none: greyed out, saying why. Unknown (the watcher is not reporting,
    /// or cannot see the microphone): offered, since nothing says there is no call.
    var noCallOnMic: Bool { callsOnMic?.isEmpty == true }

    /// Paused now: the menu's own recording was told to pause, or the watcher says so. Either
    /// one is enough, so a resume that failed (the watcher still says "paused") offers Resume
    /// again instead of Pause.
    var pausedNow: Bool { (recorder != nil && recorderPaused) || indicatorState == "paused" }

    func refreshRecordItems() {
        guard startRecItem != nil else { return }
        startRecItem.isHidden = recordingNow
        startRecItem.title = noCallOnMic
            ? "Start recording… (no call app is using the microphone)" : "Start recording…"
        stopRecItem.isHidden = !recordingNow
        stopRecItem.title = stoppingRecorder ? "Stopping…" : "Stop recording"
        pauseRecItem.isHidden = !recordingNow || pausedNow
        resumeRecItem.isHidden = !pausedNow
    }

    /// The menu enables items itself (autoenablesItems), which ignores isEnabled: say here which
    /// are greyed out.
    func validateMenuItem(_ item: NSMenuItem) -> Bool {
        if item === startRecItem { return !recordingNow && !noCallOnMic }
        if item === stopRecItem || item === pauseRecItem || item === resumeRecItem {
            return !stoppingRecorder
        }
        if item === grantItem { return !granting }
        return true
    }

    @objc func startRecordingChosen() {
        if recordingNow {
            log("Start recording chosen while already recording; nothing started")
            return
        }
        if noCallOnMic {
            // The item is greyed out then; this is for anything that calls it anyway.
            log("Start recording refused: no call app is using the microphone")
            return
        }
        log("Start recording chosen by the user")
        askWhoAgreed { [weak self] choice in
            guard let self = self else { return }
            switch choice {
            case "discord": self.startRecorder(micOnly: false, platform: "discord")
            case "both": self.startRecorder(micOnly: false, platform: "other")
            case "mine": self.startRecorder(micOnly: true, platform: "other")
            default: log("Start recording cancelled; nothing recorded")
            }
        }
    }

    /// "discord", "both" (another app), "mine" or "cancel". With MM_NO_ALERTS (tests) the answer comes from
    /// MM_TEST_RECORD_CHOICE, and is "cancel" without it: never record without an answer.
    func askWhoAgreed(_ then: @escaping (String) -> Void) {
        if NO_ALERTS {
            let choice = ProcessInfo.processInfo.environment["MM_TEST_RECORD_CHOICE"] ?? "cancel"
            log("who agreed: \(choice) (not asked: MM_NO_ALERTS)")
            then(choice)
            return
        }
        let alert = NSAlert()
        alert.messageText = "Start recording this call?"
        alert.informativeText = "A call is recorded only when everyone on it agreed. Tell them "
            + "it is being recorded.\n\n"
            + "Discord call records the call's sound, and your microphone only while you are "
            + "not muted in Discord.\n\n"
            + "Other app records the call's sound only: MeetingMind cannot read its mute button "
            + "yet, so your microphone is not kept.\n\n"
            + "Only my voice records your microphone alone. Use earphones so other people's "
            + "voices do not reach it."
        alert.addButton(withTitle: "Discord call: everyone agreed")
        alert.addButton(withTitle: "Other app: everyone agreed")
        alert.addButton(withTitle: "Only my voice")
        alert.addButton(withTitle: "Cancel")
        present(alert) { r in
            then(r == .alertFirstButtonReturn ? "discord"
                 : r == .alertSecondButtonReturn ? "both"
                 : r == .alertThirdButtonReturn ? "mine" : "cancel")
        }
    }

    func startRecorder(micOnly: Bool, platform: String) {
        guard recorder == nil else { return }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: python)
        // --parent-pid: if this app dies, the recording stops; it never goes on unseen.
        var args = ["-m", "meetingmind", "--data-dir", dataDir, "record", "--platform", platform,
                    "--label", "Started from the menu bar", "--parent-pid", String(getpid())]
        if micOnly { args.append("--mic-only") }
        p.arguments = args
        p.currentDirectoryURL = URL(fileURLWithPath: repoRoot)
        var env = ProcessInfo.processInfo.environment
        env["PYTHONUNBUFFERED"] = "1"
        p.environment = env
        p.standardOutput = logHandle
        p.standardError = logHandle
        p.terminationHandler = { [weak self] proc in
            DispatchQueue.main.async { self?.recorderEnded(proc) }
        }
        do {
            try p.run()
        } catch {
            log("could not start the recording (\(python) in \(repoRoot)): \(error)")
            tell("Recording did not start", "Nothing was recorded. The log says why:\n" + logPath)
            return
        }
        recorder = p
        stoppingRecorder = false
        recorderPaused = false
        log("recording started from the menu (\(micOnly ? "only my voice" : "both sides")), "
            + "pid \(p.processIdentifier)")
        refreshRecordItems()
    }

    func recorderEnded(_ p: Process) {
        let asked = stoppingRecorder
        recorder = nil
        stoppingRecorder = false
        recorderPaused = false
        let code = p.terminationStatus
        log("recording from the menu ended (exit \(code)\(asked ? ", stopped by the user" : ""))")
        refreshRecordItems()
        if quitting { return }
        if code != 0 {
            // e.g. a permission is missing: the record command ended the meeting and said why.
            tell("Recording did not start or stopped early",
                 "MeetingMind is not recording this call. The log says why:\n" + logPath)
        } else if !asked {
            tell("Recording stopped", "The recording started from the menu has stopped. "
                 + "The log says why:\n" + logPath)
        }
    }

    @objc func stopRecordingChosen() {
        log("Stop recording chosen by the user")
        if let r = recorder, r.isRunning {
            stoppingRecorder = true
            refreshRecordItems()
            r.terminate()                               // SIGTERM: stops capture and saves
            log("stopping the recording started from the menu (pid \(r.processIdentifier))")
            return
        }
        guard watcher != nil else {
            log("Stop recording: the watcher is not running, so it is not recording a call")
            tell("Nothing to stop", "MeetingMind is not watching, so it is not recording a call.")
            return
        }
        do {
            let id = try writeRequest("stop")
            log("Stop recording: asked the watcher to end the call (request \(id))")
        } catch {
            log("Stop recording: could not ask the watcher: \(error)")
            tell("Could not stop recording",
                 "Quit MeetingMind to stop it. The log says why:\n" + logPath)
        }
    }

    // ---- Pause and Resume recording (STORY-046, decision Q7) --------------------------------
    //
    // The menu's own recording gets SIGUSR1 (pause) or SIGUSR2 (resume): the record command
    // opens a "user" gap and keeps the meeting. A detected call gets a request file, like Stop.

    @objc func pauseRecordingChosen() { pauseOrResume("pause", SIGUSR1) }

    @objc func resumeRecordingChosen() { pauseOrResume("resume", SIGUSR2) }

    func pauseOrResume(_ action: String, _ sig: Int32) {
        log("\(action.capitalized) recording chosen by the user")
        if let r = recorder, r.isRunning {
            if kill(r.processIdentifier, sig) != 0 {
                let why = String(cString: strerror(errno))
                log("could not \(action) the recording started from the menu "
                    + "(pid \(r.processIdentifier)): \(why)")
                tell("Could not \(action) recording", "The log says why:\n" + logPath)
                return
            }
            recorderPaused = action == "pause"
            log("asked the recording started from the menu to \(action) "
                + "(pid \(r.processIdentifier))")
            refreshRecordItems()
            return
        }
        guard watcher != nil else {
            log("\(action.capitalized) recording: the watcher is not running, so it is not "
                + "recording a call")
            tell("Nothing to \(action)", "MeetingMind is not watching, so it is not recording a call.")
            return
        }
        do {
            let id = try writeRequest(action)
            log("\(action.capitalized) recording: asked the watcher (request \(id))")
        } catch {
            log("\(action.capitalized) recording: could not ask the watcher: \(error)")
            tell("Could not \(action) recording", "The log says why:\n" + logPath)
        }
    }

    /// One JSON file per request, written under a temp name and renamed, so the watcher never
    /// reads half a file. The format is meetingmind/user_requests.py's.
    func writeRequest(_ action: String) throws -> String {
        let fm = FileManager.default
        let dir = dataDir + "/requests"
        try fm.createDirectory(atPath: dir, withIntermediateDirectories: true,
                               attributes: [.posixPermissions: 0o700])
        let id = UUID().uuidString.lowercased()
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = TimeZone(identifier: "UTC")
        f.dateFormat = "yyyy-MM-dd'T'HH:mm:ss.SSS'Z'"
        let body: [String: String] = ["id": id, "action": action,
                                      "requested_at": f.string(from: Date())]
        let data = try JSONSerialization.data(withJSONObject: body)
        let tmp = dir + "/." + id + ".tmp"
        try data.write(to: URL(fileURLWithPath: tmp))
        try fm.moveItem(atPath: tmp, toPath: dir + "/" + id + ".json")
        return id
    }

    /// MM_TEST_HOOKS: <data dir>/test-menu-action holding "start" or "stop" stands in for
    /// choosing that menu item (the menu cannot be clicked from a test).
    func checkTestMenuAction() {
        guard TEST_HOOKS else { return }
        let path = dataDir + "/test-menu-action"
        guard let data = FileManager.default.contents(atPath: path),
              let action = String(data: data, encoding: .utf8)?
                .trimmingCharacters(in: .whitespacesAndNewlines) else { return }
        do {
            try FileManager.default.removeItem(atPath: path)
        } catch {
            log("test hook: could not remove \(path) (\(error)); not acting on it")
            return                                      // acting would repeat every second
        }
        log("test hook: \(action)")
        switch action {
        case "start": startRecordingChosen()
        case "stop": stopRecordingChosen()
        case "pause": pauseRecordingChosen()
        case "resume": resumeRecordingChosen()
        default: log("test hook: unknown action \(action)")
        }
    }

    // ---- a second launch ---------------------------------------------------------------------

    /// A second copy (a double-click while this one runs) cannot take the lock and exits; it
    /// sends this so the user sees something instead of nothing.
    @objc func anotherLaunch(_ note: Notification) {
        log("another launch was asked for; this copy is already running")
        if ProcessInfo.processInfo.environment["MM_NO_ALERTS"] != nil {
            log("already-running window not shown (MM_NO_ALERTS)")
            return
        }
        let alert = NSAlert()
        alert.messageText = "MeetingMind is already running"
        alert.informativeText = "Look for its icon in the menu bar. Now: " + statusLine.title
            + "\n\nIts log: " + logPath
        alert.addButton(withTitle: "OK")
        alert.addButton(withTitle: "Open log")
        present(alert) { [weak self] r in
            if r == .alertSecondButtonReturn { self?.openLogFile() }
        }
    }

    /// The watcher is not running and will not be retried automatically.
    func giveUp(_ text: String) {
        setIcon(warning: true)
        setStatus(text)
        restartItem.isHidden = false
        log("not watching: \(text); icon shows a warning, menu offers Restart watcher")
    }

    func setStatus(_ text: String) {
        if statusLine.title != text { log("status: \(text)") }
        statusLine.title = text
        statusItem.button?.toolTip = "MeetingMind: " + text
    }

    func startWatcher() {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: python)
        // --parent-pid: if this app dies (crash, force quit), the watcher stops on its own,
        // so it never detects or records without the icon in the menu bar.
        p.arguments = ["-m", "meetingmind", "--data-dir", dataDir, "run", "--startup", mode,
                       "--parent-pid", String(getpid())]
        p.currentDirectoryURL = URL(fileURLWithPath: repoRoot)
        var env = ProcessInfo.processInfo.environment
        env["PYTHONUNBUFFERED"] = "1"                   // log lines appear as they happen
        p.environment = env
        p.standardOutput = logHandle
        p.standardError = logHandle
        p.terminationHandler = { [weak self] proc in
            DispatchQueue.main.async { self?.watcherEnded(proc) }
        }
        do {
            try p.run()
        } catch {
            // Python missing or the repo moved: retrying will not help, so say so now.
            log("could not start the watcher (\(python) in \(repoRoot)): \(error)")
            giveUp("Not watching: could not start (see log)")
            return
        }
        watcher = p
        watcherStartedAt = Date()
        indicatorState = nil
        log("watcher started, pid \(p.processIdentifier)")
        restartItem.isHidden = true
        showWatchingState()
    }

    func watcherEnded(_ p: Process) {
        watcher = nil
        refreshRecordItems()
        if indicatorState != nil {
            // Nothing reports the state now; the warning icon below takes over.
            log("indicator shown: none (the watcher stopped; it said \(indicatorState!))")
            indicatorState = nil
        }
        if iconHidden == true, let look = INDICATOR_LOOK["unknown"] {
            badge.show("unknown", look)                 // the icon's warning cannot be seen
        } else {
            badge.hide("the watcher stopped")
        }
        if quitting { return }
        let now = Date()
        restarts = restarts.filter { now.timeIntervalSince($0) < RESTART_WINDOW_S }
        let tries = RESTART_DELAYS_S.count
        if restarts.count >= tries {
            log("watcher stopped unexpectedly (exit \(p.terminationStatus)); giving up after "
                + "\(tries) restarts in \(Int(RESTART_WINDOW_S / 60)) minutes")
            giveUp("Not watching: the watcher keeps stopping (see log)")
            return
        }
        let delay = RESTART_DELAYS_S[restarts.count]
        restarts.append(now)
        log("watcher stopped unexpectedly (exit \(p.terminationStatus)); restarting in "
            + "\(delay) s (try \(restarts.count) of \(tries))")
        setIcon(warning: true)
        setStatus("Not watching: restarting…")
        DispatchQueue.main.asyncAfter(deadline: .now() + delay) { [weak self] in
            guard let self = self, !self.quitting, self.watcher == nil else { return }
            self.startWatcher()
        }
    }

    @objc func restartByHand() {
        guard watcher == nil else { return }
        log("Restart watcher chosen by the user")
        restarts = []
        startWatcher()
    }

    @objc func openLogFile() {
        NSWorkspace.shared.open(URL(fileURLWithPath: logPath))
    }

    // A quit request from macOS (logout, restart, `quit app`): same path as the menu item.
    // quit() exits the process, so AppKit's own termination never runs.
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if !quitting { log("macOS asked MeetingMind to quit") }
        quit()
        return .terminateNow
    }

    @objc func quit() {
        if quitting { return }
        quitting = true
        if let r = recorder, r.isRunning {
            // SIGTERM is Ctrl+C for it: it stops capture and saves. Not killed if slow: it is
            // already stopping, and --parent-pid stops it anyway once this app is gone.
            log("quitting: stopping the recording started from the menu")
            r.terminate()
            let deadline = Date().addingTimeInterval(QUIT_WAIT_S)
            while r.isRunning && Date() < deadline { usleep(50_000) }
            if r.isRunning { log("the recording is still saving; it finishes on its own") }
        }
        if let p = watcher, p.isRunning {
            log("quitting: stopping the watcher")
            p.terminate()                               // SIGTERM: it records its quit gap
            let deadline = Date().addingTimeInterval(QUIT_WAIT_S)
            while p.isRunning && Date() < deadline { usleep(50_000) }
            if p.isRunning {
                log("watcher did not stop within \(Int(QUIT_WAIT_S)) s; killing it")
                kill(p.processIdentifier, SIGKILL)
            }
        }
        log("quit")
        exit(0)
    }
}

// ---- main ----------------------------------------------------------------------------------

// Sent by a second copy to the running one. The object is the data folder, so copies using
// another folder (tests) never reach the user's running app.
let ANOTHER_LAUNCH = Notification.Name("com.meetingmind.app.anotherLaunch")

let mode = startupMode()
if !takeSingleInstanceLock() {
    log("already running; this copy (startup \(mode)) exits")
    DistributedNotificationCenter.default().postNotificationName(
        ANOTHER_LAUNCH, object: dataDir, userInfo: nil, deliverImmediately: true)
    exit(0)
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)                     // no Dock icon, even without the bundle
let delegate = AppDelegate(mode: mode)
app.delegate = delegate
DistributedNotificationCenter.default().addObserver(
    delegate, selector: #selector(AppDelegate.anotherLaunch(_:)), name: ANOTHER_LAUNCH,
    object: dataDir)

// SIGTERM (launchctl, kill, tests): quit the same way as the menu item.
signal(SIGTERM, SIG_IGN)
let termSource = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
termSource.setEventHandler { delegate.quit() }
termSource.resume()

// Tests only: SIGUSR1 stands in for choosing "Grant permissions…", SIGUSR2 for "Data
// processing…" (menus cannot be clicked without Accessibility access).
var usr1Source: DispatchSourceSignal?
var usr2Source: DispatchSourceSignal?
if ProcessInfo.processInfo.environment["MM_TEST_HOOKS"] != nil {
    signal(SIGUSR1, SIG_IGN)
    usr1Source = DispatchSource.makeSignalSource(signal: SIGUSR1, queue: .main)
    usr1Source?.setEventHandler { delegate.grantPermissions() }
    usr1Source?.resume()
    signal(SIGUSR2, SIG_IGN)
    usr2Source = DispatchSource.makeSignalSource(signal: SIGUSR2, queue: .main)
    usr2Source?.setEventHandler { delegate.showDataProcessing() }
    usr2Source?.resume()
}

app.run()
