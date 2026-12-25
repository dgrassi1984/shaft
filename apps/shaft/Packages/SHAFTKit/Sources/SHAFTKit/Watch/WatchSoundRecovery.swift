import Foundation

/// What to do when the sound of a conversation on the watch breaks off, or does not open. No audio here: losses in,
/// the next step out.
///
/// The system stops a running engine whenever the microphone's or the speaker's format moves, and taking its own sound
/// out of the microphone (echo cancellation) moves them a tenth of a second after the start. So a stop is ordinary: the
/// sound is opened again, more than once, as the route may still be settling. Whether echo cancellation works at all on a
/// watch is not
/// documented. When the sound does not stay open with it, the conversation goes on without: it then does not listen while
/// the reply is read. Only what another app or a call took, or what stays closed after all this, waits for Resume.
public struct WatchSoundRecovery: Equatable, Sendable {
    public enum Loss: String, Equatable, Sendable, CaseIterable {
        /// The engine stopped itself (a format or a route moved).
        case stopped
        /// The engine says it runs, and nothing comes from the microphone.
        case silent
        /// Another app or a call took the sound.
        case interrupted
        /// The system's audio service started again: everything made with it is void.
        case reset
        /// Opening it failed.
        case failed
    }

    enum Step: Equatable, Sendable {
        case open(after: TimeInterval)
        case pause
    }

    /// False once the sound did not stay open with it: the next openings do without.
    private(set) var echoCancelled = true
    /// Openings since the sound last stayed open.
    private(set) var tries = 0

    /// Open this long, it stays open: what breaks it later is something new.
    static let settled: TimeInterval = 10
    /// Taken within this long of opening, it may be echo cancellation that was refused.
    static let atOnce: TimeInterval = 3
    /// The wait before each opening after a loss. As many with echo cancellation as without.
    static let waits: [TimeInterval] = [0, 0.3, 0.6, 1]
    /// After an interruption the other sound has just let go.
    static let handover: TimeInterval = 0.3

    /// The sound broke off after `open` seconds, or (`failed`) an opening did not succeed.
    mutating func lost(_ loss: Loss, open: TimeInterval = 0) -> Step {
        if open >= Self.settled { tries = 0 }
        if loss == .interrupted {
            // Never taken back from a call unasked. Taken as soon as it opened, the next opening is the plain one: were
            // it echo cancellation that the system refuses, Resume would end the same way each time.
            if open < Self.atOnce { echoCancelled = false }
            return .pause
        }
        if tries >= Self.waits.count {
            guard echoCancelled else { return .pause }
            echoCancelled = false
            tries = 0
        }
        defer { tries += 1 }
        return .open(after: Self.waits[tries])
    }

    /// You, or the system, say that it may open again.
    mutating func again() { tries = 0 }
}

/// One loss of the conversation's sound, for the iPhone to keep in its interaction log: a watch cannot be watched
/// from a Mac, and this says why it stopped. Never what was said.
public struct WatchSoundReport: Equatable, Sendable {
    public var loss: WatchSoundRecovery.Loss
    /// The error's code; 0 without one.
    public var code = 0
    /// How long the sound had been open, in milliseconds.
    public var openMs = 0
    public var tries = 0
    public var echoCancelled = true
    /// The microphone's sample rate then.
    public var rate = 0
    /// It waits for Resume.
    public var paused = false

    public var dictionary: [String: Any] {
        ["op": "sound", "loss": loss.rawValue, "code": code, "openMs": openMs, "tries": tries,
         "echoCancelled": echoCancelled, "rate": rate, "paused": paused]
    }

    public init(loss: WatchSoundRecovery.Loss, code: Int = 0, openMs: Int = 0, tries: Int = 0, echoCancelled: Bool = true,
         rate: Int = 0, paused: Bool = false) {
        self.loss = loss
        self.code = code
        self.openMs = openMs
        self.tries = tries
        self.echoCancelled = echoCancelled
        self.rate = rate
        self.paused = paused
    }

    public init?(_ dictionary: [String: Any]) {
        guard dictionary["op"] as? String == "sound",
              let loss = (dictionary["loss"] as? String).flatMap(WatchSoundRecovery.Loss.init(rawValue:)) else { return nil }
        self.init(loss: loss, code: dictionary["code"] as? Int ?? 0, openMs: dictionary["openMs"] as? Int ?? 0,
                  tries: dictionary["tries"] as? Int ?? 0, echoCancelled: dictionary["echoCancelled"] as? Bool ?? true,
                  rate: dictionary["rate"] as? Int ?? 0, paused: dictionary["paused"] as? Bool ?? false)
    }
}
