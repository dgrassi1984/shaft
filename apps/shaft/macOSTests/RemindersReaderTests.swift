import EventKit
import Foundation
import Testing

/// The reader's requests and words, without the operator's Reminders: nothing here opens the store or asks for it.
struct RemindersReaderTests {
    private func refusal(_ operation: String, _ request: [String: Any]) -> String? {
        do {
            _ = try RemindersReader.Change(operation, request)
            return nil
        } catch {
            return (error as? RemindersReader.Failure)?.code
        }
    }

    @Test func thePermissionInTheServersWords() {
        #expect(RemindersReader.state(.fullAccess) == "ready")
        #expect(RemindersReader.state(.notDetermined) == "needs-reminders")
        #expect(RemindersReader.state(.denied) == "reminders-denied")
        #expect(RemindersReader.state(.restricted) == "reminders-denied")
    }

    @Test func onlyItsOwnOperations() {
        #expect(RemindersReader.handles("reminders-lists") && RemindersReader.handles("allow-reminders"))
        #expect(!RemindersReader.handles("status") && !RemindersReader.handles("whatsapp-query"))
    }

    /// A change that forgets to say which lists it may touch is refused, never taken as every list.
    @Test func aChangeSaysWhichListsItMayTouch() {
        #expect(refusal("reminders-add", ["list": "a", "items": [["title": "milk"]]]) == "bad-request")
        #expect(refusal("reminders-edit", ["ids": ["a"], "set": ["completed": true]]) == "bad-request")
        #expect(refusal("reminders-remove", ["ids": ["a"]]) == "bad-request")
        #expect(refusal("reminders-remove", ["ids": ["a"], "allowed": "a"]) == "bad-request")
        #expect(refusal("reminders-remove", ["ids": ["a"], "allowed": ["l"]]) == nil)
        #expect(refusal("reminders-remove", ["ids": ["a"], "allowed": NSNull()]) == nil)
    }

    @Test func malformedChangesAreRefused() {
        let every = NSNull()
        #expect(refusal("reminders-add", ["list": "a", "items": [["notes": "no title"]], "allowed": every]) == "bad-request")
        #expect(refusal("reminders-add", ["list": "a", "items": [["title": "  "]], "allowed": every]) == "bad-request")
        #expect(refusal("reminders-add", ["list": "a", "items": [[String: Any]](), "allowed": every]) == "bad-request")
        #expect(refusal("reminders-add", ["list": "a", "items": [["title": "x", "colour": "red"]], "allowed": every]) == "bad-request")
        #expect(refusal("reminders-edit", ["ids": ["a", "a"], "set": ["completed": true], "allowed": every]) == "bad-request")
        #expect(refusal("reminders-edit", ["ids": ["a"], "set": [String: Any](), "allowed": every]) == "bad-request")
        #expect(refusal("reminders-edit", ["ids": ["a"], "set": ["priority": "urgent"], "allowed": every]) == "bad-request")
        #expect(refusal("reminders-new-list", ["title": " "]) == "bad-request")
        #expect(refusal("reminders-anything", [:]) == "bad-request")
    }

    @Test(arguments: [("2026-02-30", nil), ("2026-13-01", nil), ("tomorrow", nil), ("2026-12-30", "25:00"), ("2026-12-30", "9")]
        as [(String, String?)])
    func notADate(_ date: String, _ time: String?) {
        #expect(throws: RemindersReader.Failure.self) { try RemindersReader.Due(date: date, time: time).components }
    }

    /// A day alone has no hour, which is what makes the reminder last all day; both read back as they were written.
    @Test func aDueDateReadsBackAsWritten() throws {
        let day = try RemindersReader.Due(date: "2026-12-30", time: nil).components
        #expect(day.hour == nil && day.timeZone == nil)
        #expect(RemindersReader.due(day)?["date"] as? String == "2026-12-30")
        #expect(RemindersReader.due(day)?["time"] is NSNull)
        let timed = try RemindersReader.Due(date: "2026-12-30", time: "09:05").components
        #expect(RemindersReader.due(timed)?["time"] as? String == "09:05")
        #expect(RemindersReader.due(nil) == nil)
    }

    @Test func aTimeSetInAnotherZoneIsSaidOnThisClock() throws {
        var there = DateComponents(year: 2026, month: 12, day: 31, hour: 20, minute: 30)
        there.timeZone = TimeZone(identifier: "America/New_York")
        let rome = try #require(TimeZone(identifier: "Europe/Rome"))
        let here = try #require(RemindersReader.due(there, zone: rome))
        #expect(here["date"] as? String == "2027-01-01" && here["time"] as? String == "02:30")
    }

    @Test func prioritiesAreApplesOwnNumbers() {
        for (word, number) in RemindersReader.priorities { #expect(RemindersReader.priority(number) == word) }
        #expect(RemindersReader.priority(4) == "high" && RemindersReader.priority(6) == "low")
    }
}
