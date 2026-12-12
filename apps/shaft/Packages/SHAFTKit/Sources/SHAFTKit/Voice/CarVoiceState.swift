import Foundation

/// A button in the action row of CarPlay's voice screen (End sits in the navigation bar).
public enum CarVoiceAction: String, Sendable {
    case mute, send, add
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

    /// Send while it listens (or hears you): what you said goes now, and with sending on a pause off, only then.
    public var canSend: Bool { self == .listening }

    /// Add while it thinks or speaks: what you say next goes to the reply, which carries on.
    public var canAdd: Bool { self == .thinking || self == .speaking }

    /// The action row, in order: Mute (or Unmute), then Send or Add. With fewer slots than that, Send or Add stays and
    /// Mute moves to the bar (`muteInBar`). Two slots (the car's usual count) keep both: Add once pushed Mute out.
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

    /// Whether Mute needs the navigation bar because the action row cannot hold it beside Send or Add.
    public static func muteInBar(room: Int) -> Bool { room < 2 }

    /// The instances the car offers: those whose voice mode is on, in the server's order.
    public static func voiceInstances(_ rows: [InstanceRow]) -> [String] {
        rows.filter { $0.voiceMode == "on" }.map(\.name)
    }
}
