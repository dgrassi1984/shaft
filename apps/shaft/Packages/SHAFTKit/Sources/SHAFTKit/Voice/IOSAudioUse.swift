/// Voice, meeting capture, dictation and read-aloud take turns with the microphone: on iOS they share the process's
/// AVAudioSession; on the Mac voice mode and a meeting recording never run together (review 2026-11-27: SHAFT's
/// spoken replies went into the meeting's microphone).
@MainActor
public final class IOSAudioUse {
    public enum Owner: Equatable {
        case voice, meeting, readAloud, dictation
        #if os(macOS)
        case cowork
        #endif
    }

    public static let meetingInProgress = "Stop the meeting recording before starting voice mode."
    public static let shared = IOSAudioUse()
    public private(set) var owner: Owner?

    #if os(macOS)
    private var coworkYield: ((Owner) -> Void)?
    private var readers = 0

    public var isReadingAloud: Bool { readers > 0 }

    public func claimCowork(yield: @escaping (Owner) -> Void) -> Bool {
        guard claim(.cowork) else { return false }
        coworkYield = yield
        return true
    }

    func beginReadingAloud() {
        readers += 1
        if owner == .cowork { yieldCowork(to: .readAloud) }
    }

    func endReadingAloud() { readers -= 1 }

    private func yieldCowork(to next: Owner) {
        let yield = coworkYield
        release(.cowork)
        yield?(next)
    }
    #endif

    public init() {}

    public func claim(_ owner: Owner) -> Bool {
        #if os(macOS)
        if owner == .cowork, isReadingAloud { return false }
        if self.owner == .cowork, owner != .cowork { yieldCowork(to: owner) }
        #endif
        guard self.owner == nil else { return false }
        self.owner = owner
        return true
    }

    public func release(_ owner: Owner) {
        guard self.owner == owner else { return }
        self.owner = nil
        #if os(macOS)
        if owner == .cowork { coworkYield = nil }
        #endif
    }
}
