import Foundation

/// The list and the flattened responses to Contacts actions (app API §25).
public struct ContactsResponse: Codable, Equatable, Sendable {
    public let ready: Bool
    public let settingUp: Bool
    public let problem: String?
    public let canInvite: Bool
    public let mailbox: String?
    public let stopped: Bool
    public let contacts: [Contact]
    public let contact: Contact?
    public let invitation: ContactInvitationPreview?
}

public struct Contact: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    public let name: String
    public let person: String
    public let instance: String
    public let topics: [ContactTopic]
    public let side: String
    public let state: ContactState
    public let code: String?
    public let invite: String?
    public let expiresAt: Date?
    public let mailbox: String
    public let reason: ContactEndReason?
    public let createdAt: Date
    public let level: ContactLevel?
    public let waiting: Int?
    public let lastAt: Date?
    public let never: String

    private enum CodingKeys: String, CodingKey {
        case id, name, person, instance, topics, side, state, code, invite, expiresAt, mailbox, reason, createdAt
        case level, waiting, lastAt, never
    }

    public init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        id = try fields.decode(String.self, forKey: .id)
        name = try fields.decode(String.self, forKey: .name)
        person = try fields.decodeIfPresent(String.self, forKey: .person) ?? name
        instance = try fields.decode(String.self, forKey: .instance)
        topics = try fields.decode([ContactTopic].self, forKey: .topics)
        side = try fields.decode(String.self, forKey: .side)
        state = try fields.decode(ContactState.self, forKey: .state)
        code = try fields.decodeIfPresent(String.self, forKey: .code)
        invite = try fields.decodeIfPresent(String.self, forKey: .invite)
        expiresAt = try fields.decodeIfPresent(Date.self, forKey: .expiresAt)
        mailbox = try fields.decode(String.self, forKey: .mailbox)
        reason = try fields.decodeIfPresent(ContactEndReason.self, forKey: .reason)
        createdAt = try fields.decode(Date.self, forKey: .createdAt)
        level = try fields.decodeIfPresent(ContactLevel.self, forKey: .level)
        waiting = try fields.decodeIfPresent(Int.self, forKey: .waiting)
        lastAt = try fields.decodeIfPresent(Date.self, forKey: .lastAt)
        never = try fields.decodeIfPresent(String.self, forKey: .never) ?? ""
    }
}

public enum ContactState: String, Codable, Sendable {
    case invited, joining, compare, waiting, active, blocked, ended, unknown

    public init(from decoder: Decoder) throws {
        self = Self(rawValue: try decoder.singleValueContainer().decode(String.self)) ?? .unknown
    }

    /// Whether the operator can invite this contact again (an ended pairing or connection).
    public var canInviteAgain: Bool { self == .ended }

    public var isPairing: Bool {
        switch self {
        case .invited, .joining, .compare, .waiting: true
        default: false
        }
    }
}

public enum ContactEndReason: String, Codable, Sendable {
    case expired, used, declined, changed, restored, removed, lost, unknown

    public init(from decoder: Decoder) throws {
        self = Self(rawValue: try decoder.singleValueContainer().decode(String.self)) ?? .unknown
    }
}

public struct ContactInvitationPreview: Codable, Equatable, Sendable {
    public let from: String?
    public let mailbox: String
}

/// This checks only the URL shape. The paired server interprets the opaque fragment.
public struct ContactInvitationLink: Hashable, Sendable {
    public let text: String

    public init?(_ pasted: String) {
        let text = pasted.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.contains(where: \.isWhitespace),
              let parts = URLComponents(string: text),
              parts.percentEncodedFragment?.isEmpty == false,
              let host = parts.host, !host.isEmpty,
              parts.user == nil, parts.password == nil, parts.query == nil else { return nil }
        switch parts.scheme?.lowercased() {
        case "https" where parts.percentEncodedPath == "/i": break
        case "shaft" where host.lowercased() == "invite" && parts.path.isEmpty && parts.port == nil: break
        default: return nil
        }
        self.text = text
    }
}

extension APIClient {
    public func contacts(etag: String? = nil) async throws -> Conditional<ContactsResponse> {
        try await conditionalGet("/app/v1/contacts", etag: etag)
    }

    public func setupContacts() async throws -> ContactsResponse {
        try await contactAction("setup")
    }

