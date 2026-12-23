import Foundation

public struct Meeting: Decodable, Sendable, Equatable, Identifiable {
    public let id: String
    public let title: String
    public let created: Date
    public let started: Date
    public let ended: Date?
    public let audioDeleted: Date?
    public let mode: String
    public let device: String
    public let account: String?
    public let accountSuggestion: AccountSuggestion?
    public let state: String
    public let progress: Progress?
    public let error: String?
    public let size: Int?
    public let expectedSize: Int?
    public let sha256: String?
    public let ext: String
    public let channels: MeetingJSONValue?
    public let chunkSize: Int
    public let chunksReceived: [Int]
    public let processedWith: MeetingTranscript.Processing?
    public let workerCrashes: Int?
    /// What the recording device could not keep, though the meeting transcribed (`warnings`, server 2026-11-27).
    public let warnings: [String]?
    /// Names and terms for this meeting's transcription (`vocabulary`), used at its next processing.
    public let vocabulary: String?
    /// The people besides the operator the operator gave for this meeting (`others`): caps the speakers found.
    public let others: Int?
    public let hasTranscript: Bool?
    public let unnamedSpeakers: Int?
    public let namesLeft: Bool?
    public let readyAt: Date?
    public let transcript: MeetingTranscript?

    /// The sidebar's "to file" count predicate. Keep in step with counts() in supervisor/meetings.py.
    public var needsAccount: Bool { state == "ready" && account == nil }

    public var uploadFraction: Double? {
        guard state == "uploading", let expectedSize, expectedSize > 0, chunkSize > 0 else { return nil }
        let chunkCount = (expectedSize - 1) / chunkSize + 1
        let receivedBytes = Set(chunksReceived).reduce(into: 0) { bytes, index in
            guard index >= 0, index < chunkCount else { return }
            bytes += min(chunkSize, expectedSize - index * chunkSize)
        }
        return min(1, max(0, Double(receivedBytes) / Double(expectedSize)))
    }

    public struct Progress: Decodable, Sendable, Equatable {
        public let stage: String
        public let fraction: Double
        public let etaSeconds: Int?
        public let updated: Date?
    }

    public struct AccountSuggestion: Decodable, Sendable, Equatable {
        public let account: String
        public let people: [Person]
        public let share: Double

        public struct Person: Decodable, Sendable, Equatable {
            public let name: String
            public let meetings: Int
        }
    }

    public func chatReference(timeZone: TimeZone = .current) -> String? {
        guard account != nil else { return nil }
        let date = DateFormatter()
        date.locale = Locale(identifier: "en_US_POSIX")
        date.timeZone = timeZone
        date.dateFormat = "d MMM yyyy HH:mm"
        let name = String(reflecting: title.isEmpty ? "Untitled meeting" : title)
        return "Meeting \(name) (\(id)), \(date.string(from: started)) — read it with meeting_read(\"\(id)\")"
    }
}

public struct MeetingCreate: Encodable, Sendable, Equatable {
    public var title: String?
    public var mode: String
    public var started: Date
    public var ended: Date?
    public var device: String
    public var ext: String
    public var sidecar: [String: MeetingJSONValue]?
    public var account: String?
    public var expectedSize: Int?
    var clientId: UUID?

    public init(title: String? = nil, mode: String, started: Date, ended: Date? = nil,
                device: String, ext: String, sidecar: [String: MeetingJSONValue]? = nil, account: String? = nil) {
        self.title = title
        self.mode = mode
        self.started = started
        self.ended = ended
        self.device = device
        self.ext = ext
        self.sidecar = sidecar
        self.account = account
    }
}

public struct MeetingCreated: Decodable, Sendable, Equatable {
    public let id: String
    public let chunkSize: Int
    public let received: [Int]
}

public struct UploadStatus: Decodable, Sendable, Equatable {
    public let chunkSize: Int
    public let received: [Int]
}

public struct FinishRequest: Encodable, Sendable, Equatable {
    public let size: Int
    public let sha256: String
    public let chunks: Int

    public init(size: Int, sha256: String, chunks: Int) {
        self.size = size
        self.sha256 = sha256
        self.chunks = chunks
    }
}

public struct MeetingTranscript: Decodable, Sendable, Equatable {
    public let meeting: String
    public let segments: [Segment]
    public let gaps: MeetingJSONValue?
    public let recordingGaps: [Gap]
    public let speakers: [String: Speaker]
    public let processedWith: Processing?
    public let page: Int
    public let totalSegments: Int
    /// The calendar event's invitees, first suggestions for naming its unknown speakers.
    public let attendees: [String]

    private enum CodingKeys: String, CodingKey {
        case meeting, segments, gaps, speakers, processedWith, page, totalSegments, attendees
    }

    public init(from decoder: any Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        meeting = try values.decode(String.self, forKey: .meeting)
        segments = try values.decode([Segment].self, forKey: .segments)
        gaps = try values.decodeIfPresent(MeetingJSONValue.self, forKey: .gaps)
        recordingGaps = try values.decodeIfPresent([Gap].self, forKey: .gaps) ?? []
        speakers = try values.decode([String: Speaker].self, forKey: .speakers)
        processedWith = try values.decodeIfPresent(Processing.self, forKey: .processedWith)
        page = try values.decode(Int.self, forKey: .page)
        totalSegments = try values.decode(Int.self, forKey: .totalSegments)
        attendees = try values.decodeIfPresent([String].self, forKey: .attendees) ?? []
    }

