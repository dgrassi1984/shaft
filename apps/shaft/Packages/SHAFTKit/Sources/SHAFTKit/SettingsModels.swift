import Foundation

/// `GET /supervisor/settings` (§15.4): what a fresh supervisor process reads.
public struct SupervisorSettingsResponse: Codable, Sendable, Equatable {
    public var settings: [SupervisorSetting]
    public var file: String
}

public struct SupervisorSetting: Codable, Sendable, Equatable {
    public var name: String
    public var value: String
    public var source: String
    public var `default`: String
    public var help: String
    public var group: String
    public var services: [String]
    public var web: Bool
    public var inFile: String?
    public var notLive: [String]
    public var env: String?
    public var kind: String
    public var choices: [String]
}

/// `POST /supervisor/settings`: the CLI's answer and the fresh listing.
public struct SupervisorSettingSaved: Codable, Sendable, Equatable {
    public var said: String
    public var settings: [SupervisorSetting]
    public var file: String
}

public struct InstanceSettings: Codable, Sendable, Equatable {
    public var instance: String
    public var paused: Bool
    public var model: Model
    public var effort: Effort
    public var wakeInterval: WakeInterval
    public var wakeOnMessages: WakeOnMessages?  // nil from older servers
    public var cloudCap: CloudCap
    public var channel: Channel
    public var operatorName: OperatorName
    public var voiceMode: VoiceMode
    public var readingProgress: VoiceMode?  // nil from older servers
    public var voiceEffort: VoiceEffort
    /// WATCH_MAIL / WATCH_CALENDAR / WATCH_GCHAT / WATCH_MEETINGS (off, inbox or wake); nil from a server without them.
    public var watchMail: Watch?
    public var watchCalendar: Watch?
    public var watchGchat: Watch?
    public var watchMessenger: Watch?
    public var watchMeetings: Watch?

    public struct Watch: Codable, Sendable, Equatable {
        public var value: String
        public var choices: [String]
    }

    /// The watch a field names, for the four watch fields.
    public func watch(_ field: SettingField) -> Watch? {
        switch field {
        case .watchMail: watchMail
        case .watchCalendar: watchCalendar
        case .watchGchat: watchGchat
        case .watchMessenger: watchMessenger
        case .watchMeetings: watchMeetings
        default: nil
        }
    }

    public struct Model: Codable, Sendable, Equatable {
        public var value: String
        public var choices: [Choice]
        public var backend: String?
        public var backends: [Backend]?

        public struct Backend: Codable, Sendable, Equatable {
            public var id: String
            public var label: String
        }

        public struct Choice: Codable, Sendable, Equatable {
            public var model: String
            public var label: String
            public var backend: String?
            public var name: String?
        }
    }

    public struct Effort: Codable, Sendable, Equatable {
        public var value: String?
        public var choices: [String]?
    }

    public struct WakeInterval: Codable, Sendable, Equatable {
        public var value: Int
        public var effective: Int
    }

    public struct WakeOnMessages: Codable, Sendable, Equatable {
        public var value: Bool
        public var minMinutes: Int
        public var perDay: Int
    }

    public struct CloudCap: Codable, Sendable, Equatable {
        public var value: Double?
        public var spentToday: Double
    }

    public struct Channel: Codable, Sendable, Equatable {
        public var value: String
        public var choices: [String]
    }

    public struct VoiceMode: Codable, Sendable, Equatable {
        public var value: String
        public var choices: [String]
    }

    public struct VoiceEffort: Codable, Sendable, Equatable {
        public var value: String
        public var choices: [String]?
    }

    public struct OperatorName: Codable, Sendable, Equatable {
        public var value: String
    }

    public func value(for field: SettingField) -> SettingValue {
        switch field {
        case .model: .string(model.value)
        case .effort: effort.value.map(SettingValue.string) ?? .null
        case .wakeInterval: .int(wakeInterval.value)
        case .wakeOnMessages: wakeOnMessages.map { .bool($0.value) } ?? .null
        case .cloudCap: cloudCap.value.map(SettingValue.double) ?? .null
        case .channel: .string(channel.value)
        case .operatorName: .string(operatorName.value)
        case .voiceMode: .string(voiceMode.value)
        case .readingProgress: .string(readingProgress?.value ?? "on")
        case .voiceEffort: .string(voiceEffort.value)
        case .watchMail, .watchCalendar, .watchGchat, .watchMessenger, .watchMeetings: .string(watch(field)?.value ?? "off")
        }
    }
}

public enum SettingField: String, Codable, Sendable, CaseIterable {
    case model, effort, channel
    case wakeInterval = "wake_interval"
    case wakeOnMessages = "wake_on_messages"
    case cloudCap = "cloud_cap"
    case operatorName = "operator_name"
    case voiceMode = "voice_mode"
    case readingProgress = "reading_progress"
    case voiceEffort = "voice_effort"
    case watchMail = "watch_mail"
    case watchCalendar = "watch_calendar"
    case watchGchat = "watch_gchat"
    case watchMessenger = "watch_messenger"
    case watchMeetings = "watch_meetings"

    /// The watches, in the order the settings show them.
    public static let watches: [SettingField] = [.watchMeetings, .watchMail, .watchCalendar, .watchGchat, .watchMessenger]
}

