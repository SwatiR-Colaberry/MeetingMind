// mmcapture: MeetingMind's macOS audio capture helper (STORY-001).
//
// It only captures and streams. It never writes audio to disk: the shared Python layer
// encrypts and stores it (docs/decisions/STORY-001-mac-capture.md, Q4).
//
//   mmcapture permissions            one JSON line: {"microphone": ..., "system_audio": ...}
//   mmcapture request-permissions    asks macOS for both, then prints the same JSON line
//   mmcapture record --sources microphone,system_audio
//   mmcapture audio-activity         one JSON line: every process doing audio I/O now,
//                                    [{"pid", "bundle", "input", "output"}] (macOS 14+)
//
// record writes frames to stdout: 1 type byte, a 4-byte big-endian length, the payload.
//   'E' a JSON event: recording | paused | resumed | stopped | error
//   'M' microphone audio, 'S' system audio: 16 kHz mono signed 16-bit little-endian PCM
// It reads one command per line on stdin: pause | resume | stop. End of stdin means the
// parent is gone, so it stops: a helper never records on its own.
//
// Exit codes: 0 stopped, 2 bad usage or permission missing, 3 capture failed, 4 parent gone,
// 5 audio-activity unsupported (macOS before 14), 6 audio-activity could not be read.
// Built for macOS 13+ (ScreenCaptureKit captures audio from 13). See scripts/build_mmcapture.sh.

import AVFoundation
import CoreAudio
import CoreGraphics
import CoreMedia
import Foundation
import ScreenCaptureKit

let FRAME_EVENT: UInt8 = 0x45   // 'E'
let FRAME_MIC: UInt8 = 0x4D     // 'M'
let FRAME_SYSTEM: UInt8 = 0x53  // 'S'
let MIC_SILENCE_LIMIT_S = 5.0   // the microphone always delivers buffers, even in silence
let START_LIMIT_S = 8.0

let outLock = NSLock()
let DEBUG = ProcessInfo.processInfo.environment["MMCAPTURE_DEBUG"] != nil

func debugLog(_ message: String) {
    if DEBUG { FileHandle.standardError.write("mmcapture debug: \(message)\n".data(using: .utf8)!) }
}

func rawPeak(_ buffer: AVAudioPCMBuffer) -> Float {
    var peak: Float = 0
    let n = Int(buffer.frameLength)
    if let ch = buffer.floatChannelData {
        for c in 0..<Int(buffer.format.channelCount) { for i in 0..<n { peak = max(peak, abs(ch[c][i])) } }
    } else if let ch = buffer.int16ChannelData {
        for c in 0..<Int(buffer.format.channelCount) { for i in 0..<n { peak = max(peak, Float(abs(Int(ch[c][i]))) / 32768) } }
    }
    return peak
}

func writeFrame(_ type: UInt8, _ payload: Data) {
    outLock.lock()
    defer { outLock.unlock() }
    var frame = Data([type])
    var length = UInt32(payload.count).bigEndian
    frame.append(Data(bytes: &length, count: 4))
    frame.append(payload)
    do {
        try FileHandle.standardOutput.write(contentsOf: frame)
    } catch {
        FileHandle.standardError.write("mmcapture: parent gone (\(error)), stopping\n".data(using: .utf8)!)
        exit(4)
    }
}

func event(_ name: String, _ extra: [String: Any] = [:]) {
    var body = extra
    body["event"] = name
    let data = (try? JSONSerialization.data(withJSONObject: body, options: [.sortedKeys])) ?? Data()
    writeFrame(FRAME_EVENT, data)
}

func fail(_ message: String, code: Int32) -> Never {
    event("error", ["message": message])
    FileHandle.standardError.write("mmcapture: \(message)\n".data(using: .utf8)!)
    exit(code)
}

// ---- permissions ------------------------------------------------------------------------

func microphoneStatus() -> String {
    switch AVCaptureDevice.authorizationStatus(for: .audio) {
    case .authorized: return "granted"
    case .notDetermined: return "not_determined"
    default: return "denied"
    }
}

func systemAudioStatus() -> String {
    return CGPreflightScreenCaptureAccess() ? "granted" : "denied"
}

func printPermissions() {
    let body = ["microphone": microphoneStatus(), "system_audio": systemAudioStatus()]
    let data = try! JSONSerialization.data(withJSONObject: body, options: [.sortedKeys])
    print(String(data: data, encoding: .utf8)!)
}

