import Foundation
import Testing
@testable import SHAFTKit

struct CalendarTests {
    private static let listing = #"""
    {"from":"2026-12-14","to":"2026-12-27","accounts":2,
     "events":[
       {"key":"abc@google.com|","title":"Weekly sync","start":"2026-12-14T10:00:00+01:00",
        "end":"2026-12-14T10:30:00+01:00","all_day":false,"account":"work","calendar_id":"me@work.com",
        "calendar":"Work","color":"#4285f4","event_id":"abc123","location":"Room 2","people":["Ann","bob@x.com"],
        "response":"accepted","join_url":"https://meet.google.com/abc-defg-hij","recurring":true,"muted":false,
        "thread_id":"web-0123456789abcdef","meeting_id":"meeting-1"},
       {"key":"holiday|","title":"Holiday","start":"2026-12-15","end":"2026-12-16","all_day":true,"account":"home",
        "calendar_id":"home@example.com","calendar":"Home","color":"#34a853","event_id":"holiday","location":null,
        "people":[],"response":null,"join_url":null,"recurring":false,"muted":false,"thread_id":null,"meeting_id":null}],
     "proposals":[{"id":"0123456789abcdef0123456789abcdef","instance":"wisp","headline":"Create event","title":"Lunch",
        "start":"2026-12-15T12:00:00+01:00","end":"2026-12-15T13:00:00+01:00","all_day":false,"calendar":"work/Work"}],
     "problems":[{"account":"home","message":"Sign-in expired…"}]}
    """#

    @Test func aListingDecodesTimedAndAllDayEventsAndPreservesWireValues() throws {
        let listing = try SHAFTJSON.decoder().decode(CalendarListing.self, from: Data(Self.listing.utf8))
        #expect(listing.from == "2026-12-14" && listing.to == "2026-12-27" && listing.accounts == 2)
        let timed = try #require(listing.events.first)
        #expect(timed.key == "abc@google.com|" && timed.title == "Weekly sync")
        #expect(timed.start == "2026-12-14T10:00:00+01:00" && timed.end == "2026-12-14T10:30:00+01:00")
        #expect(!timed.allDay && timed.recurring && !timed.muted)
        #expect(timed.account == "work" && timed.calendarId == "me@work.com" && timed.calendar == "Work")
        #expect(timed.color == "#4285f4" && timed.eventId == "abc123")
        #expect(timed.location == "Room 2" && timed.people == ["Ann", "bob@x.com"] && timed.response == "accepted")
        #expect(timed.joinUrl?.absoluteString == "https://meet.google.com/abc-defg-hij")
        #expect(timed.threadId == "web-0123456789abcdef" && timed.meetingId == "meeting-1")
        let holiday = try #require(listing.events.last)
        #expect(holiday.allDay && holiday.start == "2026-12-15" && holiday.end == "2026-12-16")
        #expect(holiday.location == nil && holiday.response == nil && holiday.joinUrl == nil)
        #expect(holiday.threadId == nil && holiday.meetingId == nil && holiday.people.isEmpty)
        let proposal = try #require(listing.proposals.first)
        #expect(proposal.instance == "wisp" && proposal.headline == "Create event" && proposal.title == "Lunch")
        #expect(proposal.start == "2026-12-15T12:00:00+01:00" && proposal.end == "2026-12-15T13:00:00+01:00")
        #expect(!proposal.allDay && proposal.calendar == "work/Work")
        #expect(listing.problems.first?.account == "home" && listing.problems.first?.message == "Sign-in expired…")
    }

    @Test func theListingSendsOnlySuppliedBounds() async throws {
        let server = StubServer { _ in .json(200, Self.listing) }
        let client = server.client
        _ = try await client.calendar(instance: "wisp")
        _ = try await client.calendar(instance: "wisp", from: "2026-12-14")
        _ = try await client.calendar(instance: "wisp", to: "2026-12-27")
        _ = try await client.calendar(instance: "wisp", from: "2026-12-14", to: "2026-12-27")
        let requests = server.requests
        #expect(requests.map(\.method) == Array(repeating: "GET", count: 4))
        #expect(requests.map(\.path) == Array(repeating: "/app/v1/calendar/wisp", count: 4))
        #expect(requests.map { $0.query("from") } == [nil, "2026-12-14", nil, "2026-12-14"])
        #expect(requests.map { $0.query("to") } == [nil, nil, "2026-12-27", "2026-12-27"])
        #expect(requests.allSatisfy { $0.header("Authorization") == server.credential.bearer })
    }

    @Test func threadAndMutePostTheEventIdentityAndFlag() async throws {
        let server = StubServer { request in
            if request.path.hasSuffix("/thread") {
                return .json(200, #"{"thread_id":"web-0123456789abcdef","title":"Weekly sync","opened":true,"prepared":false}"#)
            }
            return .json(200, #"{"muted":true}"#)
        }
        let client = server.client
        let thread = try await client.calendarThread(instance: "wisp", account: "work", calendarID: "me@work.com",
                                                     eventID: "abc123", prepare: false)
        _ = try await client.calendarThread(instance: "wisp", account: "work", calendarID: "me@work.com",
                                            eventID: "abc123", prepare: true)
        let mute = try await client.calendarMute(instance: "wisp", account: "work", calendarID: "me@work.com",
                                                 eventID: "abc123", muted: true)
        #expect(thread.threadId == "web-0123456789abcdef" && thread.title == "Weekly sync")
        #expect(thread.opened && !thread.prepared && mute.muted)
        let requests = server.requests
        #expect(requests.map(\.method) == ["POST", "POST", "POST"])
        #expect(requests.map(\.path) == ["/app/v1/calendar/wisp/thread", "/app/v1/calendar/wisp/thread",
                                         "/app/v1/calendar/wisp/mute"])
        for request in requests {
            #expect(request.json?.count == 4)
            #expect(request.json?["account"] as? String == "work")
            #expect(request.json?["calendar_id"] as? String == "me@work.com")
            #expect(request.json?["event_id"] as? String == "abc123")
        }
        #expect(requests[0].json?["prepare"] as? Bool == false)
        #expect(requests[1].json?["prepare"] as? Bool == true)
        #expect(requests[2].json?["muted"] as? Bool == true)
    }

    @Test func aRefusalUsesTheExistingErrorEnvelope() async throws {
        let server = StubServer { _ in .json(409, #"{"error":{"code":"refused","message":"Sign-in expired."}}"#) }
        await #expect(throws: APIError.server(status: 409, error: ServerError(code: "refused", message: "Sign-in expired."))) {
            _ = try await server.client.calendarThread(instance: "wisp", account: "work", calendarID: "me@work.com",
                                                       eventID: "abc123", prepare: true)
        }
    }
}
