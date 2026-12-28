import Foundation
import Testing
@testable import SHAFTKit

struct CalendarEventDetailsTests {
    private static func decodeEvent(_ json: String) throws -> CalendarEvent {
        try SHAFTJSON.decoder().decode(CalendarEvent.self, from: Data(json.utf8))
    }

    @Test func decodesEventWithAllNewFields() throws {
        let json = #"""
        {"key":"k1","title":"Quarterly review","start":"2026-12-14T10:00:00+01:00","end":"2026-12-14T10:30:00+01:00",
         "all_day":false,"account":"work","calendar_id":"primary","calendar":"Work","color":"#4285f4","event_id":"e1",
         "location":"Room 2","people":["Ann","Ben"],"response":"accepted","join_url":null,"recurring":true,"muted":false,
         "thread_id":null,"meeting_id":null,
         "organizer":{"name":"Ann","email":"ann@example.com","me":false},
         "attendees":[
           {"name":"Ann","email":"ann@example.com","response":"accepted","organizer":true,"optional":false,"me":false},
           {"name":null,"email":"ben@example.com","response":"maybe","organizer":false,"optional":true,"me":false}],
         "attendee_counts":{"total":7,"accepted":2,"declined":1,"maybe":1,"not_answered":3},
         "attendees_hidden":true,
         "rooms":["Room 2","Annex"],
         "meeting_url":"https://meet.google.com/abc-defg-hij?authuser=0",
         "description":"Agenda at https://example.com/agenda",
         "description_cut":true,
         "event_url":"https://calendar.google.com/calendar/event?eid=e1",
         "attachments":[{"title":"Deck","url":"https://example.com/deck.pdf"}]}
        """#
        let event = try Self.decodeEvent(json)
        #expect(event.organizer == CalendarPerson(name: "Ann", email: "ann@example.com", me: false))
        #expect(event.organizer?.label == "Ann")
        #expect(event.attendees?.count == 2)
        #expect(event.attendeeCounts == CalendarGuestCounts(total: 7, accepted: 2, declined: 1, maybe: 1, notAnswered: 3))
        #expect(event.attendeesHidden == true)
        #expect(event.rooms == ["Room 2", "Annex"])
        #expect(event.meetingUrl == "https://meet.google.com/abc-defg-hij?authuser=0")
        #expect(event.description == "Agenda at https://example.com/agenda")
        #expect(event.descriptionCut == true)
        #expect(event.eventUrl == "https://calendar.google.com/calendar/event?eid=e1")
        #expect(event.attachments == [CalendarAttachment(title: "Deck", url: "https://example.com/deck.pdf")])
        #expect(event.connectURL?.absoluteString == "https://meet.google.com/abc-defg-hij?authuser=0")
        #expect(event.calendarPage?.absoluteString == "https://calendar.google.com/calendar/event?eid=e1")
        #expect(event.files.map(\.title) == ["Deck"])
        #expect(event.files.map(\.url.absoluteString) == ["https://example.com/deck.pdf"])
        #expect(event.guests.map(\.label) == ["Ann", "ben@example.com"])
        #expect(event.guests.map(\.detail) == ["ann@example.com", nil])
        #expect(event.guestTotal == 7)
        // The names stop at 20: a row counting them said "+17" for a call with 34 guests.
        #expect(event.otherGuestTotal == 7)
        #expect(event.guestSummary == "2 accepted, 1 maybe, 1 declined, 3 not answered")
    }

    @Test func decodesOldServerEventWithoutNewFieldsAndFallsBackGuests() throws {
        let json = #"""
        {"key":"old|","title":"Sync","start":"2026-12-14T10:00:00+01:00","end":"2026-12-14T10:30:00+01:00",
         "all_day":false,"account":"work","calendar_id":"primary","calendar":"Work","color":"#4285f4","event_id":"old",
         "location":null,"people":["Ann","bob@example.com"],"response":"accepted",
         "join_url":"https://meet.google.com/old-meet-url","recurring":false,"muted":false,
         "thread_id":null,"meeting_id":null}
        """#
        let event = try Self.decodeEvent(json)
        #expect(event.organizer == nil)
        #expect(event.attendees == nil)
        #expect(event.attendeeCounts == nil)
        #expect(event.attendeesHidden == nil)
        #expect(event.rooms == nil)
        #expect(event.meetingUrl == nil)
        #expect(event.description == nil)
        #expect(event.descriptionCut == nil)
        #expect(event.eventUrl == nil)
        #expect(event.attachments == nil)
        #expect(event.connectURL?.absoluteString == "https://meet.google.com/old-meet-url")
        #expect(event.calendarPage == nil)
        #expect(event.files.isEmpty)
        #expect(event.guests == [
            CalendarGuest(name: "Ann", email: nil, response: nil, organizer: false, optional: false, me: false),
            CalendarGuest(name: "bob@example.com", email: nil, response: nil, organizer: false, optional: false, me: false),
        ])
        #expect(event.guestTotal == 2)
        #expect(event.otherGuestTotal == 2)
        #expect(event.guestSummary == "")
    }

    @Test func malformedAddressesDoNotFailListingAndYieldNoLink() throws {
        let json = #"""
        {"from":"2026-12-14","to":"2026-12-15","accounts":1,
         "events":[
           {"key":"bad","title":"Broken links","start":"2026-12-14T10:00:00+01:00","end":"2026-12-14T10:30:00+01:00",
            "all_day":false,"account":"work","calendar_id":"primary","calendar":"Work","color":"#4285f4","event_id":"bad",
            "location":null,"people":[],"response":null,"join_url":null,"recurring":false,"muted":false,
            "thread_id":null,"meeting_id":null,
            "meeting_url":"not a url at all",
            "event_url":"http://calendar.google.com/event",
            "attachments":[
              {"title":"Bad","url":"not a url"},
              {"title":"Insecure","url":"http://example.com/a.pdf"},
              {"title":"Userinfo","url":"https://user@example.com/b.pdf"},
              {"title":"Good","url":"https://example.com/good.pdf"},
              {"title":null,"url":"https://docs.example.com/notes"}]}],
         "proposals":[],"problems":[]}
        """#
        let listing = try SHAFTJSON.decoder().decode(CalendarListing.self, from: Data(json.utf8))
        let event = try #require(listing.events.first)
        #expect(event.meetingUrl == "not a url at all")
        #expect(event.connectURL == nil)
        #expect(event.calendarPage == nil)
        #expect(event.files.map(\.title) == ["Good", "docs.example.com/notes"])
        #expect(event.files.map(\.url.absoluteString) == ["https://example.com/good.pdf", "https://docs.example.com/notes"])
    }

    @Test func malformedMeetingUrlFallsBackToSafeJoinUrl() throws {
        let json = #"""
        {"key":"fb","title":"Fallback","start":"2026-12-14T10:00:00+01:00","end":"2026-12-14T10:30:00+01:00",
         "all_day":false,"account":"work","calendar_id":"primary","calendar":"Work","color":"#4285f4","event_id":"fb",
         "location":null,"people":[],"response":null,"join_url":"https://meet.google.com/safe-room",
         "recurring":false,"muted":false,"thread_id":null,"meeting_id":null,
         "meeting_url":"javascript:alert(1)"}
        """#
        let event = try Self.decodeEvent(json)
        #expect(event.connectURL?.absoluteString == "https://meet.google.com/safe-room")
    }

    @Test func webLinkRejectsHttpUserinfoJavascriptAndMalformedValues() {
        #expect(CalendarLink.web(nil) == nil)
        #expect(CalendarLink.web("") == nil)
        #expect(CalendarLink.web("http://meet.google.com/abc-defg-hij") == nil)
        #expect(CalendarLink.web("https://user@meet.google.com/abc-defg-hij") == nil)
        #expect(CalendarLink.web("https://user:pass@meet.google.com/abc-defg-hij") == nil)
        #expect(CalendarLink.web("https://:pass@meet.google.com/abc-defg-hij") == nil)
        #expect(CalendarLink.web("https://@meet.google.com/abc-defg-hij") == nil)
        #expect(CalendarLink.web("javascript:alert(1)") == nil)
        #expect(CalendarLink.web("https://") == nil)
        #expect(CalendarLink.web("https:///path") == nil)
        #expect(CalendarLink.web("https://evil.com\\@meet.google.com") == nil)
        #expect(CalendarLink.web("https://meet.google.com/abc-defg-hij?authuser=0#top")?.absoluteString
                == "https://meet.google.com/abc-defg-hij?authuser=0#top")
    }

    @Test func linkTextShowsRealHostAndPathWithoutQueryOrFragment() throws {
        let meet = try #require(URL(string: "https://meet.google.com/abc-defg-hij?authuser=0#top"))
        #expect(CalendarLink.text(meet) == "meet.google.com/abc-defg-hij")

        let root = try #require(URL(string: "https://www.example.com/?a=1#frag"))
        #expect(CalendarLink.text(root) == "example.com")

        let bare = try #require(URL(string: "https://www.example.com"))
        #expect(CalendarLink.text(bare) == "example.com")

        let userinfo = try #require(URL(string: "https://fake.example@real.example.com/room?token=secret#part"))
        #expect(CalendarLink.text(userinfo) == "real.example.com/room")
    }

    @Test func guestAndPersonLabelsAndDetails() {
        let named = CalendarGuest(name: "Ann", email: "ann@example.com", response: "accepted",
                                  organizer: true, optional: false, me: false)
        #expect(named.label == "Ann" && named.detail == "ann@example.com")

        let sameAsEmail = CalendarGuest(name: "Ann@example.com", email: "ann@example.com", response: "accepted",
                                        organizer: false, optional: false, me: false)
        #expect(sameAsEmail.label == "Ann@example.com" && sameAsEmail.detail == nil)

        let emailOnly = CalendarGuest(name: nil, email: "bob@example.com", response: nil,
                                      organizer: false, optional: false, me: false)
        #expect(emailOnly.label == "bob@example.com" && emailOnly.detail == nil)

        let unknown = CalendarGuest(name: nil, email: nil, response: nil,
                                    organizer: false, optional: false, me: false)
        #expect(unknown.label == "Unknown guest" && unknown.detail == nil)

        #expect(CalendarPerson(name: "Ann", email: "ann@example.com", me: false).label == "Ann")
        #expect(CalendarPerson(name: nil, email: "ann@example.com", me: false).label == "ann@example.com")
        #expect(CalendarPerson(name: nil, email: nil, me: true).label == "Unknown guest")
    }

    @Test func guestSummaryIncludesOnlyNonzeroPartsInOrder() throws {
        func summary(_ counts: String) throws -> String {
            let json = #"""
            {"key":"s","title":"T","start":"2026-12-14T10:00:00+01:00","end":"2026-12-14T10:30:00+01:00",
             "all_day":false,"account":"work","calendar_id":"primary","calendar":"Work","color":"#4285f4","event_id":"s",
             "location":null,"people":[],"response":null,"join_url":null,"recurring":false,"muted":false,
             "thread_id":null,"meeting_id":null,"attendee_counts":\#(counts)}
            """#
            return try Self.decodeEvent(json).guestSummary
        }

        #expect(try summary(#"{"total":7,"accepted":2,"declined":1,"maybe":1,"not_answered":3}"#)
                == "2 accepted, 1 maybe, 1 declined, 3 not answered")
        #expect(try summary(#"{"total":3,"accepted":2,"declined":1,"maybe":0,"not_answered":0}"#)
                == "2 accepted, 1 declined")
        #expect(try summary(#"{"total":0,"accepted":0,"declined":0,"maybe":0,"not_answered":0}"#) == "")
        #expect(try summary("null") == "")
    }

    @Test func demoCalendarAnswerDecodesWithNewDetails() async throws {
        let demo = DemoServer.start(replyNow: { Date() })
        defer { DemoServer.finish(demo.id) }
        let client = APIClient(credential: .init(baseURL: DemoServer.baseURL, device: "example", secret: "example",
                                                 name: "example", login: "example@example.com"), session: demo.session)
        let listing = try await client.calendar(instance: "wisp")

        let review = try #require(listing.events.first { !$0.allDay })
        #expect(review.organizer == CalendarPerson(name: "Ann", email: "ann@example.com", me: false))
        #expect(review.guests.count == 5)
        #expect(review.guests.contains { $0.me })
        #expect(review.people == ["Ann", "Ben", "Cara", "Dan"])
        #expect(review.joinUrl == nil)
        #expect(review.connectURL?.absoluteString == "https://meet.google.com/abc-defg-hij")
        #expect(review.guestTotal == 5)
        #expect(review.otherGuestTotal == 4)
        #expect(review.guestSummary == "2 accepted, 1 maybe, 1 declined, 1 not answered")
        #expect(review.description?.contains("https://example.com") == true)
        #expect(review.descriptionCut == false)
        #expect(review.files.count == 1)

        let retreat = try #require(listing.events.first { $0.allDay })
        #expect(retreat.organizer == nil)
        #expect(retreat.guests.isEmpty)
        #expect(retreat.people.isEmpty)
        #expect(retreat.guestTotal == 0)
        #expect(retreat.guestSummary == "")
        #expect(retreat.rooms == [])
        #expect(retreat.attendeesHidden == false)
        #expect(retreat.connectURL == nil)
        #expect(retreat.description == nil)
        #expect(retreat.descriptionCut == false)
        #expect(retreat.calendarPage == nil)
        #expect(retreat.files.isEmpty)
    }

    @Test func anAddressWhoseUserNamePosesAsItsHostStaysText() {
        let text = "https://meet.google.com@example.org/room or https://example.com/a"
        let links = TextLinks.attributed(text, allowed: CalendarLink.opens).runs.compactMap(\.link)
        #expect(links.map(\.absoluteString) == ["https://example.com/a"])
    }

    @Test func aRoomIsLeftOutOnlyWhenTheLocationNamesIt() throws {
        func rooms(_ location: String) throws -> [String] {
            try Self.decodeEvent(#"""
            {"key":"k","title":"T","start":"2026-12-14","end":"2026-12-15","all_day":true,"account":"a","calendar_id":"c",
             "calendar":"C","color":null,"event_id":"e","location":"\#(location)","people":[],"response":null,
             "join_url":null,"recurring":false,"muted":false,"thread_id":null,"meeting_id":null,"rooms":["Room 1"]}
            """#).otherRooms
        }
        #expect(try rooms("Room 12") == ["Room 1"])
        #expect(try rooms("HQ, Room 1").isEmpty)
        #expect(try rooms("Room 1").isEmpty)
    }
}