    public func inviteContact(name: String, instance: String, topics: [ContactTopicInput]? = nil, from: String?)
        async throws -> ContactsResponse {
        try await inviteContact(name: name, instance: instance, topics: topics, from: from, person: nil)
    }

    public func inviteContact(name: String, instance: String, topics: [ContactTopicInput]? = nil, from: String?,
                              person: String?) async throws -> ContactsResponse {
        try await post("/app/v1/contacts/invite",
                       json: ContactInvitationBody(name: name, instance: instance, topics: topics, from: from,
                                                   person: person))
    }

    public func openContactInvitation(_ link: ContactInvitationLink) async throws -> ContactsResponse {
        try await post("/app/v1/contacts/open", json: ["link": link.text])
    }

    public func acceptContact(_ link: ContactInvitationLink, name: String, instance: String,
                              topics: [ContactTopicInput]? = nil) async throws -> ContactsResponse {
        try await acceptContact(link, name: name, instance: instance, topics: topics, person: nil)
    }

    public func acceptContact(_ link: ContactInvitationLink, name: String, instance: String,
                              topics: [ContactTopicInput]? = nil, person: String?) async throws -> ContactsResponse {
        try await post("/app/v1/contacts/accept",
                       json: ContactInvitationBody(name: name, instance: instance, topics: topics, link: link.text,
                                                   person: person))
    }

    public func stopContacts(_ stopped: Bool) async throws -> ContactsResponse {
        try await post("/app/v1/contacts/stop", json: ["stopped": stopped])
    }

    public func confirmContact(_ id: String, same: Bool) async throws -> ContactsResponse {
        try await post("/app/v1/contacts/\(id)/confirm", json: ["same": same])
    }

    public func editContact(_ id: String, name: String, instance: String) async throws -> ContactsResponse {
        try await editContact(id, name: name, instance: instance, person: nil)
    }

    public func editContact(_ id: String, name: String, instance: String, person: String?)
        async throws -> ContactsResponse {
        var body = ["name": name, "instance": instance]
        body["person"] = person
        return try await post("/app/v1/contacts/\(id)/edit", json: body)
    }

    public func editContact(_ id: String, never: String) async throws -> ContactsResponse {
        try await post("/app/v1/contacts/\(id)/edit", json: ["never": never])
    }

    public func blockContact(_ id: String) async throws -> ContactsResponse {
        try await contactAction("\(id)/block")
    }

    public func unblockContact(_ id: String) async throws -> ContactsResponse {
        try await contactAction("\(id)/unblock")
    }

    public func removeContact(_ id: String) async throws -> ContactsResponse {
        try await contactAction("\(id)/remove")
    }

    /// A new invitation for an ended contact, with its name, instance and topics; the ended one is removed (§25).
    public func reinviteContact(_ id: String, from: String? = nil) async throws -> ContactsResponse {
        if let from { return try await post("/app/v1/contacts/\(id)/reinvite", json: ["from": from]) }
        return try await contactAction("\(id)/reinvite")
    }

    public func addContactTopic(_ id: String, topic: ContactTopicInput) async throws -> ContactsResponse {
        try await post("/app/v1/contacts/\(id)/topics", json: topic)
    }

    public func editContactTopic(_ id: String, topic: String, changes: ContactTopicInput) async throws -> ContactsResponse {
        try await post("/app/v1/contacts/\(id)/topics/\(topic)", json: changes)
    }

    public func removeContactTopic(_ id: String, topic: String) async throws -> ContactsResponse {
        try await contactAction("\(id)/topics/\(topic)/remove")
    }

    public func shareContactTopicDocument(_ id: String, topic: String, path: String, sha: String)
        async throws -> ContactsResponse {
        try await post("/app/v1/contacts/\(id)/topics/\(topic)/share", json: ["path": path, "sha": sha])
    }

    public func contactTopicDocument(_ id: String, topic: String, path: String) async throws -> ContactTopicDocumentReview {
        try await get("/app/v1/contacts/\(id)/topics/\(topic)/document",
                      query: [URLQueryItem(name: "path", value: path)])
    }

    private func contactAction(_ action: String) async throws -> ContactsResponse {
        let path = "/app/v1/contacts/\(action)"
        let (data, _) = try await send(makeRequest("POST", path), path: path)
        return try Self.decode(data, path: path)
    }
}

private struct ContactInvitationBody: Encodable {
    let name: String
    let instance: String
    let topics: [ContactTopicInput]?
    var from: String?
    var link: String?
    var person: String?
}
