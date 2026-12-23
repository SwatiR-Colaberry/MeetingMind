// mmcapture: MeetingMind's macOS audio capture helper (STORY-001).
//
// It only captures and streams. It never writes audio to disk: the shared Python layer
// encrypts and stores it (docs/decisions/STORY-001-mac-capture.md, Q4).
//
//   mmcapture permissions            one JSON line: {"microphone": ..., "system_audio": ...}
//   mmcapture request-permissions    asks macOS for both, then prints the same JSON line
//   mmcapture devices                one JSON line: every audio device now, without recording,
//                                    {"inputs"|"outputs": [{"uid", "name", "transport",
//                                     "default"}]} (STORY-011)
//   mmcapture record --sources microphone,system_audio
//   mmcapture audio-activity         one JSON line: every process doing audio I/O now,
//                                    [{"pid", "bundle", "input", "output"}] (macOS 14+)
//   mmcapture call-codes             one JSON line: the call codes in window titles now,
//                                    {"titles": "readable"|"unreadable",
//                                     "codes": [{"bundle", "kind", "code"}]} (STORY-L01)
//
// record writes frames to stdout: 1 type byte, a 4-byte big-endian length, the payload.
//   'E' a JSON event: recording | paused | resumed | stopped | error | device_changed
//       device_changed {"lost_s", "attempts"}: the microphone was restarted during a call
//       (STORY-011). The lost time is written as silence, so both sources stay in step.
//   'M' microphone audio, 'S' system audio: 16 kHz mono signed 16-bit little-endian PCM
// It reads one command per line on stdin: pause | resume | stop. End of stdin means the
// parent is gone, so it stops: a helper never records on its own.
//
// Exit codes: 0 stopped, 2 bad usage or permission missing, 3 capture failed, 4 parent gone,
// 5 audio-activity unsupported (macOS before 14), 6 audio-activity could not be read,
// 7 the device list could not be read.
// Built for macOS 14.2+: system audio comes from a Core Audio process tap, which is audio only
// (decision Q47, docs/decisions/2026-12-09-real-meeting-findings.md). ScreenCaptureKit, used
// before, needs a video stream, so macOS showed MeetingMind as sharing the screen and badged
// every window. See scripts/build_mmcapture.sh.

import AVFoundation
import CoreAudio
import Foundation
import AppKit
import CoreGraphics

let FRAME_EVENT: UInt8 = 0x45   // 'E'
let FRAME_MIC: UInt8 = 0x4D     // 'M'
let FRAME_SYSTEM: UInt8 = 0x53  // 'S'
let SILENCE_LIMIT_S = 5.0       // both sources deliver buffers all the time, even in silence
let START_LIMIT_S = 8.0
let SWITCH_ATTEMPTS = 3         // tries to start the microphone after a device change
let SWITCH_RETRY_S = 0.5
let MAX_PADDING_S = 30.0

struct CaptureFailure: LocalizedError {
    let message: String
    var errorDescription: String? { message }
}

func check(_ status: OSStatus, _ what: String) throws {
    if status != noErr { throw CaptureFailure(message: "could not \(what) (OSStatus \(status))") }
}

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

// System audio is the "System Audio Recording Only" permission (TCC service
// kTCCServiceAudioCapture). macOS has no public call that checks or asks for it, so the TCC
// framework's own preflight and request are loaded at run time. If they cannot be loaded the
// answer is "unknown", which the Python side treats as not granted: recording never starts on
// a guess. Without the permission a tap still runs but delivers silence, so this check is the
// only honest signal.
let TCC_AUDIO_CAPTURE = "kTCCServiceAudioCapture" as CFString
typealias TCCPreflightFn = @convention(c) (CFString, CFDictionary?) -> Int
typealias TCCRequestFn = @convention(c) (CFString, CFDictionary?,
                                          @escaping @convention(block) (Bool) -> Void) -> Void
let tccHandle = dlopen("/System/Library/PrivateFrameworks/TCC.framework/Versions/A/TCC", RTLD_NOW)

