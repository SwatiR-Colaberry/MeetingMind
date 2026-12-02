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
// every PERMS_RECHECK_S. If the microphone or system audio (Screen & System Audio Recording) is
// not allowed, the icon shows a warning, the menu says "Not recording: permissions missing" and
// offers "Grant permissions…": that shows the macOS prompts, then opens System Settings at the
// first permission still missing. The watcher keeps running either way; it already refuses to
// record without permission (engine.py), so the menu only has to say so honestly.
//
// The first time the icon is confirmed visible, one small window says MeetingMind runs in the
// menu bar; <data dir>/menubar-intro-shown records that it was shown.
//
// Test switches: MM_NO_ALERTS (no windows, no System Settings), MM_PERMS_RECHECK_S, and
// MM_TEST_HOOKS, with which SIGUSR1 stands in for choosing "Grant permissions…".
//
// Where things are: Info.plist keys MMRepoRoot and MMPython (set by scripts/build_menubar.sh),
// overridable with the environment variables MM_REPO, MM_PYTHON and MM_DATA_DIR (used by
// tests/test_menubar.py).
//
// Exit codes: 0 quit or already running, 2 bad usage, 3 cannot open the data folder or log.

import AppKit
import Foundation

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
    "system_audio": "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
]
let NO_ALERTS = ProcessInfo.processInfo.environment["MM_NO_ALERTS"] != nil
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

// ---- the app -------------------------------------------------------------------------------

final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate {
    let mode: String
    var statusItem: NSStatusItem!
    var statusLine: NSMenuItem!
    var restartItem: NSMenuItem!
    var grantItem: NSMenuItem!
    var loginItem: NSMenuItem!
    var missingPerms: [String]? = nil                   // nil: not checked yet, or unknown
    var checkingPerms = false
    var granting = false
    var recheckTimer: Timer?
    var watcher: Process?
    var quitting = false
    var restarts: [Date] = []                           // automatic restarts, recent first-in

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
        menu.addItem(NSMenuItem.separator())
        loginItem = NSMenuItem(title: "Start at login", action: #selector(toggleLogin),
                               keyEquivalent: "")
        menu.addItem(loginItem)
        menu.addItem(withTitle: "Open log", action: #selector(openLogFile), keyEquivalent: "")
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

    // ---- Start at login ----------------------------------------------------------------------

    func menuWillOpen(_ menu: NSMenu) {
        refreshLoginItem()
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
            // Wait first, read after: the answer is one short line, far below the pipe's
            // buffer, and a read before the wait would block past the timeout on a hang.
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

    /// The watcher is running: say whether it can record.
    func showWatchingState() {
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
                      + "Microphone and under Screen & System Audio Recording. If macOS offers "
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
        guard let button = statusItem.button else { return }
        let name = warning ? "exclamationmark.triangle" : "waveform"
        let image = NSImage(systemSymbolName: name,
                            accessibilityDescription: warning ? "MeetingMind: not watching"
                                                              : "MeetingMind")
        image?.isTemplate = true                        // follows light and dark menu bars
        button.image = image
        // Without an image the button would be zero-width, i.e. invisible: show text instead.
        button.title = image == nil ? (warning ? "MM!" : "MM") : ""
        if image == nil { log("icon image \(name) not available; showing text") }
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
        log("watcher started, pid \(p.processIdentifier)")
        restartItem.isHidden = true
        showWatchingState()
    }

    func watcherEnded(_ p: Process) {
        watcher = nil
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

// Tests only: SIGUSR1 stands in for choosing "Grant permissions…" (menus cannot be clicked
// without Accessibility access).
var usr1Source: DispatchSourceSignal?
if ProcessInfo.processInfo.environment["MM_TEST_HOOKS"] != nil {
    signal(SIGUSR1, SIG_IGN)
    usr1Source = DispatchSource.makeSignalSource(signal: SIGUSR1, queue: .main)
    usr1Source?.setEventHandler { delegate.grantPermissions() }
    usr1Source?.resume()
}

app.run()
