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

    /// Includes background helpers and processes without a bundle identifier, except known system speech services.
    @MainActor
    static func otherMicrophoneUser() -> String? {
        let own = ProcessInfo.processInfo.processIdentifier
        let processes = processObjects().lazy.compactMap { process -> (pid: pid_t?, bundleID: String?)? in
            guard uint32(process, kAudioProcessPropertyIsRunningInput) == 1 else { return nil }
            let processID = pid(process)
            guard processID != own else { return nil }
            return (processID, bundleID(process))
        }
        guard let process = CoworkMicrophoneUser.first(in: processes, bundleID: { $0.bundleID }) else { return nil }
        let app = process.pid.flatMap { NSRunningApplication(processIdentifier: $0) }
        return app?.localizedName ?? process.bundleID ?? process.pid.map { "Process \($0)" } ?? "Another process"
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
        var addr = address(kAudioProcessPropertyBundleID)
        var value: Unmanaged<CFString>?
        var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
        guard AudioObjectGetPropertyData(object, &addr, 0, nil, &size, &value) == noErr,
              let text = value?.takeRetainedValue() as String?, !text.isEmpty else { return nil }
        return text
    }
}