func tccFunction<T>(_ name: String, _ type: T.Type) -> T? {
    guard let handle = tccHandle, let symbol = dlsym(handle, name) else {
        FileHandle.standardError.write("mmcapture: \(name) unavailable, system audio permission unknown\n"
            .data(using: .utf8)!)
        return nil
    }
    return unsafeBitCast(symbol, to: type)
}

func systemAudioStatus() -> String {
    guard let preflight = tccFunction("TCCAccessPreflight", TCCPreflightFn.self) else { return "unknown" }
    switch preflight(TCC_AUDIO_CAPTURE, nil) {
    case 0: return "granted"
    case 1: return "denied"
    default: return "not_determined"
    }
}

// macOS asks once; after a refusal only System Settings can change it (the menu opens it).
func requestSystemAudio() {
    if systemAudioStatus() != "not_determined" { return }
    guard let request = tccFunction("TCCAccessRequest", TCCRequestFn.self) else { return }
    let done = DispatchSemaphore(value: 0)
    request(TCC_AUDIO_CAPTURE, nil) { _ in done.signal() }
    _ = done.wait(timeout: .now() + 120)       // the user is answering a system prompt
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
    requestSystemAudio()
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

// ---- system audio: a Core Audio process tap ---------------------------------------------
//
// One global tap mixes every process's output to mono, except this helper's own. A global tap
// is not tied to an output device, so switching to headphones does not stop it, and it hears
// audio a browser plays from a background helper process (Safari's com.apple.WebKit.GPU,
// found 2026-12-01) without the per-app list ScreenCaptureKit needed. The tap is read through
// a private aggregate device that holds only the tap: no microphone of a headset can end up
// in its input. Nothing here is visible to other apps, and nothing is written to disk.

func processObject(for pid: pid_t) -> AudioObjectID? {
    var address = AudioObjectPropertyAddress(mSelector: kAudioHardwarePropertyTranslatePIDToProcessObject,
                                             mScope: kAudioObjectPropertyScopeGlobal,
                                             mElement: kAudioObjectPropertyElementMain)
    var pidValue = pid
    var object = AudioObjectID(kAudioObjectUnknown)
    var size = UInt32(MemoryLayout<AudioObjectID>.size)
    let status = AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &address,
                                            UInt32(MemoryLayout<pid_t>.size), &pidValue, &size, &object)
    return status == noErr && object != kAudioObjectUnknown ? object : nil
}

final class SystemTap {
    private var tapID = AudioObjectID(kAudioObjectUnknown)
    private var aggregateID = AudioObjectID(kAudioObjectUnknown)
    private var procID: AudioDeviceIOProcID?

    /// Starts the tap; `onBuffer` runs on `queue` for every IO cycle, silence included. The
    /// buffer is valid only during the call. On failure everything made so far is undone.
    func start(queue: DispatchQueue, onBuffer: @escaping (AVAudioPCMBuffer) -> Void) throws {
        do {
            try create(queue: queue, onBuffer: onBuffer)
        } catch {
            stop()
            throw error
        }
    }

    private func create(queue: DispatchQueue, onBuffer: @escaping (AVAudioPCMBuffer) -> Void) throws {
        let excluded = [getpid()].compactMap(processObject(for:))
        let description = CATapDescription(monoGlobalTapButExcludeProcesses: excluded)
        description.uuid = UUID()
        description.name = "MeetingMind system audio"
        description.isPrivate = true
        description.muteBehavior = .unmuted     // the user keeps hearing the call
        try check(AudioHardwareCreateProcessTap(description, &tapID), "create the system audio tap")

        guard var asbd = audioProperty(tapID, kAudioTapPropertyFormat, AudioStreamBasicDescription()),
              let format = AVAudioFormat(streamDescription: &asbd) else {
            throw CaptureFailure(message: "could not read the system audio tap's format")
        }
        debugLog("system audio tap format=\(format) excluded=\(excluded)")

        let aggregate: [String: Any] = [
            kAudioAggregateDeviceNameKey: "MeetingMind system audio",
            kAudioAggregateDeviceUIDKey: "com.meetingmind.mmcapture.\(UUID().uuidString)",
            kAudioAggregateDeviceIsPrivateKey: true,
            kAudioAggregateDeviceTapAutoStartKey: true,
            kAudioAggregateDeviceTapListKey: [[kAudioSubTapUIDKey: description.uuid.uuidString,
                                               kAudioSubTapDriftCompensationKey: true]],
        ]
        try check(AudioHardwareCreateAggregateDevice(aggregate as CFDictionary, &aggregateID),
                  "create the system audio device")
        try check(AudioDeviceCreateIOProcIDWithBlock(&procID, aggregateID, queue) { _, input, _, _, _ in
            guard let buffer = AVAudioPCMBuffer(pcmFormat: format, bufferListNoCopy: input,
                                                deallocator: nil) else {
                debugLog("system audio buffer could not be read")
                return
            }
            onBuffer(buffer)
        }, "attach to the system audio device")
        try check(AudioDeviceStart(aggregateID, procID), "start the system audio device")
    }

