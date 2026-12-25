import Foundation

public struct SSHHosts: Codable, Sendable, Equatable {
    public let hosts: [SSHHost]
    public let added: String?
}

public struct SSHHost: Codable, Sendable, Equatable, Identifiable {
    public enum Mode: String, Codable, Sendable {
        case ask, free, unknown

        public init(from decoder: Decoder) throws {
            self = Self(rawValue: try decoder.singleValueContainer().decode(String.self)) ?? .unknown
        }
    }

    public enum State: String, Codable, Sendable {
        case ok, hostKeyChanged = "host_key_changed", unknown

        public init(from decoder: Decoder) throws {
            self = Self(rawValue: try decoder.singleValueContainer().decode(String.self)) ?? .unknown
        }
    }

    public let id: String
    public let label: String
    public let host: String
    public let port: Int
    public let user: String
    public let mode: Mode
    public let state: State
    public let keyType: String
    public let fingerprint: String
    public let publicKey: String
    public let tested: Date?
    public let problem: String?
}

public struct SSHScan: Codable, Sendable, Equatable {
    public let host: String
    public let port: Int
    public let hostKey: String
    public let keyType: String
    public let fingerprint: String
}

public struct SSHRun: Codable, Sendable, Equatable, Identifiable {
    public enum State: String, Codable, Sendable {
        case running, done, failed, unknown

        public init(from decoder: Decoder) throws {
            self = Self(rawValue: try decoder.singleValueContainer().decode(String.self)) ?? .unknown
        }
    }

    public let id: String
    public let at: Date
    public let what: String
    public let how: String
    public let state: State
    public let exit: Int?
    public let seconds: Double?
}

struct SSHRunLog: Codable, Sendable {
    let runs: [SSHRun]
}
