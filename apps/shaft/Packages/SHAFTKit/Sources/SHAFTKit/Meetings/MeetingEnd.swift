import Foundation

/// Why a recording stopped without the operator pressing Stop.
public enum MeetingEndReason: String, Sendable, Equatable {
    case callEnded = "call_ended"
    case longest = "longest_recording"

    public var cause: String {
        switch self {
        case .callEnded: "the call ended"
        case .longest: "it reached the longest recording you allow"
        }
    }

    /// Said after the recording, until the next one.
    public var said: String { "Recording stopped and saved: \(cause)." }
}

/// What the operator is asked while a meeting records. A question that says when the recording stops stops it then
/// unless it is answered or its cause goes; the others leave the recording running until they are answered.
public enum MeetingEndQuestion: Equatable, Sendable {
    /// The call app let go of the microphone and of its sound: the recording stops at `stopsAt`.
    case callEnded(app: String, stopsAt: Date)
    /// The call app let go of the microphone, but it still plays sound or another app took the microphone.
    case callMaybeEnded(app: String)
    /// Nothing but a steady background for `MeetingEndWatch.silenceWindow`.
    case silence
    /// The longest recording allowed is reached at `stopsAt`.
    case longest(stopsAt: Date)

    public var stopsAt: Date? {
        switch self {
        case .callEnded(_, let date), .longest(let date): date
        case .callMaybeEnded, .silence: nil
        }
    }

    /// The same question, whatever its time: what is announced once.
    public var kind: String {
        switch self {
        case .callEnded: "callEnded"
        case .callMaybeEnded: "callMaybeEnded"
        case .silence: "silence"
        case .longest: "longest"
        }
    }

    public var headline: String {
        switch self {
        case .callEnded: "The call has ended"
        case .callMaybeEnded: "Has the call ended?"
        case .silence: "Is the meeting over?"
        case .longest(let date): "Recording stops at \(date.formatted(date: .omitted, time: .shortened))"
        }
    }

    public var detail: String {
        switch self {
        case .callEnded(let app, _): "\(app) closed the call. The recording is about to stop and be saved."
        case .callMaybeEnded(let app): "\(app) no longer uses the microphone. The recording goes on until you stop it."
        case .silence: "Nothing was heard for ten minutes. The recording goes on until you stop it."
        case .longest: "It reaches the longest recording you allow. It is saved then, unless you continue."
        }
    }

    public var keepTitle: String {
        if case .longest = self { "Continue 1 Hour" } else { "Keep Recording" }
    }
}

/// The operator's choices about how a recording ends (Settings → Meetings), read again at every sample.
public struct MeetingEndRules: Equatable, Sendable {
    public static let callEndKey = "meetings.stopWhenCallEnds"
    public static let silenceKey = "meetings.askOnSilence"
    public static let longestKey = "meetings.longestHours"
    public static let defaultLongestHours = 4
    /// The hours offered; 0 is no limit.
    public static let longestChoices = [1, 2, 3, 4, 6, 8, 12, 0]

    public var stopsWhenCallEnds: Bool
    public var asksOnSilence: Bool
    public var longest: TimeInterval?

    public init(stopsWhenCallEnds: Bool = true, asksOnSilence: Bool = true,
                longest: TimeInterval? = TimeInterval(defaultLongestHours * 3600)) {
        self.stopsWhenCallEnds = stopsWhenCallEnds
        self.asksOnSilence = asksOnSilence
        self.longest = longest
    }

    public init(defaults: UserDefaults) {
        let hours = defaults.object(forKey: Self.longestKey) as? Int ?? Self.defaultLongestHours
        self.init(stopsWhenCallEnds: defaults.object(forKey: Self.callEndKey) as? Bool ?? true,
                  asksOnSilence: defaults.object(forKey: Self.silenceKey) as? Bool ?? true,
                  longest: hours > 0 ? TimeInterval(hours * 3600) : nil)
    }

    public static func longestTitle(_ hours: Int) -> String {
        hours == 0 ? "No limit" : hours == 1 ? "1 hour" : "\(hours) hours"
    }
}

