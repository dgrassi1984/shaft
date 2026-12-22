import AppKit
import CoreAudio
import Foundation
import SHAFTKit

/// Which call apps hold the microphone now, read from Core Audio's process objects (macOS 14+): each process using
/// audio, its bundle ID and whether it is taking input. No permission is asked and no audio is read. SHAFT's own
/// process (a recording, dictation, voice mode) never counts.
enum MeetingCallDetector {
    static func appsHoldingMicrophone() -> [CallApp] {
        let own = ProcessInfo.processInfo.processIdentifier
        var seen = Set<String>()
        return processObjects().compactMap { process -> CallApp? in
            guard uint32(process, kAudioProcessPropertyIsRunningInput) == 1,
                  pid(process) != own,
                  let bundleID = bundleID(process),
                  let app = CallApp.of(bundleID: bundleID),
                  seen.insert(app.name).inserted else { return nil }
            return app
        }
    }

    /// What a recording's end is judged by: each call app's use of the microphone and of the speakers (its processes
    /// taken together: a browser's helpers are several), and whether any other app but SHAFT holds the microphone. Nil
    /// when any of it could not be read, or nothing is listed (SHAFT itself is, while it records).
    static func callAudio() -> (calls: [CallAudio], otherMicrophoneUser: Bool)? {
        #if DEBUG
        if let pretend { return pretend }
        #endif
        let own = ProcessInfo.processInfo.processIdentifier
        var calls: [String: CallAudio] = [:]
        var other = false
        let processes = processObjects()
        guard !processes.isEmpty else { return nil }
        for process in processes {
            guard let processID = pid(process) else { return nil }
            guard processID != own else { continue }
            guard let takesInput = uint32(process, kAudioProcessPropertyIsRunningInput),
                  let playsOutput = uint32(process, kAudioProcessPropertyIsRunningOutput) else { return nil }
            let (input, output) = (takesInput == 1, playsOutput == 1)
            guard input || output else { continue }
            guard let id = readBundleID(process) else { return nil }
            guard let app = CallApp.of(bundleID: id) else {
                other = other || input
                continue
            }
            var call = calls[app.name] ?? CallAudio(name: app.name, hold: app.browser ? CallWatch.browserHold : CallWatch.appHold,
                                                    input: false, output: false)
            call.input = call.input || input
            call.output = call.output || output
            calls[app.name] = call
        }
        return (calls.values.sorted { $0.name < $1.name }, other)
    }

    #if DEBUG
    /// A dev run's `fakecall`: what `callAudio` answers, in place of Core Audio.
    @MainActor static var pretendCall: (calls: [CallAudio], otherMicrophoneUser: Bool)? {
        get { pretend }
        set { pretend = newValue }
    }
    nonisolated(unsafe) private static var pretend: (calls: [CallAudio], otherMicrophoneUser: Bool)?
    #endif

    /// Includes background helpers and processes without a bundle identifier.
    @MainActor
    static func otherMicrophoneUser() -> String? {
        let own = ProcessInfo.processInfo.processIdentifier
        for process in processObjects() where uint32(process, kAudioProcessPropertyIsRunningInput) == 1 {
            let processID = pid(process)
            guard processID != own else { continue }
            let app = processID.flatMap { NSRunningApplication(processIdentifier: $0) }
            return app?.localizedName ?? bundleID(process) ?? processID.map { "Process \($0)" } ?? "Another process"
        }
        return nil
    }

    #if DEBUG
    /// Every process Core Audio lists, for a dev run's `micapps`: bundle ID, pid, input and output running.
    static func describeAll() -> [String] {
        processObjects().map { process in
            "\(bundleID(process) ?? "-") pid \(pid(process).map(String.init) ?? "-") in \(uint32(process, kAudioProcessPropertyIsRunningInput).map(String.init) ?? "-") out \(uint32(process, kAudioProcessPropertyIsRunningOutput).map(String.init) ?? "-")"
        }
    }
    #endif

    private static func address(_ selector: AudioObjectPropertySelector) -> AudioObjectPropertyAddress {
        AudioObjectPropertyAddress(mSelector: selector, mScope: kAudioObjectPropertyScopeGlobal,
                                   mElement: kAudioObjectPropertyElementMain)
    }

    private static func processObjects() -> [AudioObjectID] {
        var addr = address(kAudioHardwarePropertyProcessObjectList)
        let system = AudioObjectID(kAudioObjectSystemObject)
        var size: UInt32 = 0
        guard AudioObjectGetPropertyDataSize(system, &addr, 0, nil, &size) == noErr, size > 0 else { return [] }
        var ids = [AudioObjectID](repeating: 0, count: Int(size) / MemoryLayout<AudioObjectID>.size)
        guard AudioObjectGetPropertyData(system, &addr, 0, nil, &size, &ids) == noErr else { return [] }
        return Array(ids.prefix(Int(size) / MemoryLayout<AudioObjectID>.size))
    }

    private static func uint32(_ object: AudioObjectID, _ selector: AudioObjectPropertySelector) -> UInt32? {
        var addr = address(selector)
        var value: UInt32 = 0
        var size = UInt32(MemoryLayout<UInt32>.size)
        return AudioObjectGetPropertyData(object, &addr, 0, nil, &size, &value) == noErr ? value : nil
    }

    private static func pid(_ object: AudioObjectID) -> pid_t? {
        var addr = address(kAudioProcessPropertyPID)
        var value: pid_t = 0
        var size = UInt32(MemoryLayout<pid_t>.size)
        return AudioObjectGetPropertyData(object, &addr, 0, nil, &size, &value) == noErr ? value : nil
    }

    private static func bundleID(_ object: AudioObjectID) -> String? {
        readBundleID(object).flatMap { $0.isEmpty ? nil : $0 }
    }

    /// Empty for a process without one (a command-line tool), nil when it could not be read.
    private static func readBundleID(_ object: AudioObjectID) -> String? {
        var addr = address(kAudioProcessPropertyBundleID)
        var value: Unmanaged<CFString>?
        var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
        guard AudioObjectGetPropertyData(object, &addr, 0, nil, &size, &value) == noErr else { return nil }
        return value.map { $0.takeRetainedValue() as String } ?? ""
    }
}