func requestPermissions() {
    if AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined {
        let done = DispatchSemaphore(value: 0)
        AVCaptureDevice.requestAccess(for: .audio) { _ in done.signal() }
        _ = done.wait(timeout: .now() + 120)   // the user is answering a system prompt
    }
    if !CGPreflightScreenCaptureAccess() {
        _ = CGRequestScreenCaptureAccess()      // opens the prompt; takes effect after relaunch
    }
    printPermissions()
}

// ---- conversion to 16 kHz mono s16le ----------------------------------------------------

let targetFormat = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16000,
                                 channels: 1, interleaved: true)!

final class Converter {
    private var converter: AVAudioConverter?

    func convert(_ buffer: AVAudioPCMBuffer) -> Data? {
        if converter == nil || converter!.inputFormat != buffer.format {
            converter = AVAudioConverter(from: buffer.format, to: targetFormat)
            converter?.downmix = true
        }
        guard let conv = converter else { return nil }
        let ratio = targetFormat.sampleRate / buffer.format.sampleRate
        let capacity = AVAudioFrameCount(Double(buffer.frameLength) * ratio) + 64
        guard let out = AVAudioPCMBuffer(pcmFormat: targetFormat, frameCapacity: capacity) else {
            return nil
        }
        var fed = false
        var error: NSError?
        let status = conv.convert(to: out, error: &error) { _, inputStatus in
            if fed {
                inputStatus.pointee = .noDataNow
                return nil
            }
            fed = true
            inputStatus.pointee = .haveData
            return buffer
        }
        if status == .error { return nil }
        guard out.frameLength > 0, let samples = out.int16ChannelData else { return Data() }
        return Data(bytes: samples[0], count: Int(out.frameLength) * 2)
    }
}

func pcmBuffer(from sample: CMSampleBuffer) -> AVAudioPCMBuffer? {
    guard let description = CMSampleBufferGetFormatDescription(sample),
          let asbd = CMAudioFormatDescriptionGetStreamBasicDescription(description) else {
        return nil
    }
    var streamDescription = asbd.pointee
    guard let format = AVAudioFormat(streamDescription: &streamDescription) else { return nil }
    let frames = AVAudioFrameCount(CMSampleBufferGetNumSamples(sample))
    guard frames > 0, let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: frames) else {
        return nil
    }
    buffer.frameLength = frames
    let status = CMSampleBufferCopyPCMDataIntoAudioBufferList(
        sample, at: 0, frameCount: Int32(frames), into: buffer.mutableAudioBufferList)
    return status == noErr ? buffer : nil
}

// ---- the recorder -----------------------------------------------------------------------

final class Recorder: NSObject, SCStreamOutput, SCStreamDelegate {
    let wantMic: Bool
    let wantSystem: Bool
    private let lock = NSLock()
    private var paused = false
    private var stopping = false
    private var pendingAnnounce: String? = "recording"   // sent once audio really flows
    private var micSeen = false
    private var systemStarted = false
    private var lastMic = Date()
    private var phaseStarted = Date()
    private var engine: AVAudioEngine?
    private var stream: SCStream?
    private let micConverter = Converter()
    private let systemConverter = Converter()
    private let audioQueue = DispatchQueue(label: "mmcapture.system-audio")
    private let control = DispatchQueue(label: "mmcapture.control")
    private var watchdog: DispatchSourceTimer?
    private var debugCounts: [String: Int] = [:]

    private func debugBuffer(_ source: String, _ buffer: AVAudioPCMBuffer, _ out: Int) {
        if !DEBUG { return }
        let n = locked { () -> Int in
            debugCounts[source, default: 0] += 1
            return debugCounts[source]!
        }
        if n == 1 || n % 50 == 0 {
            debugLog("\(source) #\(n) format=\(buffer.format) frames=\(buffer.frameLength) rawPeak=\(rawPeak(buffer)) outBytes=\(out)")
        }
    }

    init(wantMic: Bool, wantSystem: Bool) {
        self.wantMic = wantMic
        self.wantSystem = wantSystem
    }

    private func locked<T>(_ body: () -> T) -> T {
        lock.lock()
        defer { lock.unlock() }
        return body()
    }

    func begin() {
        Task {
            do {
                try await self.startSources()
            } catch {
                fail("could not start capture: \(error.localizedDescription)", code: 3)
            }
            self.startWatchdog()
        }
    }

