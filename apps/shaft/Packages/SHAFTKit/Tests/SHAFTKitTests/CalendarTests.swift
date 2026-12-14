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

    private static func fixedCalendar(firstWeekday: Int) -> Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(secondsFromGMT: 3600)!
        calendar.firstWeekday = firstWeekday
        return calendar
    }

    private static func day(_ year: Int, _ month: Int, _ day: Int, calendar: Calendar) -> Date {
        calendar.date(from: DateComponents(year: year, month: month, day: day))!
    }

    @Test func weekDaysFollowCalendarFirstWeekday() {
        let mondayFirst = Self.fixedCalendar(firstWeekday: 2)
        let wed = Self.day(2026, 12, 16, calendar: mondayFirst)
        let sun = Self.day(2026, 12, 20, calendar: mondayFirst)
        let expectedMonWeek = (14...20).map { Self.day(2026, 12, $0, calendar: mondayFirst) }
        #expect(CalendarWeekLayout.weekDays(containing: wed, calendar: mondayFirst) == expectedMonWeek)
        #expect(CalendarWeekLayout.weekDays(containing: sun, calendar: mondayFirst) == expectedMonWeek)

        let sundayFirst = Self.fixedCalendar(firstWeekday: 1)
        let expectedSunWeek = (13...19).map { Self.day(2026, 12, $0, calendar: sundayFirst) }
        #expect(CalendarWeekLayout.weekDays(containing: Self.day(2026, 12, 16, calendar: sundayFirst),
                                            calendar: sundayFirst) == expectedSunWeek)
    }

    @Test func minuteToYAndBlockFrameClampWithinTheDay() {
        #expect(CalendarWeekLayout.minuteToY(0, hourHeight: 48) == 0)
        #expect(CalendarWeekLayout.minuteToY(480, hourHeight: 48) == 384)
        #expect(CalendarWeekLayout.minuteToY(1440, hourHeight: 48) == 1152)
        #expect(CalendarWeekLayout.minuteToY(-30, hourHeight: 48) == 0)
        #expect(CalendarWeekLayout.minuteToY(1500, hourHeight: 48) == 1152)

        #expect(CalendarWeekLayout.blockFrame(startMinute: 600, endMinute: 660, hourHeight: 48)
                == CalendarWeekLayout.BlockFrame(y: 480, height: 48))
        #expect(CalendarWeekLayout.blockFrame(startMinute: 600, endMinute: 615, hourHeight: 48, minimumHeight: 20)
                == CalendarWeekLayout.BlockFrame(y: 480, height: 20))
        #expect(CalendarWeekLayout.blockFrame(startMinute: 1435, endMinute: 1440, hourHeight: 48, minimumHeight: 20)
                == CalendarWeekLayout.BlockFrame(y: 1132, height: 20))
    }

    @Test func initialScrollHourUsesNowOnTodayWeekAndEightOtherwise() {
        let calendar = Self.fixedCalendar(firstWeekday: 2)
        let week = CalendarWeekLayout.weekDays(containing: Self.day(2026, 12, 16, calendar: calendar), calendar: calendar)
        let afternoon = calendar.date(from: DateComponents(year: 2026, month: 12, day: 16, hour: 15, minute: 30))!
        let midnight = calendar.date(from: DateComponents(year: 2026, month: 12, day: 14, hour: 0, minute: 15))!
        let nextWeek = calendar.date(from: DateComponents(year: 2026, month: 12, day: 22, hour: 15, minute: 0))!

        #expect(CalendarWeekLayout.initialScrollHour(days: week, now: afternoon, calendar: calendar) == 14)
        #expect(CalendarWeekLayout.initialScrollHour(days: week, now: midnight, calendar: calendar) == 0)
        #expect(CalendarWeekLayout.initialScrollHour(days: week, now: nextWeek, calendar: calendar) == 8)
    }

    @Test func overlapColumnsSplitOnlyOverlappingClustersAndReuseFreedColumns() {
        let spans = [
            CalendarWeekLayout.TimedSpan(item: "A", startMinute: 540, endMinute: 630),
            CalendarWeekLayout.TimedSpan(item: "B", startMinute: 600, endMinute: 660),
            CalendarWeekLayout.TimedSpan(item: "C", startMinute: 630, endMinute: 690),
            CalendarWeekLayout.TimedSpan(item: "D", startMinute: 840, endMinute: 900),
            CalendarWeekLayout.TimedSpan(item: "E", startMinute: 900, endMinute: 960),
        ]
        let placed = Dictionary(uniqueKeysWithValues: CalendarWeekLayout.assignOverlapColumns(spans).map { ($0.item, $0) })

        #expect(placed["A"]?.column == 0 && placed["A"]?.columnCount == 2)
        #expect(placed["B"]?.column == 1 && placed["B"]?.columnCount == 2)
        #expect(placed["C"]?.column == 0 && placed["C"]?.columnCount == 2)
        // Back-to-back D and E do not overlap.
        #expect(placed["D"]?.column == 0 && placed["D"]?.columnCount == 1)
        #expect(placed["E"]?.column == 0 && placed["E"]?.columnCount == 1)
    }

    @Test func allDaySpansClipToTheWeekAndPackRows() {
        let calendar = Self.fixedCalendar(firstWeekday: 2)
        let week = CalendarWeekLayout.weekDays(containing: Self.day(2026, 12, 16, calendar: calendar), calendar: calendar)
        let inputs = [
            CalendarWeekLayout.AllDayInput(item: "before-only",
                                           start: Self.day(2026, 12, 10, calendar: calendar),
                                           end: Self.day(2026, 12, 14, calendar: calendar)),
            CalendarWeekLayout.AllDayInput(item: "clipped-left",
                                           start: Self.day(2026, 12, 12, calendar: calendar),
                                           end: Self.day(2026, 12, 17, calendar: calendar)),
            CalendarWeekLayout.AllDayInput(item: "tuesday",
                                           start: Self.day(2026, 12, 15, calendar: calendar),
                                           end: Self.day(2026, 12, 16, calendar: calendar)),
            CalendarWeekLayout.AllDayInput(item: "clipped-right",
                                           start: Self.day(2026, 12, 18, calendar: calendar),
                                           end: Self.day(2026, 12, 23, calendar: calendar)),
        ]
        let placed = Dictionary(uniqueKeysWithValues: CalendarWeekLayout.layoutAllDay(inputs, days: week, calendar: calendar)
            .map { ($0.item, $0) })

        #expect(placed["before-only"] == nil)
        #expect(placed["clipped-left"] == CalendarWeekLayout.PlacedAllDayItem(
            item: "clipped-left", startColumn: 0, span: 3, row: 0, startsBeforeWeek: true, endsAfterWeek: false))
        #expect(placed["clipped-right"] == CalendarWeekLayout.PlacedAllDayItem(
            item: "clipped-right", startColumn: 4, span: 3, row: 0, startsBeforeWeek: false, endsAfterWeek: true))
        #expect(placed["tuesday"] == CalendarWeekLayout.PlacedAllDayItem(
            item: "tuesday", startColumn: 1, span: 1, row: 1, startsBeforeWeek: false, endsAfterWeek: false))
    }

    @Test func buildPlacesListingEventsProposalsAndOvernightSpans() throws {
        let json = #"""
        {"from":"2026-12-14","to":"2026-12-20","accounts":1,
         "events":[
           {"key":"e1","title":"Standup","start":"2026-12-15T12:00:00+01:00","end":"2026-12-15T12:30:00+01:00",
            "all_day":false,"account":"work","calendar_id":"c1","calendar":"Work","color":"#4285f4","event_id":"e1",
            "location":null,"people":[],"response":"accepted","join_url":null,"recurring":false,"muted":false,
            "thread_id":null,"meeting_id":null},
           {"key":"e2","title":"Deploy","start":"2026-12-14T23:00:00+01:00","end":"2026-12-15T01:00:00+01:00",
            "all_day":false,"account":"work","calendar_id":"c1","calendar":"Work","color":"#4285f4","event_id":"e2",
            "location":null,"people":[],"response":null,"join_url":null,"recurring":false,"muted":false,
            "thread_id":null,"meeting_id":null},
           {"key":"e3","title":"Offsite","start":"2026-12-15","end":"2026-12-17",
            "all_day":true,"account":"work","calendar_id":"c1","calendar":"Work","color":"#34a853","event_id":"e3",
            "location":null,"people":[],"response":null,"join_url":null,"recurring":false,"muted":false,
            "thread_id":null,"meeting_id":null}],
         "proposals":[
           {"id":"p1","instance":"wisp","headline":"Create event","title":"Lunch",
            "start":"2026-12-15T12:00:00+01:00","end":"2026-12-15T13:00:00+01:00","all_day":false,"calendar":"work/Work"}],
         "problems":[]}
        """#
        let listing = try SHAFTJSON.decoder().decode(CalendarListing.self, from: Data(json.utf8))
        let calendar = Self.fixedCalendar(firstWeekday: 2)
        let week = CalendarWeekLayout.weekDays(containing: Self.day(2026, 12, 16, calendar: calendar), calendar: calendar)
        let grid = CalendarWeekLayout.build(listing: listing, days: week, calendar: calendar)

        #expect(grid.days.count == 7)
        #expect(grid.allDay.count == 1)
        #expect(grid.allDay[0].startColumn == 1 && grid.allDay[0].span == 2 && grid.allDay[0].row == 0)

        // Monday (index 0) gets 23:00–24:00 of overnight Deploy.
        #expect(grid.timedByDay[0].count == 1)
        #expect(grid.timedByDay[0][0].startMinute == 1380 && grid.timedByDay[0][0].endMinute == 1440)

        // Tuesday (index 1) gets 00:00–01:00 Deploy (col 0/1) plus overlapping Standup + Lunch proposal (2 columns).
        let tuesday = grid.timedByDay[1]
        #expect(tuesday.count == 3)
        let deployTue = try #require(tuesday.first { $0.item.title == "Deploy" })
        #expect(deployTue.startMinute == 0 && deployTue.endMinute == 60 && deployTue.columnCount == 1)
        let standup = try #require(tuesday.first { $0.item.title == "Standup" })
        let lunch = try #require(tuesday.first { $0.item.title == "Lunch" })
        #expect(standup.columnCount == 2 && lunch.columnCount == 2 && standup.column != lunch.column)
    }
}
