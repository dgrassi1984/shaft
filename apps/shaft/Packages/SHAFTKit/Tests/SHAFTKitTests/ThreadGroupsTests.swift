import Foundation
import Testing
@testable import SHAFTKit

/// The sidebar's thread groups (2026-12-15: ~30 threads of three kinds in one list).
struct ThreadGroupsTests {
    /// Bug (review, 2026-12-18): taking a thread to the top of its section sent no anchor, which put it on top of every
    /// other section's threads too.
    @Test func theTopOfASectionIsNotTheTopOfTheList() {
        var a = row("a"), b = row("b")
        (a.groupID, b.groupID) = ("grp", "grp")
        let groups = ThreadGroups([row("x"), a, row("y"), b], groups: [CustomThreadGroup(id: "grp", name: "G")], now: now)
        let custom = ThreadGroup.custom(CustomThreadGroup(id: "grp", name: "G"))
        #expect(groups.move("b", by: -1) == .init(id: "b", after: "x"))
        #expect(groups.move("b", by: nil) == .init(id: "b", after: "x"))
        #expect(groups.drop(in: custom, from: 1, to: 0) == .init(id: "b", after: "x"))
        #expect(groups.move("y", by: nil) == .init(id: "y", after: nil))
    }

    let now = Date(timeIntervalSince1970: 2_000_000_000)

    func row(_ id: String, kind: String? = "topic", daysAgo: Double = 0, pinned: Bool = false, unread: Bool = false,
             state: String = "idle", movable: Bool = true, event: ThreadEvent? = nil, title: String? = nil,
             group: String? = nil) -> ThreadRow {
        let at = now.addingTimeInterval(-daysAgo * 86400)
        var r = ThreadRow(id: id, title: title ?? id, created: at, last: at, line: "", state: state, waiting: nil,
                          unread: unread)
        r.kindName = kind
        r.pinned = pinned
        r.updated = at
        r.movable = pinned ? false : movable
        r.event = event
        r.groupID = group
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
        #expect(groups.sections.map(\.id) == ["pinned", "topics", "meetings", "reminders", "older"])
        #expect(groups.showsHeaders)
    }