    private func startSources() async throws {
        locked {
            micSeen = !wantMic
            systemStarted = !wantSystem
            lastMic = Date()
            phaseStarted = Date()
        }
        if wantSystem { try await startSystemAudio() }
        if wantMic { try startMicrophone() }
        announceIfReady()
    }

    private func stopSources() async {
        if let engine = engine {
            engine.inputNode.removeTap(onBus: 0)
            engine.stop()
            self.engine = nil
        }
        if let stream = stream {
            do {
                try await stream.stopCapture()
            } catch {
                FileHandle.standardError.write(
                    "mmcapture: stopCapture failed: \(error.localizedDescription)\n".data(using: .utf8)!)
            }
            self.stream = nil
        }
    }

    private var filterApps: [String] = []
    private var healthTicks = 0

    private func appFilter(_ content: SCShareableContent, _ display: SCDisplay)
        -> (SCContentFilter, [String]) {
        let me = ProcessInfo.processInfo.processIdentifier
        let apps = content.applications.filter { $0.processID != me }
        let names = apps.map { "\($0.bundleIdentifier):\($0.processID)" }.sorted()
        return (SCContentFilter(display: display, including: apps, exceptingWindows: []), names)
    }

    // Apps opened after capture started (a browser launched to join a call) are added to the
    // filter every 10 s. A failed refresh keeps the current filter and says so on stderr.
    private func refreshApps() {
        Task {
            guard let stream = self.stream else { return }
            do {
                let content = try await SCShareableContent.excludingDesktopWindows(
                    false, onScreenWindowsOnly: true)
                guard let display = content.displays.first else { return }
                let (filter, names) = self.appFilter(content, display)
                if names == self.locked({ self.filterApps }) { return }
                try await stream.updateContentFilter(filter)
                self.locked { self.filterApps = names }
                debugLog("system audio filter refreshed: \(names.count) apps")
            } catch {
                FileHandle.standardError.write(
                    "mmcapture: could not refresh the app list: \(error.localizedDescription)\n"
                        .data(using: .utf8)!)
            }
        }
    }

    // System audio: ScreenCaptureKit. It delivers buffers only while something plays, so
    // "started" means startCapture() returned, and a failure arrives via didStopWithError.
    private func startSystemAudio() async throws {
        if !CGPreflightScreenCaptureAccess() {
            fail("permission missing: system_audio", code: 2)
        }
        let content = try await SCShareableContent.excludingDesktopWindows(
            false, onScreenWindowsOnly: true)
        guard let display = content.displays.first else {
            fail("no display found for system audio capture", code: 3)
        }
        // Filter by application, not by display: a display filter misses audio that a
        // browser plays from a background helper process (Safari's com.apple.WebKit.GPU,
        // found 2026-12-01). The app list is refreshed while recording (refreshApps).
        let (filter, names) = appFilter(content, display)
        debugLog("system audio filter: \(names.count) apps: \(names.joined(separator: ", "))")
        locked { filterApps = names }
        let config = SCStreamConfiguration()
        config.capturesAudio = true
        config.excludesCurrentProcessAudio = true
        config.sampleRate = 16000
        config.channelCount = 1
        config.width = 2                    // video is required by the API; keep it tiny
        config.height = 2
        config.minimumFrameInterval = CMTime(value: 1, timescale: 1)
        let stream = SCStream(filter: filter, configuration: config, delegate: self)
        try stream.addStreamOutput(self, type: .audio, sampleHandlerQueue: audioQueue)
        try stream.addStreamOutput(self, type: .screen, sampleHandlerQueue: audioQueue)
        try await stream.startCapture()
        self.stream = stream
        locked { systemStarted = true }
    }

    private func startMicrophone() throws {
        if AVCaptureDevice.authorizationStatus(for: .audio) != .authorized {
            fail("permission missing: microphone", code: 2)
        }
        let engine = AVAudioEngine()
        let input = engine.inputNode
        let format = input.outputFormat(forBus: 0)
        if format.sampleRate <= 0 || format.channelCount == 0 {
            fail("no microphone available", code: 3)
        }
        input.installTap(onBus: 0, bufferSize: 4096, format: format) { [weak self] buffer, _ in
            self?.microphoneBuffer(buffer)
        }
        NotificationCenter.default.addObserver(
            self, selector: #selector(audioDeviceChanged),
            name: .AVAudioEngineConfigurationChange, object: engine)
        engine.prepare()
        try engine.start()
        self.engine = engine
    }