    public struct Gap: Decodable, Sendable, Equatable {
        public let start: Double
        public let end: Double
        public let reason: String
        /// How long it lasted on the clock (`wall_seconds`, iPhone interruptions): the audio skips it, so `end` may
        /// equal `start`.
        public let wallSeconds: Double?

        public init(start: Double, end: Double, reason: String, wallSeconds: Double? = nil) {
            self.start = start
            self.end = end
            self.reason = reason
            self.wallSeconds = wallSeconds
        }
    }

    public struct Segment: Decodable, Sendable, Equatable {
        public let start: Double
        public let end: Double
        public let channel: Int
        public let speaker: String
        public let lang: String?
        public let text: String
        public let words: [Word]?

        public init(start: Double, end: Double, channel: Int, speaker: String, lang: String? = nil, text: String, words: [Word]? = nil) {
            self.start = start
            self.end = end
            self.channel = channel
            self.speaker = speaker
            self.lang = lang
            self.text = text
            self.words = words
        }
    }

    public struct Word: Decodable, Sendable, Equatable {
        public let w: String
        public let start: Double
        public let end: Double

        public init(w: String, start: Double, end: Double) {
            self.w = w
            self.start = start
            self.end = end
        }
    }

    public struct Speaker: Decodable, Sendable, Equatable {
        public let channel: Int
        public let seconds: Double
        public let person: String?
        public let name: String?
        public let clips: [[Double]]?

        public init(channel: Int, seconds: Double, person: String? = nil, name: String? = nil, clips: [[Double]]? = nil) {
            self.channel = channel
            self.seconds = seconds
            self.person = person
            self.name = name
            self.clips = clips
        }
    }

    public struct Processing: Decodable, Sendable, Equatable {
        public let diarisation: String?
        public let asr: String?
        public let versions: [String: String]?
    }
}

public struct SpeakerPerson: Decodable, Sendable, Equatable, Identifiable {
    public let id: String
    public let name: String
    public let created: Date
    /// Only the gallery list includes the voiceprint count.
    public let count: Int?
}

/// A name an instance proposed for a meeting speaker (`GET /meetings/proposals`): only the operator's confirmation
/// enrols the voice.
public struct MeetingSpeakerProposal: Decodable, Sendable, Equatable, Identifiable {
    public let id: String
    public let instance: String
    public let meeting: String
    public let speaker: String
    public let name: String
    public let why: String
    public let state: String

    public init(id: String, instance: String, meeting: String, speaker: String, name: String, why: String,
                state: String = "pending") {
        self.id = id
        self.instance = instance
        self.meeting = meeting
        self.speaker = speaker
        self.name = name
        self.why = why
        self.state = state
    }
}

public struct MeetingSpeakerUpdate: Decodable, Sendable, Equatable {
    public let label: String
    public let speaker: MeetingTranscript.Speaker

    private enum CodingKeys: String, CodingKey { case label }

    public init(from decoder: any Decoder) throws {
        label = try decoder.container(keyedBy: CodingKeys.self).decode(String.self, forKey: .label)
        speaker = try MeetingTranscript.Speaker(from: decoder)
    }
}

/// Recorder metadata can contain arbitrary JSON, including keys that must keep their original spelling.
public enum MeetingJSONValue: Codable, Sendable, Equatable {
    case null
    case bool(Bool)
    case integer(Int64)
    case number(Double)
    case string(String)
    case array([MeetingJSONValue])
    case object([String: MeetingJSONValue])

    public init(from decoder: any Decoder) throws {
        let value = try decoder.singleValueContainer()
        if value.decodeNil() { self = .null }
        else if let bool = try? value.decode(Bool.self) { self = .bool(bool) }
        else if let integer = try? value.decode(Int64.self) { self = .integer(integer) }
        else if let number = try? value.decode(Double.self) { self = .number(number) }
        else if let string = try? value.decode(String.self) { self = .string(string) }
        else if let array = try? value.decode([Self].self) { self = .array(array) }
        else { self = .object(try value.decode([String: Self].self)) }
    }

    public func encode(to encoder: any Encoder) throws {
        var value = encoder.singleValueContainer()
        switch self {
        case .null: try value.encodeNil()
        case .bool(let bool): try value.encode(bool)
        case .integer(let integer): try value.encode(integer)
        case .number(let number): try value.encode(number)
        case .string(let string): try value.encode(string)
        case .array(let array): try value.encode(array)
        case .object(let object): try value.encode(object)
        }
    }
}

/// The sidebar's Meetings marks, from the chat list (§3): meetings waiting for or in transcription,
/// meetings to file, and meetings waiting for the operator (nil from an older server).
public struct MeetingCounts: Codable, Sendable, Equatable {
    public var processing: Int
    public var unfiled: Int

    public var waiting: Int?

    public init(processing: Int, unfiled: Int) {
        self.init(processing: processing, unfiled: unfiled, waiting: nil)
    }

    public init(processing: Int, unfiled: Int, waiting: Int?) {
        self.processing = processing
        self.unfiled = unfiled
        self.waiting = waiting
    }
}
