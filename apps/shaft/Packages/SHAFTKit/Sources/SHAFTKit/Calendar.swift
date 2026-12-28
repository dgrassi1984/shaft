import Foundation

public struct CalendarListing: Codable, Sendable {
    public let from: String
    public let to: String
    public let accounts: Int
    public var events: [CalendarEvent]
    public var proposals: [CalendarProposal]
    public let problems: [CalendarProblem]
}

public struct CalendarEvent: Codable, Identifiable, Sendable {
    public struct ID: Hashable, Sendable {
        let account: String
        let calendar: String
        let event: String
        let key: String
    }

    public var id: ID { ID(account: account, calendar: calendarId, event: eventId, key: key) }
    public let key: String
    public let title: String
    // All-day dates are civil dates and have an exclusive end. Timed events have RFC 3339 offsets.
    public let start: String
    public let end: String
    public let allDay: Bool
    public let account: String
    public let calendarId: String
    public let calendar: String
    public let color: String?
    public let eventId: String
    public let location: String?
    public let people: [String]
    public let response: String?
    public let joinUrl: URL?
    public let recurring: Bool
    public var muted: Bool
    public var threadId: String?
    public let meetingId: String?
    public let organizer: CalendarPerson?
    public let attendees: [CalendarGuest]?
    public let attendeeCounts: CalendarGuestCounts?
    public let attendeesHidden: Bool?
    public let rooms: [String]?
    public let meetingUrl: String?
    public let description: String?
    public let descriptionCut: Bool?
    public let eventUrl: String?
    public let attachments: [CalendarAttachment]?
}

public struct CalendarPerson: Codable, Equatable, Hashable, Sendable {
    public let name: String?
    public let email: String?
    public let me: Bool

    public init(name: String?, email: String?, me: Bool) {
        self.name = name
        self.email = email
        self.me = me
    }
}

public struct CalendarGuest: Codable, Equatable, Hashable, Sendable {
    public let name: String?
    public let email: String?
    public let response: String?
    public let organizer: Bool
    public let optional: Bool
    public let me: Bool

    public init(name: String?, email: String?, response: String?, organizer: Bool, optional: Bool, me: Bool) {
        self.name = name
        self.email = email
        self.response = response
        self.organizer = organizer
        self.optional = optional
        self.me = me
    }
}

public struct CalendarGuestCounts: Codable, Equatable, Hashable, Sendable {
    public let total: Int
    public let accepted: Int
    public let declined: Int
    public let maybe: Int
    public let notAnswered: Int

    public init(total: Int, accepted: Int, declined: Int, maybe: Int, notAnswered: Int) {
        self.total = total
        self.accepted = accepted
        self.declined = declined
        self.maybe = maybe
        self.notAnswered = notAnswered
    }
}

public struct CalendarAttachment: Codable, Equatable, Hashable, Sendable {
    public let title: String
    public let url: String

    private enum CodingKeys: String, CodingKey {
        case title, url
    }

    public init(title: String, url: String) {
        self.title = title
        self.url = url
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        title = try container.decodeIfPresent(String.self, forKey: .title) ?? ""
        url = try container.decode(String.self, forKey: .url)
    }
}

public struct CalendarProposal: Codable, Identifiable, Sendable {
    public let id: String
    public let instance: String
    public let headline: String
    public let title: String
    public let start: String
    public let end: String
    public let allDay: Bool
    public let calendar: String
}

public struct CalendarProblem: Codable, Sendable {
    public let account: String
    public let message: String
}

public struct CalendarThreadResponse: Codable, Sendable {
    public let threadId: String
    public let title: String
    public let opened: Bool
    public let prepared: Bool
}

public struct CalendarMuteResponse: Codable, Sendable {
    public let muted: Bool
}

extension APIClient {
    public func calendar(instance: String, from: String? = nil, to: String? = nil) async throws -> CalendarListing {
        let query = [("from", from), ("to", to)].compactMap { name, value in
            value.map { URLQueryItem(name: name, value: $0) }
        }
        return try await get("/app/v1/calendar/\(instance)", query: query, caching: true)
    }

    public func calendarThread(instance: String, account: String, calendarID: String, eventID: String,
                               prepare: Bool) async throws -> CalendarThreadResponse {
        struct Body: Encodable {
            let account: String
            let calendarId: String
            let eventId: String
            let prepare: Bool
        }
        return try await post("/app/v1/calendar/\(instance)/thread",
                              json: Body(account: account, calendarId: calendarID, eventId: eventID, prepare: prepare))
    }

    public func calendarMute(instance: String, account: String, calendarID: String, eventID: String,
                             muted: Bool) async throws -> CalendarMuteResponse {
        struct Body: Encodable {
            let account: String
            let calendarId: String
            let eventId: String
            let muted: Bool
        }
        return try await post("/app/v1/calendar/\(instance)/mute",
                              json: Body(account: account, calendarId: calendarID, eventId: eventID, muted: muted))
    }
}