    // Headphones plugged in or out: the engine stops itself. Restart it on the new device;
    // if that fails the watchdog reports the lost microphone and the engine's lost-capture
    // rule (crash gap, restarts) takes over in Python.
    @objc private func audioDeviceChanged(_ note: Notification) {
        control.async {
            if self.locked({ self.paused || self.stopping }) { return }
            if let engine = self.engine {
                NotificationCenter.default.removeObserver(
                    self, name: .AVAudioEngineConfigurationChange, object: engine)
                engine.inputNode.removeTap(onBus: 0)
                engine.stop()
                self.engine = nil
            }
            do {
                try self.startMicrophone()
            } catch {
                fail("microphone lost after a device change: \(error.localizedDescription)", code: 3)
            }
        }
    }

    private func microphoneBuffer(_ buffer: AVAudioPCMBuffer) {
        let skip: Bool = locked {
            lastMic = Date()
            micSeen = true
            return paused || stopping
        }
        if skip { return }
        announceIfReady()
        if let data = micConverter.convert(buffer) {
            debugBuffer("mic", buffer, data.count)
            if !data.isEmpty { writeFrame(FRAME_MIC, data) }
        }
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer sample: CMSampleBuffer,
                of type: SCStreamOutputType) {
        guard type == .audio, sample.isValid else { return }
        if locked({ paused || stopping }) { return }
        guard let buffer = pcmBuffer(from: sample) else {
            debugLog("system audio buffer could not be read")
            return
        }
        guard let data = systemConverter.convert(buffer) else {
            debugLog("system audio conversion failed for \(buffer.format)")
            return
        }
        debugBuffer("system", buffer, data.count)
        if !data.isEmpty { writeFrame(FRAME_SYSTEM, data) }
    }

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        if locked({ stopping || paused }) { return }
        fail("system audio stopped: \(error.localizedDescription)", code: 3)
    }

    private func announceIfReady() {
        let name: String? = locked {
            guard let pending = pendingAnnounce, micSeen, systemStarted else { return nil }
            pendingAnnounce = nil
            return pending
        }
        if let name = name {
            var sources: [String] = []
            if wantMic { sources.append("microphone") }
            if wantSystem { sources.append("system_audio") }
            event(name, ["sources": sources])
        }
    }

    private func startWatchdog() {
        let timer = DispatchSource.makeTimerSource(queue: control)
        timer.schedule(deadline: .now() + 1, repeating: 1)
        timer.setEventHandler { [weak self] in self?.checkHealth() }
        timer.resume()
        watchdog = timer
    }

    private func checkHealth() {
        let problem: String? = locked {
            if paused || stopping { return nil }
            if pendingAnnounce != nil {
                // Starting or resuming: audio has not flowed yet.
                if Date().timeIntervalSince(phaseStarted) > START_LIMIT_S {
                    return "no microphone audio within \(Int(START_LIMIT_S)) s of starting"
                }
                return nil
            }
            if wantMic && Date().timeIntervalSince(lastMic) > MIC_SILENCE_LIMIT_S {
                return "no microphone audio for \(Int(MIC_SILENCE_LIMIT_S)) s"
            }
            return nil
        }
        if let problem = problem { fail(problem, code: 3) }
        healthTicks += 1
        if wantSystem && healthTicks % 10 == 0 && !locked({ paused || stopping }) {
            refreshApps()
        }
    }

    // ---- commands from the parent ----

    func handle(_ command: String) {
        switch command {
        case "pause": pause()
        case "resume": resume()
        case "stop": stop()
        default:
            FileHandle.standardError.write("mmcapture: unknown command '\(command)'\n".data(using: .utf8)!)
        }
    }

    // Pausing really stops both sources, so the microphone indicator goes off too.
    private func pause() {
        if locked({ paused || stopping }) {
            event("paused")
            return
        }
        locked { paused = true }
        Task {
            await self.stopSources()
            event("paused")
        }
    }

    private func resume() {
        if !locked({ paused }) {
            event("resumed")
            return
        }
        locked {
            paused = false
            pendingAnnounce = "resumed"
        }
        Task {
            do {
                try await self.startSources()
            } catch {
                fail("could not resume capture: \(error.localizedDescription)", code: 3)
            }
        }
    }

    func stop() {
        // Once only: a "stop" command is followed by stdin closing, which also calls stop().
        let already: Bool = locked {
            let was = stopping
            stopping = true
            return was
        }
        if already { return }
        watchdog?.cancel()
        Task {
            await self.stopSources()
            event("stopped")
            exit(0)
        }
    }
}

