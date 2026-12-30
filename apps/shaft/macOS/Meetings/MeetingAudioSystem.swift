import AudioToolbox
import CoreAudio
import Foundation

/// The inputs connected at one moment.
struct MeetingInputs: Equatable, Sendable {
    var microphones: [MeetingMicrophone]
    var devices: [String: AudioDeviceID]
    var defaultUID: String?
    var builtInUID: String?

    func device(_ uid: String) -> AudioDeviceID? { devices[uid] }

    /// The microphones to record from, best first: the chosen one, the system default, then this Mac's own, each only
    /// while connected. Any other input is the operator's to choose.
    func candidates(chosen: String?) -> [MeetingMicrophone] {
        var found: [MeetingMicrophone] = []
        for uid in [chosen, defaultUID, builtInUID].compactMap({ $0 }) where devices[uid] != nil {
            if !found.contains(where: { $0.uid == uid }), let microphone = microphones.first(where: { $0.uid == uid }) {
                found.append(microphone)
            }
        }
        return found
    }
}

/// The recording moved to another microphone, or stayed when asked to move.
struct MeetingInputChange: Sendable, Equatable {
    enum Cause: Sendable, Equatable {
        case chosen
        case disconnected(String)
        case stoppedSending(String)
        case defaultChanged
        case reconnected
        /// The same microphone, started again.
        case refreshed

        var name: String {
            switch self {
            case .chosen: "chosen"
            case .disconnected(let old): "\(old) disconnected"
            case .stoppedSending(let old): "\(old) sent no audio"
            case .defaultChanged: "system default changed"
            case .reconnected: "reconnected"
            case .refreshed: "restarted"
            }
        }
    }

    let microphone: MeetingMicrophone
    let chosenUID: String?
    let cause: Cause
}

/// One opened input: a microphone and, online, the tap of the other apps' sound, in one device. Its values never change
/// once made, so the IO thread reads them freely; what `close` clears is the control queue's.
final class MeetingSource: @unchecked Sendable {
    let microphone: MeetingMicrophone
    let device: AudioDeviceID
    let generation: UInt32
    let rate: Double
    let bufferChannels: [Int]           // per input buffer
    let micBuffers: Int                 // the first micBuffers buffers are the mic; the rest are the tap
    fileprivate let ioDevice: AudioObjectID
    fileprivate var tap: AudioObjectID              // these three: control queue
    fileprivate var aggregate: AudioObjectID
    fileprivate var procID: AudioDeviceIOProcID?

    init(microphone: MeetingMicrophone, device: AudioDeviceID, generation: UInt32, rate: Double, bufferChannels: [Int],
         micBuffers: Int, ioDevice: AudioObjectID = 0, tap: AudioObjectID = 0, aggregate: AudioObjectID = 0) {
        self.microphone = microphone
        self.device = device
        self.generation = generation
        self.rate = rate
        self.bufferChannels = bufferChannels
        self.micBuffers = micBuffers
        self.ioDevice = ioDevice
        self.tap = tap
        self.aggregate = aggregate
    }
}

/// What `MeetingCapture` asks of the Mac's audio: Core Audio, or in tests synthetic inputs that come and go.
protocol MeetingAudioSystem: Sendable {
    typealias Receive = @Sendable (UnsafePointer<AudioBufferList>, UnsafePointer<AudioTimeStamp>) -> Void
    func inputs() -> MeetingInputs
    func open(_ microphone: MeetingMicrophone, online: Bool, generation: UInt32) throws -> MeetingSource
    /// Calls `receive` on `queue`, one call at a time, until `close` (closing twice is harmless).
    func start(_ source: MeetingSource, on queue: DispatchQueue, _ receive: @escaping Receive) throws
    func close(_ source: MeetingSource)
    /// The rate it runs at now; nil when it cannot say.
    func rate(_ source: MeetingSource) -> Double?
}

struct CoreAudioMeetingSystem: MeetingAudioSystem {
    func inputs() -> MeetingInputs { MeetingMicrophones.inputs() }

    func open(_ microphone: MeetingMicrophone, online: Bool, generation: UInt32) throws -> MeetingSource {
        guard let device = MeetingMicrophones.device(uid: microphone.uid) else {
            throw NSError(domain: "MeetingCapture", code: 4, userInfo: [NSLocalizedDescriptionKey:
                "\(microphone.name) is not connected"])
        }
        let micChannels = try inputBufferChannels(device)
        guard online else {
            return MeetingSource(microphone: microphone, device: device, generation: generation, rate: try nominalRate(device),
                                 bufferChannels: micChannels, micBuffers: micChannels.count, ioDevice: device)
        }
        let own = ownProcessObject()
        let desc = CATapDescription(monoGlobalTapButExcludeProcesses: own != 0 ? [own] : [])
        desc.uuid = UUID()
        desc.name = "SHAFT meeting tap"
        desc.isPrivate = true
        desc.muteBehavior = .unmuted
        var tap = AudioObjectID(0)
        try check(AudioHardwareCreateProcessTap(desc, &tap), "create process tap (is System Audio Recording allowed for this app?)")
        var aggregate = AudioObjectID(0)
        do {
            let agg: [String: Any] = [
                kAudioAggregateDeviceNameKey: "SHAFT meeting",
                kAudioAggregateDeviceUIDKey: MeetingMicrophones.aggregatePrefix + UUID().uuidString,
                kAudioAggregateDeviceMainSubDeviceKey: microphone.uid,
                kAudioAggregateDeviceIsPrivateKey: true,
                kAudioAggregateDeviceIsStackedKey: false,
                kAudioAggregateDeviceTapAutoStartKey: true,
                kAudioAggregateDeviceSubDeviceListKey: [[kAudioSubDeviceUIDKey: microphone.uid]],
                kAudioAggregateDeviceTapListKey: [[kAudioSubTapUIDKey: desc.uuid.uuidString, kAudioSubTapDriftCompensationKey: true]],
            ]
            try check(AudioHardwareCreateAggregateDevice(agg as CFDictionary, &aggregate), "create aggregate device")
            let channels = try inputBufferChannels(aggregate)
            if channels.count <= micChannels.count {
                throw NSError(domain: "MeetingCapture", code: 1, userInfo: [NSLocalizedDescriptionKey:
                    "the aggregate shows \(channels.count) input buffers, the mic alone \(micChannels.count): no tap stream to record"])
            }
            return MeetingSource(microphone: microphone, device: device, generation: generation, rate: try nominalRate(aggregate),
                                 bufferChannels: channels, micBuffers: micChannels.count, ioDevice: aggregate, tap: tap,
                                 aggregate: aggregate)
        } catch {
            if aggregate != 0 { AudioHardwareDestroyAggregateDevice(aggregate) }
            AudioHardwareDestroyProcessTap(tap)
            throw error
        }
    }

