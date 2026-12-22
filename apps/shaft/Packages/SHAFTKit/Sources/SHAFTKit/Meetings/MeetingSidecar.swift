import Foundation

/// The recording details kept beside the audio, including its start before recording has finished.
public struct MeetingSidecar: Codable, Equatable, Sendable {
    public struct Gap: Codable, Equatable, Sendable {
        public let start: TimeInterval
        public let end: TimeInterval
        public let reason: String
        /// How long the gap lasted on the clock: paused time is absent from the file, so `start` and `end` can be
        /// the same audio position (review 2026-11-27: a ten-minute call read as a gap of no length).
        public var wallSeconds: TimeInterval? = nil

        public init(start: TimeInterval, end: TimeInterval, reason: String, wallSeconds: TimeInterval? = nil) {
            self.start = start
            self.end = end
            self.reason = reason
            self.wallSeconds = wallSeconds
        }

        enum CodingKeys: String, CodingKey {
            case start, end, reason
            case wallSeconds = "wall_seconds"
        }
    }

    public let started: Date
    public var ended: Date?
    public let mode: String
    public var inputDevice: String
    public var device: String?
    public var duration: TimeInterval?
    public var stoppedBy: String?
    public var gaps: [Gap] = []
    public var problems: [String] = []

    enum CodingKeys: String, CodingKey {
        case started, ended, mode, device, duration, gaps, problems
        case inputDevice = "input_device"
        case stoppedBy = "stopped_by"
    }

    public init(started: Date, mode: String, inputDevice: String, device: String? = nil) {
        self.started = started
        self.mode = mode
        self.inputDevice = inputDevice
        self.device = device
    }

    public static func url(for audio: URL) -> URL {
        audio.deletingPathExtension().appendingPathExtension("json")
    }

    public func save(for audio: URL) throws {
        let encoder = JSONEncoder()
        encoder.dateEncodingStrategy = .iso8601
        try encoder.encode(self).write(to: Self.url(for: audio), options: .atomic)
    }

    public static func read(for audio: URL) throws -> Self {
        try decode(Data(contentsOf: url(for: audio)))
    }

    static func decode(_ data: Data) throws -> Self {
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .iso8601
        return try decoder.decode(Self.self, from: data)
    }
}