// ---- main -------------------------------------------------------------------------------

// ---- audio activity (call detection) -----------------------------------------------------
//
// Core Audio keeps one "process object" per process that uses audio. Whether its input is
// running says the process is using a microphone now: a call app doing that is in a call.
// Reading these needs no permission, and no audio is read.

func audioProperty<T>(_ object: AudioObjectID, _ selector: AudioObjectPropertySelector,
                      _ initial: T) -> T? {
    var address = AudioObjectPropertyAddress(mSelector: selector,
                                             mScope: kAudioObjectPropertyScopeGlobal,
                                             mElement: kAudioObjectPropertyElementMain)
    var value = initial
    var size = UInt32(MemoryLayout<T>.size)
    let status = withUnsafeMutablePointer(to: &value) {
        AudioObjectGetPropertyData(object, &address, 0, nil, &size, $0)
    }
    return status == noErr ? value : nil
}

@available(macOS 14.0, *)
func printAudioActivity() {
    let system = AudioObjectID(kAudioObjectSystemObject)
    var address = AudioObjectPropertyAddress(mSelector: kAudioHardwarePropertyProcessObjectList,
                                             mScope: kAudioObjectPropertyScopeGlobal,
                                             mElement: kAudioObjectPropertyElementMain)
    var size: UInt32 = 0
    var status = AudioObjectGetPropertyDataSize(system, &address, 0, nil, &size)
    guard status == noErr else {
        FileHandle.standardError.write("mmcapture: process list size: \(status)\n".data(using: .utf8)!)
        exit(6)
    }
    var ids = [AudioObjectID](repeating: 0, count: Int(size) / MemoryLayout<AudioObjectID>.size)
    status = AudioObjectGetPropertyData(system, &address, 0, nil, &size, &ids)
    guard status == noErr else {
        FileHandle.standardError.write("mmcapture: process list: \(status)\n".data(using: .utf8)!)
        exit(6)
    }
    var rows: [[String: Any]] = []
    for id in ids {
        // A process can go away between the list and these reads: skip it, it is not in a call.
        guard let pid = audioProperty(id, kAudioProcessPropertyPID, pid_t(0)),
              let input = audioProperty(id, kAudioProcessPropertyIsRunningInput, UInt32(0)),
              let output = audioProperty(id, kAudioProcessPropertyIsRunningOutput, UInt32(0))
        else { continue }
        var bundle = ""
        if let cf = audioProperty(id, kAudioProcessPropertyBundleID, Unmanaged<CFString>?.none),
           let ref = cf {
            bundle = ref.takeRetainedValue() as String
        }
        rows.append(["pid": Int(pid), "bundle": bundle, "input": input != 0, "output": output != 0])
    }
    let data = try! JSONSerialization.data(withJSONObject: rows, options: [.sortedKeys])
    print(String(data: data, encoding: .utf8)!)
}

signal(SIGPIPE, SIG_IGN)
let args = Array(CommandLine.arguments.dropFirst())

func usage() -> Never {
    FileHandle.standardError.write(
        "usage: mmcapture permissions | request-permissions | audio-activity | record --sources microphone,system_audio\n"
            .data(using: .utf8)!)
    exit(2)
}

switch args.first {
case "permissions":
    printPermissions()
    exit(0)
case "request-permissions":
    requestPermissions()
    exit(0)
case "audio-activity":
    if #available(macOS 14.0, *) {
        printAudioActivity()
        exit(0)
    }
    FileHandle.standardError.write("mmcapture: audio-activity needs macOS 14\n".data(using: .utf8)!)
    exit(5)
case "record":
    guard args.count == 3, args[1] == "--sources" else { usage() }
    let sources = Set(args[2].split(separator: ",").map(String.init))
    let known: Set<String> = ["microphone", "system_audio"]
    if sources.isEmpty || !sources.isSubset(of: known) { usage() }
    let recorder = Recorder(wantMic: sources.contains("microphone"),
                            wantSystem: sources.contains("system_audio"))
    Thread {
        while let line = readLine() {
            let command = line.trimmingCharacters(in: .whitespaces)
            if !command.isEmpty { recorder.handle(command) }
        }
        recorder.stop()   // stdin closed: the parent is gone
    }.start()
    recorder.begin()
    dispatchMain()
default:
    usage()
}