/// One call app's use of the audio devices now, its processes taken together.
public struct CallAudio: Equatable, Sendable {
    public let name: String
    /// How long it must hold the microphone to count as a call (a browser longer: it also dictates and searches).
    public let hold: TimeInterval
    public var input: Bool
    public var output: Bool

    public init(name: String, hold: TimeInterval, input: Bool, output: Bool) {
        self.name = name
        self.hold = hold
        self.input = input
        self.output = output
    }
}

/// Follows one recording, sample by sample, and says when it should ask and when it should stop. In doubt the
/// recording goes on: only a call that closed (its app holds neither the microphone nor the speakers) and the longest
/// recording allowed stop it, both after a question that stayed in sight for its whole time. The end of the calendar
/// event is not looked at. No clock and no audio of its own, so it is tested apart from them.
public struct MeetingEndWatch: Sendable {
    /// A call app quiet on both sides for this long has closed the call; a dropped connection has this and
    /// `callCountdown` to come back.
    public static let callGone: TimeInterval = 10
    public static let callCountdown: TimeInterval = 60
    /// A call app without the microphone but still playing (muted, or another tab): asked after this long.
    public static let callUnsure: TimeInterval = 120
    public static let silenceWindow: TimeInterval = 600
    /// Speech and its pauses are far apart in level; an empty room, a fan or a muted call stay within this.
    public static let silenceSpread: Float = 10
    public static let longestLead: TimeInterval = 600
    public static let extensionTime: TimeInterval = 3600
    /// Samples further apart than this (the Mac asleep, the app suspended) start every wait again.
    public static let sampleGap: TimeInterval = 30
    /// The call's waits are short, so a shorter gap starts them again: a minute partly slept through is no notice, and
    /// a call app needs a moment after waking to take its devices back.
    public static let callSampleGap: TimeInterval = 5

    public private(set) var question: MeetingEndQuestion?

    private let started: Date
    private var last: Date?
    private var heldSince: [String: Date] = [:]
    private var followed: Set<String> = []
    private var lastApp = ""
    private var goneSince: Date?
    private var releasedSince: Date?
    private var keptUnsure = false
    private var levels: [(at: Date, level: Float)] = []
    private var listeningSince: Date?
    private var keptSilence = false
    private var extendedTo: Date?
    private var longestStop: Date?

    public init(started: Date) {
        self.started = started
    }

    /// `level` is the loudest of the recorded channels in dBFS, nil while it says nothing (paused, or the computer's
    /// audio never arrived). `calls` are the call apps using audio, nil when that could not be read: not knowing is
    /// never taken for a call that closed. `otherMicrophoneUser` is whether any other app holds the microphone.
    /// Returns why to stop now, or nil.
    public mutating func sample(level: Float?, calls: [CallAudio]? = [], otherMicrophoneUser: Bool = false,
                                rules: MeetingEndRules, at now: Date) -> MeetingEndReason? {
        if let last, now.timeIntervalSince(last) > Self.sampleGap || now < last {
            listeningSince = nil
            longestStop = nil
        }
        if let last, now.timeIntervalSince(last) > Self.callSampleGap || now < last { restartCallWaits() }
        last = now
        var call: MeetingEndQuestion?
        if rules.stopsWhenCallEnds, let calls {
            call = callQuestion(calls, otherMicrophoneUser: otherMicrophoneUser, at: now)
        } else {
            restartCallWaits()
        }
        let longest = longestQuestion(rules, at: now)
        let silence = rules.asksOnSilence ? silenceQuestion(level, at: now) : nil
        if !rules.asksOnSilence { listeningSince = nil }
        // The two that stop come first, the sooner of them before the other.
        question = [call, longest].compactMap { $0 }.filter { $0.stopsAt != nil }.min { $0.stopsAt! < $1.stopsAt! }
            ?? call ?? silence
        guard let question, let stopsAt = question.stopsAt, now >= stopsAt else { return nil }
        if case .callEnded = question { return .callEnded }
        return .longest
    }

