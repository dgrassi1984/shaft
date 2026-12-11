import Foundation

public struct ContactTopic: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    public let name: String
    public let note: String
    public let on: Bool
    public let documents: [ContactTopicDocument]

    public var hasChangedDocuments: Bool { documents.contains { $0.state == .changed || $0.state == .missing } }
}

public enum ContactTopicDocumentState: String, Codable, Sendable {
    case current, changed, missing, unknown

    public init(from decoder: Decoder) throws {
        self = Self(rawValue: try decoder.singleValueContainer().decode(String.self)) ?? .unknown
    }
}

public struct ContactTopicDocument: Codable, Equatable, Identifiable, Sendable {
    public let path: String
    public let state: ContactTopicDocumentState
    public let sharedAt: Date
    public let follow: Bool

    public var id: String { path }
}

/// Missing fields are omitted for partial edits. An empty documents array removes every document.
public struct ContactTopicInput: Encodable, Sendable {
    public struct Document: Encodable, Equatable, Identifiable, Sendable {
        public let path: String
        public var follow: Bool
        public var id: String { path }

        public init(path: String, follow: Bool = false) {
            self.path = path
            self.follow = follow
        }
    }

    public let name: String?
    public let note: String?
    public let on: Bool?
    public let documents: [Document]?

    public init(name: String? = nil, note: String? = nil, on: Bool? = nil, documents: [Document]? = nil) {
        self.name = name
        self.note = note
        self.on = on
        self.documents = documents
    }
}

public struct ContactTopicDocumentReview: Decodable, Sendable {
    public let path: String
    public let text: String
    public let sharedAt: Date
    public let state: ContactTopicDocumentState
    public let now: String?
}

public struct ContactTrial: Codable, Sendable {
    public let topic: String?
    public let text: String?
    public let why: String?
}