    /// Undoes whatever exists, in reverse order. Safe to call twice. A failure is reported,
    /// not hidden; the next step still runs so nothing is left behind.
    func stop() {
        func report(_ status: OSStatus, _ what: String) {
            if status != noErr {
                FileHandle.standardError.write("mmcapture: \(what) failed (OSStatus \(status))\n"
                    .data(using: .utf8)!)
            }
        }
        if let proc = procID {
            report(AudioDeviceStop(aggregateID, proc), "stopping the system audio device")
            report(AudioDeviceDestroyIOProcID(aggregateID, proc), "detaching from the system audio device")
            procID = nil
        }
        if aggregateID != kAudioObjectUnknown {
            report(AudioHardwareDestroyAggregateDevice(aggregateID), "removing the system audio device")
            aggregateID = AudioObjectID(kAudioObjectUnknown)
        }
        if tapID != kAudioObjectUnknown {
            report(AudioHardwareDestroyProcessTap(tapID), "removing the system audio tap")
            tapID = AudioObjectID(kAudioObjectUnknown)
        }
    }
}

// ---- the recorder -----------------------------------------------------------------------

final class Recorder: NSObject {
    let wantMic: Bool
    let wantSystem: Bool
    private let lock = NSLock()
    private var paused = false
    private var stopping = false
    private var pendingAnnounce: String? = "recording"   // sent once audio really flows
    private var micSeen = false
    private var systemSeen = false
    private var lastMic = Date()
    private var lastSystem = Date()
    private var phaseStarted = Date()
    private var engine: AVAudioEngine?
    private var switchingSince: Date?   // last microphone audio before a device change
    private var switchAttempts = 0
    private var systemTap: SystemTap?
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

    // Everything that builds or tears down the sources runs on the control queue, one at a
    // time, so a pause or stop cannot overlap a restart after a device change (STORY-011).
    func begin() {
        control.async {
            do {
                try self.startSources()
            } catch {
                fail("could not start capture: \(error.localizedDescription)", code: 3)
            }
            self.startWatchdog()
        }
    }

    private func startSources() throws {
        locked {
            micSeen = !wantMic
            systemSeen = !wantSystem
            lastMic = Date()
            lastSystem = Date()
            phaseStarted = Date()
            switchingSince = nil
        }
        if wantSystem { try startSystemAudio() }
        if wantMic { try startMicrophone() }
        announceIfReady()
    }

    private func stopSources() {
        if let engine = engine {
            engine.inputNode.removeTap(onBus: 0)
            engine.stop()
            self.engine = nil
        }
        if let tap = systemTap {
            tap.stop()
            systemTap = nil
        }
    }

    // System audio: a Core Audio process tap (SystemTap). Like the microphone it delivers
    // buffers all the time, silence included, so "started" means the first buffer arrived and
    // the watchdog reports a tap that stops delivering.
    private func startSystemAudio() throws {
        if systemAudioStatus() != "granted" {
            fail("permission missing: system_audio", code: 2)
        }
        let tap = SystemTap()
        try tap.start(queue: audioQueue) { [weak self] buffer in self?.systemBuffer(buffer) }
        systemTap = tap
    }