    /// The recording is paused (a phone call took the microphone): nothing is asked, nothing stops it, and every wait
    /// starts again once it goes on.
    public mutating func pause() {
        restartCallWaits()
        listeningSince = nil
        longestStop = nil
        question = nil
    }

    private mutating func restartCallWaits() {
        heldSince = [:]
        goneSince = nil
        releasedSince = nil
    }

    /// The operator keeps recording: the question goes, and comes back only for a new cause. A countdown hidden behind
    /// the one answered starts again, so it is seen for its whole time too.
    public mutating func keep() {
        switch question {
        case .callEnded:
            followed = []            // the next call that takes the microphone is followed again
            keptUnsure = false
            restartCallWaits()
            longestStop = nil
        case .callMaybeEnded: keptUnsure = true
        case .silence: keptSilence = true
        case .longest(let stopsAt):
            extendedTo = stopsAt.addingTimeInterval(Self.extensionTime)
            longestStop = nil
            restartCallWaits()
        case nil: break
        }
        question = nil
    }

    private mutating func callQuestion(_ calls: [CallAudio], otherMicrophoneUser: Bool, at now: Date) -> MeetingEndQuestion? {
        let holding = calls.filter(\.input)
        heldSince = heldSince.filter { name, _ in holding.contains { $0.name == name } }
        for app in holding { heldSince[app.name] = heldSince[app.name] ?? now }
        // During a followed call, an app that takes the microphone even briefly may be where the call moved to.
        if !followed.isEmpty || holding.contains(where: { now.timeIntervalSince(heldSince[$0.name] ?? now) >= $0.hold }) {
            followed.formUnion(holding.map(\.name))
        }
        guard !followed.isEmpty else { return nil }
        // An app that takes the microphone counts at once here: a call moved to another app is not over.
        if let app = holding.first {
            if followed.contains(app.name) { lastApp = app.name }
            goneSince = nil
            releasedSince = nil
            return nil
        }
        if lastApp.isEmpty { lastApp = followed.sorted().first ?? "" }
        let released = releasedSince ?? now
        releasedSince = released
        let playing = calls.contains { $0.output && followed.contains($0.name) }
        let unsure: MeetingEndQuestion? = !keptUnsure && now.timeIntervalSince(released) >= Self.callUnsure
            ? .callMaybeEnded(app: lastApp) : nil
        if playing || otherMicrophoneUser {
            goneSince = nil
            return unsure
        }
        let gone = goneSince ?? now
        goneSince = gone
        guard now.timeIntervalSince(gone) >= Self.callGone else { return unsure }
        return .callEnded(app: lastApp, stopsAt: gone.addingTimeInterval(Self.callGone + Self.callCountdown))
    }

    private mutating func longestQuestion(_ rules: MeetingEndRules, at now: Date) -> MeetingEndQuestion? {
        guard let longest = rules.longest else {
            longestStop = nil
            return nil
        }
        let limit = max(started.addingTimeInterval(longest), extendedTo ?? .distantPast)
        guard now >= limit.addingTimeInterval(-Self.longestLead) else {
            longestStop = nil
            return nil
        }
        // Always the whole notice, also when the limit passed while the Mac slept or was lowered during the recording.
        let stop = longestStop ?? max(limit, now.addingTimeInterval(Self.longestLead))
        longestStop = stop
        return .longest(stopsAt: stop)
    }

    private mutating func silenceQuestion(_ level: Float?, at now: Date) -> MeetingEndQuestion? {
        guard let level else {
            listeningSince = nil
            return nil
        }
        if listeningSince == nil { levels = [] }
        let since = listeningSince ?? now
        listeningSince = since
        levels.append((now, max(-90, level)))
        levels.removeAll { now.timeIntervalSince($0.at) > Self.silenceWindow }
        guard now.timeIntervalSince(since) >= Self.silenceWindow else { return nil }
        let sorted = levels.map(\.level).sorted()
        let spread = sorted[sorted.count * 95 / 100] - sorted[sorted.count * 5 / 100]
        guard spread < Self.silenceSpread else {
            keptSilence = false
            return nil
        }
        return keptSilence ? nil : .silence
    }
}
