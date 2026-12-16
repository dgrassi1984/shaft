import Foundation

public enum ContactLevel: String, Codable, Sendable {
    case approve, free, unknown

    public init(from decoder: Decoder) throws {
        self = Self(rawValue: try decoder.singleValueContainer().decode(String.self)) ?? .unknown
    }
}

public struct ContactMessagesResponse: Codable, Sendable {
    public let contact: Contact
    public let messages: [ContactMessage]
    public let more: Bool
    public let limits: ContactMessageLimits
}

public struct ContactMessageLimits: Codable, Sendable {
    public let day: String
    public let incoming: Int
    public let outgoing: Int
    public let perDay: Int
    public let auto: Int
    public let autoRun: Int

    private enum CodingKeys: String, CodingKey {
        case day, perDay, auto, autoRun
        case incoming = "in"
        case outgoing = "out"
    }
}

public struct ContactMessage: Codable, Sendable, Identifiable {
    public enum Sender: String, Codable, Sendable {
        case them, `operator`, instance, reader, unknown

        public init(from decoder: Decoder) throws {
            self = Self(rawValue: try decoder.singleValueContainer().decode(String.self)) ?? .unknown
        }
    }

    public enum State: String, Codable, Sendable {
        case new, drafted, held, answered, dismissed, unreadable, delivered
        case checking, waiting, sending, sent, received, unconfirmed, rejected, failed, unknown

        public init(from decoder: Decoder) throws {
            self = Self(rawValue: try decoder.singleValueContainer().decode(String.self)) ?? .unknown
        }
    }

    public enum Action: String, Sendable {
        case reject, dismiss
    }

    public let id: String
    public let at: Date
    public let from: Sender
    public let text: String?
    public let state: State
    public let why: String?
    public let replyTo: String?
    public let topic: String?
    public let passed: Bool
}

extension APIClient {
    public func contactMessages(_ id: String, before: String? = nil, etag: String? = nil)
        async throws -> Conditional<ContactMessagesResponse> {
        let query = before.map { [URLQueryItem(name: "before", value: $0)] } ?? []
        return try await conditionalGet("/app/v1/contacts/\(id)/messages", etag: etag, query: query)
    }

    public func sendContactMessage(_ id: String, text: String, replyTo: String?, key: String)
        async throws -> ContactMessagesResponse {
        var body = ["text": text, "key": key]
        body["reply_to"] = replyTo
        return try await post("/app/v1/contacts/\(id)/send", json: body)
    }

    public func approveContactDraft(_ id: String, message: String, text: String) async throws -> ContactMessagesResponse {
        try await post("/app/v1/contacts/\(id)/messages/\(message)/approve", json: ["text": text])
    }

    public func actOnContactMessage(_ id: String, message: String, action: ContactMessage.Action)
        async throws -> ContactMessagesResponse {
        let path = "/app/v1/contacts/\(id)/messages/\(message)/\(action.rawValue)"
        let (data, _) = try await send(makeRequest("POST", path), path: path)
        return try Self.decode(data, path: path)
    }

    public func setContactLevel(_ id: String, level: ContactLevel) async throws -> ContactsResponse {
        try await post("/app/v1/contacts/\(id)/edit", json: ["level": level.rawValue])
    }
}