/// A scalar JSON value. `.null` explicitly unsets effort or the cloud-cap override.
public enum SettingValue: Codable, Sendable, Equatable {
    case string(String)
    case bool(Bool)
    case int(Int)
    case double(Double)
    case null

    public init(from decoder: any Decoder) throws {
        let container = try decoder.singleValueContainer()
        if container.decodeNil() { self = .null }
        else if let value = try? container.decode(String.self) { self = .string(value) }
        else if let value = try? container.decode(Bool.self) { self = .bool(value) }
        else if let value = try? container.decode(Int.self) { self = .int(value) }
        else { self = .double(try container.decode(Double.self)) }
    }

    public func encode(to encoder: any Encoder) throws {
        var container = encoder.singleValueContainer()
        switch self {
        case .string(let value): try container.encode(value)
        case .bool(let value): try container.encode(value)
        case .int(let value): try container.encode(value)
        case .double(let value): try container.encode(value)
        case .null: try container.encodeNil()
        }
    }
}

public struct SettingSave: Codable, Sendable, Equatable {
    public var settings: InstanceSettings
    public var applies: String
    public var notes: [String]?
}

/// `GET /app/v1/version` (§19): the release the web service runs (git describe) and its `/app/v1` version; on loopback
/// also the checkout it runs from (`project`), never over the tailnet; with the loopback path on (SHAFT_WEB_LOCAL), its
/// port and its process's id (`localPort`, `localId`) to every caller.
public struct ServerVersion: Codable, Sendable, Equatable {
    public var server: String
    public var api: Int
    public var project: String?
    public var localPort: Int?          // `local_port` (SHAFTJSON converts snake case)
    /// `local_id`: what `GET <loopback>/app/v1/local` answers when it is this same server.
    public var localId: String?

    public init(server: String, api: Int, project: String? = nil, localPort: Int? = nil, localId: String? = nil) {
        self.server = server
        self.api = api
        self.project = project
        self.localPort = localPort
        self.localId = localId
    }
}

public struct ServicesResponse: Codable, Sendable, Equatable {
    public var services: [ServiceStatus]
    public var version: String?
}

public struct ServiceStatus: Codable, Sendable, Equatable {
    public var name: String
    public var running: Bool
    public var pid: Int?
    public var started: Date?
    public var commit: String?
    public var version: String?
    public var busy: String
    public var drain: ServiceDrain?
}

public struct ServiceDrain: Codable, Sendable, Equatable {
    public var state: String
    public var waiting: [String]
    public var deadline: Date?

    public var pending: Bool { state == "draining" }
}

/// The web process and the last server restart (docs/app-api.md §15.2).
public struct ServerRestart: Codable, Sendable, Equatable {
    public let pid: Int
    /// Kept as a string so a new state does not make the rest of the response unreadable.
    public let state: String
    public let at: Date?
    public let error: String?
    public let stale: [String]
    /// What Restart Now would interrupt; nil from a server that cannot restart now (it predates `force`).
    public let open: OpenWork?

    private enum CodingKeys: String, CodingKey { case pid, state, at, error, stale, open }

    public init(from decoder: any Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        pid = try fields.decode(Int.self, forKey: .pid)
        state = try fields.decode(String.self, forKey: .state)
        at = try? fields.decode(Date.self, forKey: .at)
        error = try fields.decodeIfPresent(String.self, forKey: .error)
        stale = try fields.decodeIfPresent([String].self, forKey: .stale) ?? []
        open = try? fields.decodeIfPresent(OpenWork.self, forKey: .open)
    }
}

/// `open` of GET /server/restart (docs/app-api.md §15.2): the instances' open conversations, the instances replying
/// now, and the scheduler's runs. A forced restart cuts them all.
public struct OpenWork: Codable, Sendable, Equatable {
    public var conversations: Int
    public var replying: [String]
    public var cycles: [String]

    public init(conversations: Int, replying: [String], cycles: [String]) {
        self.conversations = conversations
        self.replying = replying
        self.cycles = cycles
    }

    public var isEmpty: Bool { conversations == 0 && replying.isEmpty && cycles.isEmpty }

    /// One sentence for the Restart Now confirmation: what it interrupts, counted.
    public var summary: String {
        if isEmpty { return "No conversation or reply is open now. Every service restarts at once." }
        var parts: [String] = []
        if conversations > 0 {
            parts.append("\(conversations) open conversation\(conversations == 1 ? "" : "s")")
        }
        if !replying.isEmpty {
            parts.append(replying.count == 1 ? "\(replying[0])'s reply" : "the replies of \(replying.joined(separator: ", "))")
        }
        if !cycles.isEmpty {
            parts.append("\(cycles.count) scheduler run\(cycles.count == 1 ? "" : "s") (\(cycles.joined(separator: ", ")))")
        }
        let list = parts.count > 1 ? parts.dropLast().joined(separator: ", ") + " and " + parts.last! : parts[0]
        return "This interrupts \(list). They end unfinished."
    }
}

public enum RestartOutcome: Sendable, Equatable {
    case restarted
    case waiting
    case failed(String)
    case unconfirmed
}
