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
    public let color: String
    public let eventId: String
    public let location: String?
    public let people: [String]
    public let response: String?
    public let joinUrl: URL?
    public let recurring: Bool
    public var muted: Bool
    public var threadId: String?
    public let meetingId: String?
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