    private func startMicrophone() throws {
        if AVCaptureDevice.authorizationStatus(for: .audio) != .authorized {
            fail("permission missing: microphone", code: 2)
        }
        let engine = AVAudioEngine()
        let input = engine.inputNode
        let format = input.outputFormat(forBus: 0)
        if format.sampleRate <= 0 || format.channelCount == 0 {
            throw CaptureFailure(message: "no microphone available")
        }
        input.installTap(onBus: 0, bufferSize: 4096, format: format) { [weak self] buffer, _ in
            self?.microphoneBuffer(buffer)
        }
        NotificationCenter.default.addObserver(
            self, selector: #selector(audioDeviceChanged),
            name: .AVAudioEngineConfigurationChange, object: engine)
        engine.prepare()
        do {
            try engine.start()
        } catch {
            NotificationCenter.default.removeObserver(
                self, name: .AVAudioEngineConfigurationChange, object: engine)
            input.removeTap(onBus: 0)
            throw error
        }
        self.engine = engine
    }

    // Headphones plugged in or out: the engine stops itself. Restart it on the new device,
    // trying a few times (a Bluetooth headset can take a moment). If that fails the helper
    // exits and the engine's lost-capture rule (crash gap, restarts) takes over in Python.
    @objc private func audioDeviceChanged(_ note: Notification) {
        control.async {
            if self.locked({ self.paused || self.stopping }) { return }
            // A second notice from an engine already replaced is ignored.
            guard let engine = self.engine, (note.object as AnyObject?) === engine else { return }
            NotificationCenter.default.removeObserver(
                self, name: .AVAudioEngineConfigurationChange, object: engine)
            engine.inputNode.removeTap(onBus: 0)
            engine.stop()
            self.engine = nil
            self.locked {
                if self.switchingSince == nil { self.switchingSince = self.lastMic }
            }
            var lastError = ""
            for attempt in 1...SWITCH_ATTEMPTS {
                // Paused or stopping meanwhile: never open the microphone again.
                if self.locked({ self.paused || self.stopping }) { return }
                // The watchdog counts from here, not from before the change.
                self.locked { self.lastMic = Date(); self.switchAttempts = attempt }
                do {
                    try self.startMicrophone()
                    return
                } catch {
                    lastError = error.localizedDescription
                    FileHandle.standardError.write(
                        "mmcapture: microphone start \(attempt) after a device change failed: \(lastError)\n"
                            .data(using: .utf8)!)
                    if attempt < SWITCH_ATTEMPTS { Thread.sleep(forTimeInterval: SWITCH_RETRY_S) }
                }
            }
            fail("microphone lost after a device change: \(lastError)", code: 3)
        }
    }

    private func microphoneBuffer(_ buffer: AVAudioPCMBuffer) {
        var switched: (lost: Double, attempts: Int)?
        let skip: Bool = locked {
            lastMic = Date()
            micSeen = true
            if paused || stopping { return true }
            if let since = switchingSince {
                let length = Double(buffer.frameLength) / buffer.format.sampleRate
                switched = (max(0, Date().timeIntervalSince(since) - length), switchAttempts)
                switchingSince = nil
            }
            return false
        }
        if skip { return }
        announceIfReady()
        if let change = switched {
            // 16 kHz mono 16-bit: 32,000 bytes a second, whole samples only.
            let padding = Int(min(change.lost, MAX_PADDING_S) * 16000) * 2
            if padding > 0 { writeFrame(FRAME_MIC, Data(count: padding)) }
            event("device_changed", ["lost_s": (change.lost * 10).rounded() / 10,
                                     "attempts": change.attempts])
        }
        if let data = micConverter.convert(buffer) {
            debugBuffer("mic", buffer, data.count)
            if !data.isEmpty { writeFrame(FRAME_MIC, data) }
        }
    }