    func start(_ source: MeetingSource, on queue: DispatchQueue, _ receive: @escaping Receive) throws {
        var pid: AudioDeviceIOProcID?
        try check(AudioDeviceCreateIOProcIDWithBlock(&pid, source.ioDevice, queue) { _, input, inputTime, _, _ in
            receive(input, inputTime)
        }, "create IOProc")
        source.procID = pid
        try check(AudioDeviceStart(source.ioDevice, pid), "start device")
    }

    func close(_ source: MeetingSource) {
        if let pid = source.procID {
            AudioDeviceStop(source.ioDevice, pid)
            AudioDeviceDestroyIOProcID(source.ioDevice, pid)
        }
        source.procID = nil
        if source.aggregate != 0 { AudioHardwareDestroyAggregateDevice(source.aggregate) }
        source.aggregate = 0
        if source.tap != 0 { AudioHardwareDestroyProcessTap(source.tap) }
        source.tap = 0
    }

    func rate(_ source: MeetingSource) -> Double? { try? nominalRate(source.ioDevice) }

    private func nominalRate(_ device: AudioObjectID) throws -> Double {
        try getValue(device, kAudioDevicePropertyNominalSampleRate, initial: Float64(48_000))
    }
}

// MARK: - Core Audio helpers

fileprivate func check(_ status: OSStatus, _ what: String) throws {
    if status != noErr { throw NSError(domain: "MeetingCapture", code: Int(status), userInfo: [NSLocalizedDescriptionKey: "\(what) failed: OSStatus \(status)"]) }
}

fileprivate func address(_ selector: AudioObjectPropertySelector, _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal) -> AudioObjectPropertyAddress {
    AudioObjectPropertyAddress(mSelector: selector, mScope: scope, mElement: kAudioObjectPropertyElementMain)
}

fileprivate func getValue<T>(_ obj: AudioObjectID, _ selector: AudioObjectPropertySelector, _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal,
                 initial: T, qualifier: UnsafeRawPointer? = nil, qualifierSize: UInt32 = 0) throws -> T {
    var addr = address(selector, scope)
    var value = initial
    var size = UInt32(MemoryLayout<T>.size)
    try check(AudioObjectGetPropertyData(obj, &addr, qualifierSize, qualifier, &size, &value), "get property \(selector)")
    return value
}

fileprivate func getString(_ obj: AudioObjectID, _ selector: AudioObjectPropertySelector) throws -> String {
    var addr = address(selector)
    var value: Unmanaged<CFString>?
    var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
    try check(AudioObjectGetPropertyData(obj, &addr, 0, nil, &size, &value), "get string \(selector)")
    return (value?.takeRetainedValue() as String?) ?? ""
}

/// Channels per input buffer of a device, in the order its IOProc receives them.
fileprivate func inputBufferChannels(_ device: AudioObjectID) throws -> [Int] {
    var addr = address(kAudioDevicePropertyStreamConfiguration, kAudioObjectPropertyScopeInput)
    var size: UInt32 = 0
    try check(AudioObjectGetPropertyDataSize(device, &addr, 0, nil, &size), "stream configuration size")
    let raw = UnsafeMutableRawPointer.allocate(byteCount: Int(size), alignment: MemoryLayout<AudioBufferList>.alignment)
    defer { raw.deallocate() }
    try check(AudioObjectGetPropertyData(device, &addr, 0, nil, &size, raw), "stream configuration")
    let list = UnsafeMutableAudioBufferListPointer(raw.assumingMemoryBound(to: AudioBufferList.self))
    return list.map { Int($0.mNumberChannels) }
}

/// This process's audio object, or 0 when Core Audio has none for it yet (then the tap excludes nothing — we play
/// no audio anyway).
fileprivate func ownProcessObject() -> AudioObjectID {
    var pid = getpid()
    return (try? getValue(AudioObjectID(kAudioObjectSystemObject), kAudioHardwarePropertyTranslatePIDToProcessObject,
                          initial: AudioObjectID(0), qualifier: &pid, qualifierSize: UInt32(MemoryLayout<pid_t>.size))) ?? 0
}