    @Test func customGroupsKeepMembershipOrderAndSelection() {
        let custom = CustomThreadGroup(id: "grp-a", name: "Plan")
        let empty = CustomThreadGroup(id: "grp-b", name: "Empty")
        let rows = [
            row("p2", pinned: true, unread: true, group: custom.id),
            row("m2", kind: "meeting", group: custom.id),
            row("t2", group: custom.id),
            row("r2", kind: "reminder", unread: true, group: custom.id),
            row("p1", kind: "meeting", pinned: true),
            row("m1", kind: "meeting"),
            row("t1", group: "missing"),
            row("r1", kind: "reminder"),
            row("o2", daysAgo: 20),
            row("o1", daysAgo: 21),
            row("t0"),
            row("oldGrouped", daysAgo: 30, group: custom.id),
        ]
        let result = ThreadGroups(rows, groups: [empty, custom], now: now)
        #expect(result.sections.map(\.id) == ["pinned", empty.id, custom.id, "topics", "meetings", "reminders", "older"])
        #expect(result.sections.map { $0.threads.map(\.id) } == [
            ["p2", "p1"], [], ["p2", "m2", "t2", "r2", "oldGrouped"], ["t1", "t0"],
            ["m2", "m1"], ["r2", "r1"], ["o2", "o1"],
        ])
        #expect(result.sections.map(\.unreadCount) == [1, 0, 2, 0, 0, 1, 0])
        for id in ["p2", "m2", "r2", "oldGrouped"] {
            #expect(result.home(of: id) == .custom(custom))
        }
        #expect(result.home(of: "p1") == .pinned)
        #expect(result.home(of: "t1") == .topics)
        #expect(result.home(of: "missing") == nil)
        #expect(result.showsHeaders)
        #expect(ThreadGroups([], groups: [empty], now: now).showsHeaders)
        #expect(!ThreadGroups([], now: now).showsHeaders)
    }

    @Test func everyHiddenCombinationKeepsEveryThread() {
        let custom = CustomThreadGroup(id: "grp-a", name: "Plan")
        let kinds = ThreadKind.allCases
        let auto: [ThreadKind: ThreadGroup] = [.topic: .topics, .meeting: .meetings, .reminder: .reminders]
        for mask in 0..<(1 << kinds.count) {
            let hidden = Set(kinds.enumerated().compactMap { mask & (1 << $0.offset) != 0 ? $0.element : nil })
            for kind in kinds {
                for grouped in [false, true] {
                    for pinned in [false, true] {
                        let thread = row("thread", kind: kind.rawValue, pinned: pinned, group: grouped ? custom.id : nil)
                        let result = ThreadGroups([thread], groups: [custom], hidden: hidden, now: now)
                        let actual = result.sections.filter { $0.threads.contains(thread) }.map(\.group)
                        var expected: [ThreadGroup] = []
                        if pinned { expected.append(.pinned) }
                        if grouped { expected.append(.custom(custom)) }
                        if !pinned && (!grouped || (kind != .topic && !hidden.contains(kind))) {
                            expected.append(hidden.contains(kind) ? .other : auto[kind]!)
                        }
                        #expect(!actual.isEmpty)
                        #expect(actual == expected)
                        if !grouped {
                            let unknown = row("thread", kind: kind.rawValue, pinned: pinned, group: "missing")
                            let unknownResult = ThreadGroups([unknown], groups: [custom], hidden: hidden, now: now)
                            #expect(unknownResult.sections.filter { $0.threads.contains(unknown) }.map(\.group) == expected)
                        }
                        for off in hidden {
                            #expect(!result.sections.contains { $0.group == auto[off] })
                        }
                    }
                }
            }
        }
        let hidden = Set(kinds)
        let result = ThreadGroups([row("r", kind: "reminder"), row("t"), row("m", kind: "meeting")],
                                  hidden: hidden, now: now)
        #expect(result.sections.map(\.group) == [.other])
        #expect(result.sections.first?.threads.map(\.id) == ["r", "t", "m"])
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

    @Test func coworkTodayAppearsOnceAboveBothListStyles() throws {
        let custom = CustomThreadGroup(id: "grp-a", name: "Plan")
        var cowork = row("cowork", pinned: true, unread: true, group: custom.id)
        cowork.cowork = "2026-03-08"
        var yesterday = row("yesterday")
        yesterday.cowork = "2026-03-07"
        var list = ThreadsResponse(threads: [cowork, yesterday], from: FromRow(line: "", last: nil, unread: false))
        list.groups = [custom]
        let at = try #require(ISO8601DateFormatter().date(from: "2026-03-08T12:00:00Z"))
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = try #require(TimeZone(identifier: "UTC"))
        let off = CoworkToday(enabled: false, now: at, calendar: calendar)
        let on = CoworkToday(enabled: true, now: at, calendar: calendar)
        let top = on.rows(in: ["example"]) { _ in list }.map(\.thread)
        #expect(off.rows(in: ["example"]) { _ in list }.isEmpty)
        #expect(top == [cowork])
        #expect(top.first?.unread == true)

        let grouped = ThreadGroups(list, now: at)
        let latest = ThreadGroups.latest(list)
        for groups in [grouped, latest] {
            #expect(groups.excluding(off.thread(in: list)?.id) == groups)
            let shown = groups.excluding(on.thread(in: list)?.id)
            #expect((top + shown.sections.flatMap(\.threads)).map(\.id) == ["cowork", "yesterday"])
            #expect(shown.sections.allSatisfy { !$0.unread && $0.unreadCount == 0 })
        }
        let sections = grouped.excluding(cowork.id).sections
        #expect(sections.map(\.group) == [.custom(custom), .topics])
        #expect(sections.first?.threads.isEmpty == true)
        var onlyCowork = list
        onlyCowork.threads = [cowork]
        #expect(ThreadGroups.latest(onlyCowork).excluding(cowork.id).sections.isEmpty)
        #expect(list.threads == [cowork, yesterday])
    }

    @Test func emptyCoworkIsHiddenInBothListStyles() throws {
        let at = try #require(ISO8601DateFormatter().date(from: "2026-03-08T12:00:00Z"))
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = try #require(TimeZone(identifier: "UTC"))
        let custom = CustomThreadGroup(id: "grp", name: "Example")
        var today = row("today", pinned: true, group: custom.id)
        today.cowork = "2026-03-08"
        today.empty = true
        var older = row("older"), yesterday = row("yesterday"), ordinary = row("ordinary")
        older.cowork = "2026-03-06"
        older.empty = true
        yesterday.cowork = "2026-03-07"
        yesterday.empty = false
        ordinary.empty = true
        var list = ThreadsResponse(threads: [today, older, yesterday, ordinary],
                                   from: FromRow(line: "", last: nil, unread: false))
        list.groups = [custom]
        for enabled in [false, true] {
            let cowork = CoworkToday(enabled: enabled, now: at, calendar: calendar)
            for groups in [ThreadGroups(list, now: at), .latest(list)] {
                let shown = groups.excludingCowork(in: list, today: cowork)
                #expect(shown.sections.flatMap(\.threads).map(\.id) == ["yesterday", "ordinary"])
            }
        }
    }

    @Test func coworkStarterChoosesAmongLoadedInstancesAndReturnsAtMidnight() throws {
        let midnight = try #require(ISO8601DateFormatter().date(from: "2026-03-09T07:00:00Z"))
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = try #require(TimeZone(identifier: "America/Los_Angeles"))
        let now = midnight.addingTimeInterval(-1)
        let today = CoworkToday(enabled: true, now: now, calendar: calendar)
        let tomorrow = CoworkToday(enabled: true, now: midnight, calendar: calendar)
        let disabled = CoworkToday(enabled: false, now: now, calendar: calendar)
        let empty = ThreadsResponse(threads: [], from: FromRow(line: "", last: nil, unread: false))
        var old = row("old"), recent = row("recent"), current = row("current")
        old.cowork = "2026-03-06"
        recent.cowork = "2026-03-07"
        current.cowork = "2026-03-08"
        var lists = ["example": empty, "wisp": empty]
        let names = ["example", "wisp"]
        #expect(disabled.starter(in: names) { lists[$0] } == nil)
        #expect(today.starter(in: names) { _ in nil } == nil)
        #expect(today.starter(in: names) { lists[$0] } == "example")
        lists["example"]?.threads = [old]
        lists["wisp"]?.threads = [old, recent]
        #expect(today.starter(in: names) { lists[$0] } == "wisp")
        #expect(today.starter(in: names, preferred: "example") { lists[$0] } == "example")
        #expect(today.starter(in: ["wisp"], preferred: "example") { lists[$0] } == "wisp")
        #expect(today.starter(in: names, preferred: "example") { $0 == "example" ? nil : lists[$0] } == "wisp")
        lists["example"]?.threads = [recent]
        #expect(today.starter(in: names) { lists[$0] } == "example")
        lists["wisp"]?.threads = [current]
        #expect(today.starter(in: names, preferred: "example") { lists[$0] } == nil)
        #expect(tomorrow.starter(in: names) { lists[$0] } == "wisp")
    }

    @Test func coworkTodayFollowsLocalMidnightAcrossDSTAndKeepsInstanceOrder() throws {
        let iso = ISO8601DateFormatter()
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = try #require(TimeZone(identifier: "America/Los_Angeles"))
        var before = row("before"), during = row("during"), after = row("after")
        before.cowork = "2026-03-07"
        during.cowork = "2026-03-08"
        after.cowork = "2026-03-09"
        let main = FromRow(line: "", last: nil, unread: false)
        let list = ThreadsResponse(threads: [before, during, after], from: main)
        let second = ThreadsResponse(threads: [during], from: main)

        let cases = [("2026-03-08T07:59:59Z", "before"), ("2026-03-08T08:00:00Z", "during"),
                     ("2026-03-09T06:59:59Z", "during"), ("2026-03-09T07:00:00Z", "after")]
        for (stamp, id) in cases {
            let at = try #require(iso.date(from: stamp))
            let today = CoworkToday(enabled: true, now: at, calendar: calendar)
            #expect(today.thread(in: list)?.id == id)
            #expect(ThreadGroups(list, now: at).excluding(today.thread(in: list)?.id).home(of: id) == nil)
        }
        let at = try #require(iso.date(from: "2026-03-09T06:59:59Z"))
        let today = CoworkToday(enabled: true, now: at, calendar: calendar)
        let lists = ["b": second, "a": list]
        let top = today.rows(in: ["b", "missing", "a"]) { lists[$0] }
        #expect(top.map(\.instance) == ["b", "a"])
        #expect(top.map(\.thread.id) == ["during", "during"])
        calendar.timeZone = try #require(TimeZone(identifier: "UTC"))
        let sameTimeInUTC = CoworkToday(enabled: true, now: at, calendar: calendar)
        #expect(sameTimeInUTC.thread(in: list)?.id == "after")
        #expect(ThreadGroups(list, now: at).excluding(sameTimeInUTC.thread(in: list)?.id).home(of: "during") != nil)
    }

    @Test func oldServerCoworkTitleAloneDoesNotPromoteAThread() throws {
        let json = """
            {"id":"legacy","title":"Co-work 8 Mar","created":"2026-03-08T12:00:00Z",
             "line":"","state":"idle","unread":false}
            """
        let thread = try SHAFTJSON.decoder().decode(ThreadRow.self, from: Data(json.utf8))
        let list = ThreadsResponse(threads: [thread], from: FromRow(line: "", last: nil, unread: false))
        #expect(thread.cowork == nil)
        #expect(CoworkToday(enabled: true, now: thread.created).thread(in: list) == nil)
    }

    @Test func coworkTodayIsStillAMoveAnchorButNotAVisibleNeighbour() {
        let before = row("before"), a = row("a"), b = row("b")
        var cowork = row("cowork")
        cowork.cowork = "2026-03-08"
        let first = ThreadGroups([before, cowork, a, b], now: now).excluding(cowork.id)
        #expect(first.move("a", by: -1) == .init(id: "a", after: nil))
        #expect(first.move("before", by: 1) == .init(id: "before", after: "a"))
        #expect(first.drop(in: .topics, from: 0, to: 2) == .init(id: "before", after: "a"))
        #expect(first.move("cowork", by: 1) == nil)

        let anchored = ThreadGroups([cowork, a, b], now: now).excluding(cowork.id)
        #expect(anchored.move("b", by: -1) == .init(id: "b", after: "cowork"))
        #expect(anchored.drop(in: .topics, from: 1, to: 0) == .init(id: "b", after: "cowork"))

        let group = CustomThreadGroup(id: "grp-a", name: "Plan")
        cowork.groupID = group.id
        let soon = row("soon", kind: "meeting", movable: false, group: group.id)
        let only = row("only", group: group.id)
        let single = ThreadGroups([soon, cowork, only], groups: [group], now: now).excluding(cowork.id)
        #expect(single.drop(in: .custom(group), from: 1, to: 0) == nil)
    }

    @Test func latestMixesAllThreadsOnceAndKeepsPinOrder() throws {
        let custom = CustomThreadGroup(id: "grp-a", name: "Plan")
        let event = ThreadEvent(start: now.addingTimeInterval(86400), end: now.addingTimeInterval(90000),
                                cancelled: nil, link: nil)
        let rows = [
            row("p2", daysAgo: 3, pinned: true, group: custom.id),
            row("p1", daysAgo: 1, pinned: true),
            row("upcoming", kind: "meeting", daysAgo: 8, movable: false, event: event),
            row("quiet", daysAgo: 20),
            row("grouped", kind: "meeting", daysAgo: 2, group: custom.id),
            row("reminder", kind: "reminder", daysAgo: 1, unread: true),
            row("topic", daysAgo: 4),
        ]
        var answer = ThreadsResponse(threads: rows, from: FromRow(line: "", last: nil, unread: false))
        answer.groups = [custom]
        answer.order = "hand"
        let grouped = ThreadGroups(answer, now: now)
        let latest = ThreadGroups.latest(answer)
        let section = try #require(latest.sections.first)
        #expect(latest.sections.count == 1)
        #expect(section.group == .latest && section.id == "latest")
        #expect(section.threads.map(\.id) == ["p2", "p1", "reminder", "grouped", "topic", "upcoming", "quiet"])
        #expect(Set(section.threads.map(\.id)) == Set(rows.map(\.id)))
        #expect(section.unreadCount == 1)
        #expect(latest.home(of: "p2") == .latest)
        #expect(!latest.showsHeaders && !section.group.foldedByDefault)
        #expect(latest.move("grouped", by: -1) == nil)
        #expect(latest.move("grouped", by: 1, in: .latest) == nil)
        #expect(latest.move("grouped", by: nil) == nil)
        #expect(latest.drop(in: .latest, from: 3, to: 0) == nil)
        #expect(answer.isHandOrdered && answer.threads == rows)
        #expect(ThreadGroups(answer, now: now) == grouped)
    }

    @Test func latestUsesDateFallbacksAndKeepsServerOrderForTies() {
        var last = row("last", daysAgo: 2), created = row("created", daysAgo: 2)
        last.updated = nil
        last.created = now.addingTimeInterval(-10 * 86400)
        created.updated = nil
        created.last = nil
        var updated = row("updated", daysAgo: 2)
        updated.last = now
        updated.created = now
        let answer = ThreadsResponse(threads: [row("old", daysAgo: 3), created, updated, last, row("new", daysAgo: 1)],
                                     from: FromRow(line: "", last: nil, unread: false))
        #expect(ThreadGroups.latest(answer).sections.first?.threads.map(\.id) == ["new", "created", "updated", "last", "old"])
    }

    @Test func latestWithNoThreadsHasNoSectionEvenWithCustomGroups() {
        var answer = ThreadsResponse(threads: [], from: FromRow(line: "", last: nil, unread: false))
        answer.groups = [CustomThreadGroup(id: "grp-a", name: "Plan")]
        let latest = ThreadGroups.latest(answer)
        #expect(latest.sections.isEmpty && !latest.showsHeaders)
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