    private func systemBuffer(_ buffer: AVAudioPCMBuffer) {
        let skip: Bool = locked {
            lastSystem = Date()
            systemSeen = true
            return paused || stopping
        }
        if skip { return }
        announceIfReady()
        guard let data = systemConverter.convert(buffer) else {
            debugLog("system audio conversion failed for \(buffer.format)")
            return
        }
        debugBuffer("system", buffer, data.count)
        if !data.isEmpty { writeFrame(FRAME_SYSTEM, data) }
    }

    private func announceIfReady() {
        let name: String? = locked {
            guard let pending = pendingAnnounce, micSeen, systemSeen else { return nil }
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
                    let missing = [micSeen ? nil : "microphone", systemSeen ? nil : "system"]
                        .compactMap { $0 }.joined(separator: " or ")
                    return "no \(missing) audio within \(Int(START_LIMIT_S)) s of starting"
                }
                return nil
            }
            if wantMic && Date().timeIntervalSince(lastMic) > SILENCE_LIMIT_S {
                return "no microphone audio for \(Int(SILENCE_LIMIT_S)) s"
            }
            if wantSystem && Date().timeIntervalSince(lastSystem) > SILENCE_LIMIT_S {
                return "no system audio for \(Int(SILENCE_LIMIT_S)) s"
            }
            return nil
        }
        if let problem = problem { fail(problem, code: 3) }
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
        control.async {
            self.stopSources()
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
        control.async {
            do {
                try self.startSources()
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
        control.async {
            self.stopSources()
            event("stopped")
            exit(0)
        }
    }
}

// ---- main -------------------------------------------------------------------------------

// ---- devices (STORY-011) ----------------------------------------------------------------

func propertyAddress(_ selector: AudioObjectPropertySelector,
                     _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal)
    -> AudioObjectPropertyAddress {
    AudioObjectPropertyAddress(mSelector: selector, mScope: scope,
                               mElement: kAudioObjectPropertyElementMain)
}

func audioDeviceIDs() throws -> [AudioObjectID] {
    let system = AudioObjectID(kAudioObjectSystemObject)
    var address = propertyAddress(kAudioHardwarePropertyDevices)
    var size: UInt32 = 0
    try check(AudioObjectGetPropertyDataSize(system, &address, 0, nil, &size), "size the device list")
    var ids = [AudioObjectID](repeating: 0, count: Int(size) / MemoryLayout<AudioObjectID>.size)
    try check(AudioObjectGetPropertyData(system, &address, 0, nil, &size, &ids), "read the device list")
    return Array(ids.prefix(Int(size) / MemoryLayout<AudioObjectID>.size))
}

func defaultDevice(_ selector: AudioObjectPropertySelector) throws -> AudioObjectID {
    var address = propertyAddress(selector)
    var id = AudioObjectID(kAudioObjectUnknown)
    var size = UInt32(MemoryLayout<AudioObjectID>.size)
    try check(AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &address,
                                         0, nil, &size, &id), "read the default device")
    return id
}

// A device can vanish while it is being read; that one value is then "unknown", and said so.
func deviceString(_ id: AudioObjectID, _ selector: AudioObjectPropertySelector) -> String {
    var address = propertyAddress(selector)
    var value: Unmanaged<CFString>?
    var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
    let status = AudioObjectGetPropertyData(id, &address, 0, nil, &size, &value)
    guard status == noErr, let string = value?.takeRetainedValue() else {
        FileHandle.standardError.write("mmcapture: could not read a device property (OSStatus \(status))\n"
            .data(using: .utf8)!)
        return "unknown"
    }
    return string as String
}

func deviceTransport(_ id: AudioObjectID) -> String {
    var address = propertyAddress(kAudioDevicePropertyTransportType)
    var value: UInt32 = 0
    var size = UInt32(MemoryLayout<UInt32>.size)
    if AudioObjectGetPropertyData(id, &address, 0, nil, &size, &value) != noErr { return "unknown" }
    switch value {
    case kAudioDeviceTransportTypeBuiltIn: return "built_in"
    case kAudioDeviceTransportTypeBluetooth, kAudioDeviceTransportTypeBluetoothLE: return "bluetooth"
    case kAudioDeviceTransportTypeUSB: return "usb"
    case kAudioDeviceTransportTypeVirtual: return "virtual"
    case kAudioDeviceTransportTypeAggregate: return "aggregate"
    default: return "other"
    }
}

