import Foundation
import Testing
@testable import SHAFTKit

/// The sidebar's thread groups (2026-12-15: ~30 threads of three kinds in one list).
struct ThreadGroupsTests {
    let now = Date(timeIntervalSince1970: 2_000_000_000)

    func row(_ id: String, kind: String? = "topic", daysAgo: Double = 0, pinned: Bool = false, unread: Bool = false,
             state: String = "idle", movable: Bool = true, event: ThreadEvent? = nil, title: String? = nil) -> ThreadRow {
        let at = now.addingTimeInterval(-daysAgo * 86400)
        var r = ThreadRow(id: id, title: title ?? id, created: at, last: at, line: "", state: state, waiting: nil,
                          unread: unread)
        r.kindName = kind
        r.pinned = pinned
        r.updated = at
        r.movable = pinned ? false : movable
        r.event = event
        return r
    }

    @Test func groupsByKindPinnedFirstOlderLast() {
        let groups = ThreadGroups([
            row("p", kind: "reminder", pinned: true),
            row("m", kind: "meeting", movable: false),
            row("t", daysAgo: 1),
            row("r", kind: "reminder"),
            row("o", daysAgo: 20),
        ], now: now)
        #expect(groups.sections.map(\.group) == [.pinned, .topics, .meetings, .reminders, .older])
        #expect(groups.sections.map { $0.threads.map(\.id) } == [["p"], ["t"], ["m"], ["r"], ["o"]])
        #expect(groups.showsHeaders)
    }

    @Test func olderIsOnlyQuietTopicsAndKeepsBusyOnes() {
        let groups = ThreadGroups([
            row("old", daysAgo: 15), row("unread", daysAgo: 30, unread: true), row("replying", daysAgo: 30, state: "replying"),
            row("fresh", daysAgo: 13), row("oldMeeting", kind: "meeting", daysAgo: 40),
        ], now: now)
        #expect(groups.sections.first { $0.group == .older }?.threads.map(\.id) == ["old"])
        #expect(groups.sections.first { $0.group == .topics }?.threads.map(\.id) == ["unread", "replying", "fresh"])
        #expect(groups.section(of: "oldMeeting") == .meetings)
        #expect(ThreadGroup.older.foldedByDefault && !ThreadGroup.topics.foldedByDefault)
    }

    @Test func oneGroupNeedsNoHeaders() {
        #expect(!ThreadGroups([row("a"), row("b")], now: now).showsHeaders)
    }

    @Test func oldServerKindsComeFromEventAndTitle() {
        let event = ThreadEvent(start: now, end: now.addingTimeInterval(3600), cancelled: nil, link: nil)
        #expect(row("e", kind: nil, event: event).kind == .meeting)
        #expect(row("r", kind: nil, title: "⏰ Pay the bill").kind == .reminder)
        #expect(row("t", kind: nil).kind == .topic)
        #expect(row("x", kind: "meeting", title: "⏰ odd").kind == .meeting)    // the server's word wins
    }

    @Test func movesStayInTheirGroup() {
        // topics a, b; a reminder r between them in the server's order must not count as a neighbour.
        let groups = ThreadGroups([row("a"), row("r", kind: "reminder"), row("b")], now: now)
        #expect(groups.move("b", by: -1) == .init(id: "b", after: nil))
        #expect(groups.move("a", by: 1) == .init(id: "a", after: "b"))
        #expect(groups.move("a", by: -1) == nil)
        #expect(groups.move("r", by: 1) == nil)
        #expect(groups.drop(in: .topics, from: 0, to: 2) == .init(id: "a", after: "b"))
        #expect(groups.drop(in: .topics, from: 1, to: 0) == .init(id: "b", after: nil))
    }

    @Test func dropBelowAnUpcomingMeetingGoesOnTopOfTheMovable() {
        let event = ThreadEvent(start: now, end: now.addingTimeInterval(3600), cancelled: nil, link: nil)
        let groups = ThreadGroups([row("soon", kind: "meeting", movable: false, event: event),
                                   row("past1", kind: "meeting"), row("past2", kind: "meeting")], now: now)
        #expect(groups.drop(in: .meetings, from: 2, to: 1) == .init(id: "past2", after: nil))
        #expect(groups.drop(in: .meetings, from: 0, to: 2) == nil)     // not movable
    }

    @Test func searchMatchesEveryWordIgnoringCaseAndAccents() {
        #expect(ThreadSearch.matches("univ", "Università"))
        #expect(ThreadSearch.matches("casa MONT", "Casa Montagna", ""))
        #expect(!ThreadSearch.matches("casa mare", "Casa Montagna"))
        #expect(ThreadSearch.matches("  ", "anything"))
        #expect(ThreadSearch.matches("bonifico", "Derivix", "you: fatto il bonifico"))
    }

    @Test func archivedChatsDecodeKindAndTitleAndFallBackToExcerpt() throws {
        let json = #"{"chats":[{"id":"a","created":"2026-12-01T10:00:00Z","ended":"2026-12-02T10:00:00Z","excerpt":"hi","messages":2,"title":"⏰ Pay","kind":"reminder","updated":"2026-12-01T11:00:00Z"},{"id":"b","created":"2026-12-01T10:00:00Z","ended":"2026-12-02T10:00:00Z","excerpt":"first line","messages":1}]}"#
        let chats = try SHAFTJSON.decoder().decode(ChatsResponse.self, from: Data(json.utf8)).chats
        #expect(chats[0].kind == ThreadKind.reminder && chats[0].shownTitle == "⏰ Pay" && chats[0].updated != nil)
        #expect(chats[1].kind == ThreadKind.topic && chats[1].shownTitle == "first line")
    }
}
