import Foundation

/// A button in the action row of CarPlay's voice screen (End sits in the navigation bar).
public enum CarVoiceAction: String, Sendable {
    case mute, send, add
}

public enum CarVoiceBarItem: Sendable {
    case end, mute, route, language, sendMode
}

/// What CarPlay's voice screen shows of a voice session: five states, the most a voice control template takes.
/// Muted wins over the rest so the mute control offers Unmute while the microphone is off.
public enum CarVoiceState: String, CaseIterable, Sendable {
    case starting, listening, thinking, speaking, muted

    /// `running`: the session started (before that, and after it ended, the car shows Starting).
    public init(running: Bool, session: VoiceState?, muted: Bool) {
        guard running, let session, session != .idle, session != .ended else {
            self = .starting
            return
        }
        if muted {
            self = .muted
            return
        }
        switch session {
        case .idle, .ended: self = .starting
        case .listening, .userTalking: self = .listening
        case .thinking: self = .thinking
        case .speaking: self = .speaking
        }
    }

    /// Longest first: the template shows the longest that fits. `name` as status lines speak it.
    public func titles(name: String) -> [String] {
        switch self {
        case .starting: ["Starting voice mode with \(name)", "Starting"]
        case .listening: ["\(name) is listening", "Listening"]
        case .thinking: ["\(name) is thinking", "Thinking"]
        case .speaking: ["\(name) is speaking", "Speaking"]
        case .muted: ["Muted: \(name) can't hear you", "Muted"]
        }
    }

    /// Mute (or Unmute) once the session runs. End is in the navigation bar.
    public var canMute: Bool { self != .starting }

    /// Send what you said now, including a manual turn kept when you muted.
    public var canSend: Bool { self == .listening || self == .muted }

    /// Add while it thinks or speaks: what you say next goes to the reply, which carries on.
    public var canAdd: Bool { self == .thinking || self == .speaking }

    /// The action row, in order: Mute (or Unmute), then Send or Add. With fewer slots than that, Send or Add stays and
    /// Mute moves to the bar. Two slots keep both.
    public func actions(room: Int) -> [CarVoiceAction] {
        var actions: [CarVoiceAction] = []
        if canMute { actions.append(.mute) }
        if canSend {
            actions.append(.send)
        } else if canAdd {
            actions.append(.add)
        }
        return Array(actions.suffix(max(room, 0)))
    }

    public static func barItems(room: Int, hasRoute: Bool) -> (leading: [CarVoiceBarItem], trailing: [CarVoiceBarItem]) {
        if room < 2 {
            return ([.end, .mute], [.language, hasRoute ? .route : .sendMode])
        }
        return (hasRoute ? [.end, .route] : [.end], [.language, .sendMode])
    }

    /// With `since` (when the conversation started), its newest usable map, kept through answers without one; nil when it
    /// gave none, so the voice screen never offers an earlier trip. Without it, the newest reply's map.
    public static func latestRoute(in replies: [AssistantItem], since: Date?) -> ChatMap? {
        func usableMap(_ reply: AssistantItem) -> ChatMap? {
            reply.maps.last { map in
                !map.isExpired && MapLinks.apple(map, road: map.road, stops: Set(map.stops.indices)) != nil
            }
        }
        // Feed timestamps have second precision. For equal times, prefer the later item in the feed.
        let newestFirstForTies = replies.reversed()
        if let since {
            return newestFirstForTies.filter { $0.ts >= since && usableMap($0) != nil }
                .max(by: { $0.ts < $1.ts }).flatMap(usableMap)
        }
        return newestFirstForTies.max(by: { $0.ts < $1.ts }).flatMap(usableMap)
    }

    /// The instances the car offers: those whose voice mode is on, in the server's order.
    public static func voiceInstances(_ rows: [InstanceRow]) -> [String] {
        rows.filter { $0.voiceMode == "on" }.map(\.name)
    }
}