func hasStreams(_ id: AudioObjectID, _ scope: AudioObjectPropertyScope) -> Bool {
    var address = propertyAddress(kAudioDevicePropertyStreams, scope)
    var size: UInt32 = 0
    return AudioObjectGetPropertyDataSize(id, &address, 0, nil, &size) == noErr && size > 0
}

func printDevices() throws {
    let ids = try audioDeviceIDs()
    var result: [String: [[String: Any]]] = [:]
    for (key, scope, selector) in [
        ("inputs", kAudioObjectPropertyScopeInput, kAudioHardwarePropertyDefaultInputDevice),
        ("outputs", kAudioObjectPropertyScopeOutput, kAudioHardwarePropertyDefaultOutputDevice)] {
        let chosen = try defaultDevice(selector)
        result[key] = ids.filter { hasStreams($0, scope) }.map { id in
            ["uid": deviceString(id, kAudioDevicePropertyDeviceUID),
             "name": deviceString(id, kAudioObjectPropertyName),
             "transport": deviceTransport(id),
             "default": id == chosen]
        }
    }
    let data = try JSONSerialization.data(withJSONObject: result, options: [.sortedKeys])
    FileHandle.standardOutput.write(data + Data("\n".utf8))
}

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

// STORY-L01: which call is it? Only call codes leave this function, never a window title:
// every title is matched here and dropped. A Google Meet tab is titled "Meet - abc-defg-hij"
// while it is the window's front tab. Titles of other apps' windows can be read only with the
// screen-capture permission; without it they are empty, and that is reported, not guessed.
let meetTitle = try! NSRegularExpression(
    pattern: "^(?:\\(\\d+\\)\\s*)?Meet\\s*[-\u{2013}\u{2014}]\\s*([a-z]{3}-[a-z]{4}-[a-z]{3})(?![a-z-])")

func meetCode(_ title: String) -> String? {
    let range = NSRange(title.startIndex..., in: title)
    guard let match = meetTitle.firstMatch(in: title, range: range),
          let code = Range(match.range(at: 1), in: title) else { return nil }
    return String(title[code])
}

func printCallCodes() {
    let readable = CGPreflightScreenCaptureAccess()
    var rows: [[String: Any]] = []
    var seen = Set<String>()
    if readable,
       let windows = CGWindowListCopyWindowInfo([.optionAll, .excludeDesktopElements],
                                                kCGNullWindowID) as? [[String: Any]] {
        for window in windows {
            guard let title = window[kCGWindowName as String] as? String,
                  let pid = window[kCGWindowOwnerPID as String] as? Int32,
                  let code = meetCode(title) else { continue }
            let bundle = NSRunningApplication(processIdentifier: pid)?.bundleIdentifier ?? ""
            if seen.insert(bundle + " " + code).inserted {
                rows.append(["bundle": bundle, "kind": "meet", "code": code])
            }
        }
    }
    let out: [String: Any] = ["titles": readable ? "readable" : "unreadable", "codes": rows]
    let data = try! JSONSerialization.data(withJSONObject: out, options: [.sortedKeys])
    print(String(data: data, encoding: .utf8)!)
}

signal(SIGPIPE, SIG_IGN)
let args = Array(CommandLine.arguments.dropFirst())

func usage() -> Never {
    FileHandle.standardError.write(
        "usage: mmcapture permissions | request-permissions | devices | audio-activity | call-codes | record --sources microphone,system_audio\n"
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
case "devices":
    do {
        try printDevices()
        exit(0)
    } catch {
        FileHandle.standardError.write("mmcapture: \(error.localizedDescription)\n".data(using: .utf8)!)
        exit(7)
    }
case "audio-activity":
    if #available(macOS 14.0, *) {
        printAudioActivity()
        exit(0)
    }
    FileHandle.standardError.write("mmcapture: audio-activity needs macOS 14\n".data(using: .utf8)!)
    exit(5)
case "call-codes":
    printCallCodes()
    exit(0)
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
