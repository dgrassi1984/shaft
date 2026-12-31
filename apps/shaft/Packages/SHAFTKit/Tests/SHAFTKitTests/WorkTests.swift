import Foundation
import Testing
@testable import SHAFTKit

@MainActor
struct WorkTests {
    private static let now = SHAFTJSON.parseStamp("2026-12-22T18:30:00+01:00")!

    nonisolated private static let fullList = #"""
    {
      "now": {"goal": "Check build cache", "since": "2026-12-22T18:25:00+01:00", "work": "w-11111111"},
      "works": [
        {"id": "w-11111111", "title": "Faster CI builds", "why": "Cut median build time",
         "state": "working", "change": "Testing cache on cold runner",
         "at": "2026-12-22T18:25:00+01:00", "next": null, "changed": true,
         "delivered_at": null, "group": null, "count": 4},
        {"id": "w-22222222", "title": "Weekly reading digest", "why": "Filter saved essays",
         "state": "waiting", "change": "Asks which format you prefer",
         "at": "2026-12-22T17:00:00+01:00", "next": null, "changed": true,
         "delivered_at": null, "group": null, "count": 2},
        {"id": "w-33333333", "title": "Nightly benchmark", "why": "Track build speed",
         "state": "stuck", "change": "Baseline file missing",
         "at": "2026-12-22T16:00:00+01:00", "next": null, "changed": false,
         "delivered_at": null, "group": null, "count": 3},
        {"id": "w-44444444", "title": "Book shortlist", "why": "Weekly edition check",
         "state": "scheduled", "change": "Added two editions",
         "at": "2026-12-22T12:00:00+01:00",
         "next": {"at": "2026-12-24T09:00:00+01:00", "text": "Next check"},
         "changed": false, "delivered_at": null, "group": null, "count": 5},
        {"id": "w-55555555", "title": "Field notes", "why": "Weekly summary",
         "state": "delivered", "change": "Published notes",
         "at": "2026-12-22T11:00:00+01:00", "next": null, "changed": true,
         "delivered_at": "2026-12-22T11:00:00+01:00", "group": null, "count": 2}
      ],
      "upkeep": {"count": 2, "rows": [
        {"at": "2026-12-22T15:00:00+01:00", "goal": "Pruned build logs"},
        {"at": "2026-12-22T10:00:00+01:00", "goal": "Checked index"}
      ]},
      "unfiled": 1,
      "error": ""
    }
    """#

    nonisolated private static let waitsList = #"""
    {"waits":[{"id":"wait-1","what":"Delivery confirmation","source":"mail","person":"Jo Example",
               "since":"2026-12-22T18:00:00+01:00","due":"2026-12-24T12:00:00+01:00","cid":"from"}]}
    """#

    @Test func serverFixturesDecode() throws {
        let decoder = SHAFTJSON.decoder()
        let list = try decoder.decode(InstanceWork.self, from: DecodingTests.fixture("work"))
        let detail = try decoder.decode(WorkDetail.self, from: DecodingTests.fixture("work-detail"))
        let waiting = try decoder.decode(WaitingResponse.self, from: DecodingTests.fixture("waiting"))
        let wait = try #require(list.waits.first)
        #expect(wait.id == "wait-1")
        #expect(wait.what == "Alice's answer about the lease")
        #expect(wait.source == "mail" && wait.person == "Alice Example")
        #expect(wait.since == SHAFTJSON.parseStamp("2026-11-03T15:00:00+01:00"))
        #expect(wait.due == SHAFTJSON.parseStamp("2026-11-06T18:00:00+01:00"))
        #expect(wait.cid == "from")
        #expect(list.now?.work == detail.id)
        #expect(list.works.first?.knownState == .waiting)
        #expect(detail.events.count == 2 && detail.results.count == 2)
        #expect(detail.promises.first?.promise == "Check figures")
        #expect(waiting.items.map(\.knownKind) == [.ask, .draft])
        #expect(waiting.items.allSatisfy { $0.work?.id == detail.id })
    }

    @Test func missingAndMalformedWaitsDecodeIndependently() throws {
        let decoder = SHAFTJSON.decoder()
        for json in ["{}", #"{"waits":{}}"#, #"{"waits":null}"#] {
            #expect(try decoder.decode(InstanceWork.self, from: Data(json.utf8)).waits.isEmpty)
        }
        let mixed = #"""
        {"waits":[
          {"id":"wait-1","what":"Review","source":"mail","due":"bad"},
          null, 3, {},
          {"id":"wait-2","what":"Booking","source":"future_kind","person":"","due":"2026-12-24T12:00:00Z","cid":null}
        ]}
        """#
        let waits = try decoder.decode(InstanceWork.self, from: Data(mixed.utf8)).waits
        #expect(waits.map(\.id) == ["wait-2"])
        #expect(waits.first?.source == "future_kind")
        #expect(waits.first?.person == "")
        #expect(waits.first?.cid == nil)
    }

    @Test func waitsAreGroupedFilteredAndSortedByDeadline() throws {
        let page = try SHAFTJSON.decoder().decode(InstanceWork.self, from: Data(Self.waitsList.utf8))
        let first = try #require(page.waits.first)
        var earlier = first
        earlier.what = "Booking"
        earlier.person = ""
        earlier.due = first.due.addingTimeInterval(-60)
        let waits = [WorkWaitItem(instance: "example", wait: first), WorkWaitItem(instance: "other", wait: earlier)]

        func sections(instance: String? = nil, query: String = "") -> WorkSections {
            WorkPage.sections(works: [], waiting: [], waits: waits, live: [], routines: [], fallbackPromises: [],
                              ownPromises: [], upkeep: [], upkeepCount: 0, instance: instance, query: query)
        }

        let all = sections()
        #expect(all.waits.map(\.id) == ["other/wait-1", "example/wait-1"])
        #expect(all.waiting.isEmpty && all.meetings.isEmpty && all.changedCount == 0)
        #expect(!all.isEmpty)
        #expect(sections(instance: "example").waits.map(\.wait) == [first])
        #expect(sections(query: "  JO EXAMPLE ").waits.map(\.wait) == [first])
        #expect(sections(query: "book").waits.map(\.wait) == [earlier])
        #expect(sections(instance: "example", query: "book").isEmpty)
    }

    @Test func decodesLenientlyWithMissingKeysUnknownStatesAndUnknownKinds() throws {
        let minimal = #"""
        {
          "now": {"goal": "Running", "since": "not-a-date", "work": {"id": "w-obj", "title": "Obj"}},
          "works": [
            {"id": "w-min"},
            {"id": "w-future", "title": "Future state", "state": "brand_new_state",
             "at": "bad-stamp", "group": {"id":"grp-example","name":"Example group"}, "next": {"at": "2026-12-28", "text": "Plain date"}}
          ]
        }
        """#
        let decoded = try SHAFTJSON.decoder().decode(InstanceWork.self, from: Data(minimal.utf8))
        #expect(decoded.now?.work == "w-obj")
        #expect(decoded.now?.since == nil)
        #expect(decoded.works.count == 2)
        #expect(decoded.works[0].id == "w-min")
        #expect(decoded.works[0].displayTitle == "w-min")
        #expect(decoded.works[0].changed == false)
        #expect(decoded.works[1].state == "brand_new_state")
        #expect(decoded.works[1].group?.name == "Example group")
        #expect(decoded.works[1].knownState == nil)
        #expect(decoded.works[1].next?.atRaw == "2026-12-28")
        #expect(decoded.works[1].next?.at != nil)
        #expect(decoded.upkeep.count == 0 && decoded.upkeep.rows.isEmpty)
        #expect(decoded.unfiled == 0 && decoded.error.isEmpty)

        let detailJSON = #"""
        {
          "id": "w-future",
          "title": "Future state",
          "state": "brand_new_state",
          "events": [{"text": "Did a thing", "facts": [{"kind": "mystery_kind", "ref": "x/y"}]}],
          "results": [{"kind": "mystery_kind", "ref": "notes/docs/a.md"}],
          "promises": [{"id": "p1", "promise": "Check back"}],
          "chats": [{"cid": "from"}]
        }
        """#
        let detail = try SHAFTJSON.decoder().decode(WorkDetail.self, from: Data(detailJSON.utf8))
        #expect(detail.id == "w-future")
        #expect(detail.events.count == 1 && detail.events[0].asked == false)
        #expect(detail.results.first?.knownKind == nil)
        #expect(detail.results.first?.displayTitle == "a.md")
        #expect(detail.promises.first?.asCommitmentPromise.madeTo == "operator")
        #expect(detail.chats.first?.displayTitle == "Main")
        #expect(detail.stopped == false)
    }

    @Test func waitingDecodesAskDraftWorkRefAndIgnoreItems() throws {
        let payload = #"""
        {"items":[
          {"kind":"ask","id":"msg-1.md","instance":"example","title":"Include summary?",
           "cid":"web-1","work":{"id":"w-22222222","title":"Weekly reading digest"}},
          {"kind":"draft","id":"d-99","instance":"example","title":"Rollout email",
           "work":{"id":"w-33333333","title":"Cache rollout"}}
        ],"count":2,"by_instance":{"example":2}}
        """#
        let response = try SHAFTJSON.decoder().decode(WaitingResponse.self, from: Data(payload.utf8))
        #expect(response.items.map(\.knownKind) == [.ask, .draft])
        #expect(response.items[0].displayTitle == "Weekly reading digest")
        #expect(response.items[0].chat == ChatTarget(instance: "example", cid: "web-1"))
        #expect(response.items[1].displayTitle == "Cache rollout")
        #expect(response.items[1].chat == nil)

        let encoded = try SHAFTJSON.encoder().encode(WaitingIgnoreRequest.items(["ask:msg-1.md", "draft:d-99"]))
        #expect(String(decoding: encoded, as: UTF8.self) == #"{"items":["ask:msg-1.md","draft:d-99"]}"#)
    }

    @Test func sectionOrderLiveFirstFailingRoutinesDeliveredWindowAndUnknownState() throws {
        let oldDelivered = WorkRow(id: "w-old", title: "Old delivery", state: "delivered",
                                   deliveredAt: Self.now.addingTimeInterval(-9 * 86_400))
        let recentDelivered = WorkRow(id: "w-new", title: "Recent delivery", state: "delivered",
                                      deliveredAt: Self.now.addingTimeInterval(-3600))
        let undatedDelivered = WorkRow(id: "w-nodate", title: "Undated delivery", state: "delivered")
        let openRow = WorkRow(id: "w-open", title: "Active open", state: "open",
                              at: Self.now.addingTimeInterval(-600))
        let unknownRow = WorkRow(id: "w-unknown", title: "Mystery", state: "later_state",
                                 at: Self.now.addingTimeInterval(-1200))
        let liveRow = WorkRow(id: "w-live", title: "Live work", state: "working",
                              at: Self.now.addingTimeInterval(-1800))
        let stuckRow = WorkRow(id: "w-stuck", title: "Stuck work", state: "stuck",
                               at: Self.now.addingTimeInterval(-300))
        let schedLater = WorkRow(id: "w-s2", title: "Later", state: "scheduled",
                                 next: WorkNext(at: Self.now.addingTimeInterval(7200), text: "Later"))
        let schedSooner = WorkRow(id: "w-s1", title: "Sooner", state: "scheduled",
                                  next: WorkNext(at: Self.now.addingTimeInterval(1800), text: "Sooner"))

        let works = [oldDelivered, recentDelivered, undatedDelivered, openRow, unknownRow, liveRow,
                     stuckRow, schedLater, schedSooner].map {
            WorkEntry(instance: "example", row: $0, isLive: $0.id == "w-live")
        }
        let failingJob = InstanceCommitments.Job(
            plugin: "nightly", description: "Nightly sync", everyMinutes: 1440, nowEveryMinutes: 2880,
            canWake: false, long: false, publishes: [], lastRun: nil, lastOk: nil, nextRun: nil,
            runningSince: nil, fails: 2, lastError: "timeout", state: "failing",
            recent: .init(runs: 5, failed: 2), runs: []
        )
        let okJob = InstanceCommitments.Job(
            plugin: "hourly", description: "Hourly check", everyMinutes: 60, nowEveryMinutes: 60,
            canWake: false, long: false, publishes: [], lastRun: nil, lastOk: nil, nextRun: nil,
            runningSince: nil, fails: 0, lastError: nil, state: "ok",
            recent: .init(runs: 5, failed: 0), runs: []
        )
        let sections = WorkPage.sections(
            works: works,
            waiting: [],
            live: [WorkLiveItem(instance: "other", goal: "Unfiled live goal", since: Self.now)],
            routines: [WorkJobItem(instance: "example", job: failingJob), WorkJobItem(instance: "example", job: okJob)],
            fallbackPromises: [],
            upkeep: [],
            upkeepCount: 0,
            instance: nil,
            query: "",
            now: Self.now
        )

        #expect(sections.liveUnfiled.map(\.goal) == ["Unfiled live goal"])
        #expect(sections.inProgress.map(\.row.id) == ["w-live"])
        #expect(sections.open.map(\.row.id) == ["w-open", "w-unknown"])
        #expect(sections.stuckWorks.map(\.row.id) == ["w-stuck"])
        #expect(sections.failingRoutines.map(\.job.plugin) == ["nightly"])
        // Soonest scheduled work comes first.
        #expect(sections.scheduled.map(\.row.id) == ["w-s1", "w-s2"])
        // Delivered older than 7 days is filtered out; recent and undated stay visible.
        #expect(sections.delivered.map(\.row.id) == ["w-new", "w-nodate"])
    }

    @Test func everyWorkHasOneSectionIncludingMissingAndUnknownStates() throws {
        let missing = try SHAFTJSON.decoder().decode(WorkRow.self, from: Data(#"{"id":"missing","changed":true}"#.utf8))
        let rows = WorkState.allCases.map { state in
            WorkRow(id: state.rawValue, title: state.rawValue, state: state.rawValue, at: Self.now, changed: true)
        } + [missing,
             WorkRow(id: "unknown", title: "Unknown", state: "later_state", changed: true),
             WorkRow(id: "old", title: "Old delivery", state: "delivered", changed: true,
                     deliveredAt: Self.now.addingTimeInterval(-8 * 86_400))]
        let works = rows.map { WorkEntry(instance: "example", row: $0) }
        let sections = WorkPage.sections(works: works, waiting: [], live: [], routines: [],
            fallbackPromises: [], upkeep: [], upkeepCount: 0, instance: nil, query: "", now: Self.now)
        #expect(WorkSectionKind.allCases == [.waiting, .meetings, .waits, .inProgress, .stuck, .open, .scheduled, .delivered])
        #expect(sections.waiting.compactMap(\.linkedWork).map(\.row.id) == ["waiting"])
        #expect(sections.inProgress.map(\.row.id) == ["working"])
        #expect(sections.stuckWorks.map(\.row.id) == ["stuck"])
        #expect(sections.open.map(\.row.id) == ["open", "quiet", "missing", "unknown"])
        #expect(sections.scheduled.map(\.row.id) == ["scheduled"])
        #expect(sections.delivered.map(\.row.id) == ["delivered"])
        let listed = sections.waiting.compactMap(\.linkedWork) + sections.inProgress + sections.stuckWorks
            + sections.open + sections.scheduled + sections.delivered
        #expect(listed.map(\.id).sorted() == works.filter { $0.row.id != "old" }.map(\.id).sorted())
        #expect(sections.changedCount == rows.count - 1)
        let openOnly = WorkPage.sections(works: [WorkEntry(instance: "example", row: missing)], waiting: [], live: [],
            routines: [], fallbackPromises: [], upkeep: [], upkeepCount: 0, instance: nil, query: "", now: Self.now)
        #expect(!openOnly.isEmpty)
        #expect(openOnly.changedWorks.map(\.row.id) == ["missing"])
    }

    @Test func liveRowUnderWaitingWorkKeepsItsWorkID() {
        let item = WaitingItem(kind: "ask", itemID: "q", instance: "example", title: "Question",
                               work: WorkRef(id: "w-1", title: "Project"))
        for (state, waiting) in [("waiting", [WaitingItem]()), ("open", [item])] {
            let entry = WorkEntry(instance: "example", row: WorkRow(id: "w-1", title: "Project", state: state),
                                  isLive: true, liveGoal: "Check figures", liveSince: Self.now, paused: true)
            func sections(instance: String?, query: String) -> WorkSections {
                WorkPage.sections(works: [entry], waiting: waiting, live: [], routines: [], fallbackPromises: [],
                    upkeep: [], upkeepCount: 0, instance: instance, query: query, now: Self.now)
            }
            let queries = ["", "Check figures", "Project"] + (waiting.isEmpty ? [] : ["Question"])
            for query in queries {
                let result = sections(instance: "example", query: query)
                #expect(result.waiting.compactMap(\.linkedWork) == [entry])
                #expect(result.inProgress.isEmpty)
                #expect(result.open.isEmpty)
                #expect(result.liveUnfiled == [WorkLiveItem(instance: "example", goal: "Check figures",
                                                            since: Self.now, paused: true, work: "w-1")])
                #expect(result.liveUnfiled.first?.workKey == entry.key)
            }
            #expect(sections(instance: "other", query: "").liveUnfiled.isEmpty)
            #expect(sections(instance: nil, query: "unrelated").liveUnfiled.isEmpty)
        }
        let entry = WorkEntry(instance: "example", row: WorkRow(id: "w-1", title: "Project", state: "open"),
                              isLive: true, liveGoal: "", liveSince: Self.now)
        let sections = WorkPage.sections(works: [entry], waiting: [], live: [], routines: [], fallbackPromises: [],
            upkeep: [], upkeepCount: 0, instance: nil, query: "", now: Self.now)
        #expect(sections.inProgress == [entry])
        #expect(sections.open.isEmpty)
    }

    @Test func liveCycleAndLastCycleDecodeAndSurviveCacheRoundTrip() throws {
        let payload = #"{"now":{"goal":"","paused":true,"since":"2026-12-22T18:25:00+01:00","work":{"id":"w-1","title":"Project"}},"last_cycle":"2026-12-22T15:09:00+01:00"}"#
        let decoder = SHAFTJSON.decoder()
        let page = try decoder.decode(InstanceWork.self, from: Data(payload.utf8))
        #expect(page.now?.paused == true)
        #expect(page.now?.goal == "")
        #expect(page.now?.work == "w-1")
        #expect(page.lastCycle == SHAFTJSON.parseStamp("2026-12-22T15:09:00+01:00"))
        let cached = try SHAFTJSON.encoder().encode(page)
        let json = try #require(JSONSerialization.jsonObject(with: cached) as? [String: Any])
        #expect(json["last_cycle"] != nil)
        #expect(try decoder.decode(InstanceWork.self, from: cached) == page)
        let older = try decoder.decode(InstanceWork.self, from: Data(#"{"now":{"goal":"Running"}}"#.utf8))
        #expect(older.now?.paused == false)
        #expect(older.lastCycle == nil)
        #expect(try decoder.decode(InstanceWork.self, from: SHAFTJSON.encoder().encode(older)) == older)
    }

    @Test func stoppedLiveWorkKeepsItsIDAndUnfiledCycleHasNone() async throws {
        let server = StubServer { request in
            if request.path == "/app/v1/work/example" {
                return .json(200, #"{"now":{"goal":"","paused":true},"last_cycle":"2026-12-22T15:09:00+01:00"}"#)
            }
            if request.path == "/app/v1/work/wisp" {
                return .json(200, #"{"now":{"goal":"Check figures","paused":true,"work":"w-1"},"works":[]}"#)
            }
            return .json(200, "{}")
        }
        let store = WorkStore(client: server.client)
        await store.refresh(instances: ["example", "wisp"])
        #expect(store.lastCycles == ["example": SHAFTJSON.parseStamp("2026-12-22T15:09:00+01:00")!])
        let result = store.sections(instance: "example", query: "")
        #expect(result.liveUnfiled == [WorkLiveItem(instance: "example", goal: "", paused: true)])
        #expect(result.liveUnfiled.first?.workKey == nil)
        #expect(store.sections(instance: "example", query: "Choosing").liveUnfiled == result.liveUnfiled)
        let stopped = store.sections(instance: "wisp", query: "")
        #expect(stopped.liveUnfiled == [WorkLiveItem(instance: "wisp", goal: "Check figures", paused: true, work: "w-1")])
        #expect(stopped.liveUnfiled.first?.workKey == WorkKey(instance: "wisp", id: "w-1"))
        #expect(store.sections(instance: nil, query: "unrelated").liveUnfiled.isEmpty)
    }

    @Test func selectedCycleSurvivesFilingAndEndsWithoutFollowingTheNextCycle() {
        let selected = WorkLiveItem(instance: "example", goal: "", since: Self.now)
        let live = WorkLiveItem(instance: "example", goal: "Check figures", since: Self.now.addingTimeInterval(47))
        #expect(WorkPage.cycle(selected, live: [live], works: []) == .live(live))

        let row = WorkRow(id: "w-1", title: "Project")
        let entry = WorkEntry(instance: live.instance, row: row, isLive: true, liveGoal: live.goal,
                              liveSince: live.since, paused: true)
        let filed = WorkLiveItem(instance: live.instance, goal: live.goal, since: live.since, paused: true, work: row.id)
        #expect(WorkPage.cycle(selected, live: [], works: [entry]) == .filed(filed, entry))
        #expect(WorkPage.cycle(selected, live: [], works: [WorkEntry(instance: live.instance, row: row)]) == .ended)
        // The next cycle, seconds later and even with the same goal, is not the one that was opened.
        for goal in [live.goal, "Write notes", ""] {
            let next = WorkLiveItem(instance: live.instance, goal: goal, since: live.since!.addingTimeInterval(20))
            #expect(WorkPage.cycle(live, live: [next], works: []) == .ended)
        }
        let known = WorkLiveItem(instance: live.instance, goal: live.goal, since: Self.now)
        let other = WorkLiveItem(instance: live.instance, goal: "Write notes", since: live.since)
        #expect(WorkPage.cycle(known, live: [other], works: []) == .ended)
    }

    @Test func cycleMatchingWithoutAStartRequiresTheSameInstanceAndCompatibleGoals() {
        let live = WorkLiveItem(instance: "example", goal: "Check figures", since: Self.now)
        #expect(live.isSameCycle(as: WorkLiveItem(instance: "example", goal: "")))
        #expect(live.isSameCycle(as: WorkLiveItem(instance: "example", goal: "Check figures")))
        #expect(!live.isSameCycle(as: WorkLiveItem(instance: "example", goal: "Review notes")))
        #expect(!live.isSameCycle(as: WorkLiveItem(instance: "wisp", goal: "Check figures", since: Self.now)))
    }

    @Test func workDetailWithoutChatsHasNoMainChatFallback() {
        let detail = WorkDetail(row: WorkRow(id: "w-1", title: "Project"))
        #expect(detail.chats.isEmpty)
        #expect(detail.chat(for: WorkFact(kind: "message", cid: "from")) == nil)
    }

    @Test func workFactsOnlyOpenTheirLinkedChatAndSkipDeletedChats() {
        let main = WorkChat(cid: "from")
        let thread = WorkChat(cid: "web-topic")
        let detail = WorkDetail(row: WorkRow(id: "w-1", title: "Project"), chats: [main, thread])
        #expect(detail.chat(for: WorkFact(kind: "message", cid: main.cid))?.ref == .from)
        #expect(detail.chat(for: WorkFact(kind: "chat_draft", cid: thread.cid))?.ref == .thread(thread.cid))
        #expect(detail.chat(for: WorkFact(kind: "message", cid: "web-deleted")) == nil)
        #expect(detail.chat(for: WorkFact(kind: "chat_draft")) == nil)
    }

    @Test func focusMatchesAnEndedThreadByConversationID() {
        #expect(ChatRef.thread("web-topic").isSameConversation(as: .earlier("web-topic")))
        #expect(ChatRef.earlier("web-topic").isSameConversation(as: .thread("web-topic")))
        #expect(!ChatRef.thread("web-topic").isSameConversation(as: .earlier("web-other")))
        #expect(ChatRef.from.isSameConversation(as: .from))
        #expect(!ChatRef.from.isSameConversation(as: .current))
        #expect(!ChatRef.from.isSameConversation(as: .thread("web-topic")))
    }

    private struct LocalWorkNext: Decodable {
        static let calendarKey = CodingUserInfoKey(rawValue: "calendar")!
        let next: WorkNext

        init(from decoder: any Decoder) throws {
            let calendar = try #require(decoder.userInfo[Self.calendarKey] as? Calendar)
            next = try WorkNext(from: decoder, calendar: calendar)
        }
    }

    @Test(arguments: ["America/Los_Angeles", "Asia/Tokyo"])
    func dateOnlyNextRoundTripsAndSortsAtLocalDayEnd(zone: String) throws {
        let raw = "2026-12-28"
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = try #require(TimeZone(identifier: zone))
        let decoder = SHAFTJSON.decoder()
        decoder.userInfo[LocalWorkNext.calendarKey] = calendar
        let payload = Data(#"{"at":"2026-12-28","text":"Check figures"}"#.utf8)
        let next = try decoder.decode(LocalWorkNext.self, from: payload).next
        #expect(next.atRaw == raw)
        #expect(next.isDateOnly)
        let end = try #require(next.at)
        let noon = try #require(calendar.date(from: DateComponents(year: 2026, month: 12, day: 28, hour: 12)))
        let tomorrow = try #require(calendar.date(byAdding: .day, value: 1, to: calendar.startOfDay(for: noon)))
        let today = calendar.startOfDay(for: noon)
        let previousDay = try #require(calendar.date(byAdding: .day, value: -1, to: today))
        #expect(calendar.dateComponents([.day], from: today, to: calendar.startOfDay(for: end)).day == 0)
        #expect(calendar.dateComponents([.day], from: previousDay, to: calendar.startOfDay(for: end)).day == 1)
        #expect(calendar.component(.hour, from: end) == 23)
        #expect(calendar.component(.minute, from: end) == 59)
        #expect(end < tomorrow && tomorrow.timeIntervalSince(end) < 0.00001)
        let cached = try SHAFTJSON.encoder().encode(next)
        let json = try #require(JSONSerialization.jsonObject(with: cached) as? [String: Any])
        #expect(json["at"] as? String == raw)
        let restored = try decoder.decode(LocalWorkNext.self, from: cached).next
        #expect(restored == next)
        let defaultNext = try SHAFTJSON.decoder().decode(WorkNext.self, from: payload)
        var local = Calendar(identifier: .gregorian)
        local.timeZone = Calendar.current.timeZone
        let defaultEnd = try #require(defaultNext.at)
        let components = local.dateComponents([.year, .month, .day, .hour], from: defaultEnd)
        #expect(components.year == 2026 && components.month == 12 && components.day == 28 && components.hour == 23)
        #expect(defaultNext.isDateOnly)
        #expect(try SHAFTJSON.decoder().decode(WorkNext.self, from: SHAFTJSON.encoder().encode(defaultNext)) == defaultNext)
        let timed = WorkNext(at: noon)
        #expect(!timed.isDateOnly)
        let works = [WorkEntry(instance: "example", row: WorkRow(id: "day", title: "Day", state: "scheduled", next: restored)),
                     WorkEntry(instance: "example", row: WorkRow(id: "timed", title: "Timed", state: "scheduled", next: timed)),
                     WorkEntry(instance: "example", row: WorkRow(id: "tomorrow", title: "Tomorrow", state: "scheduled", next: WorkNext(at: tomorrow)))]
        let sections = WorkPage.sections(works: works, waiting: [], live: [], routines: [], fallbackPromises: [],
            upkeep: [], upkeepCount: 0, instance: nil, query: "", now: noon)
        #expect(sections.scheduled.map(\.row.id) == ["timed", "day", "tomorrow"])
        let promise = try decoder.decode(WorkPromise.self, from: Data(#"{"id":"p1","promise":"Check figures","due":"2026-12-28"}"#.utf8))
        #expect(promise.asCommitmentPromise.due == raw)
    }

    @Test func onlyItemsAnInstanceWaitsOnAppearInWorkWaiting() {
        let reminder = WaitingItem(kind: "reminder", itemID: "r", instance: "example", title: "Call back")
        let meeting = WaitingItem(kind: "meeting", itemID: "m", instance: nil, title: "Planning", detail: "1 voice to name")
        let unknown = WaitingItem(kind: "new_kind", itemID: "x", instance: "other", title: "New item")

        func sections(_ items: [WaitingItem], instance: String? = nil, query: String = "") -> WorkSections {
            WorkPage.sections(works: [], waiting: items, live: [], routines: [], fallbackPromises: [],
                              upkeep: [], upkeepCount: 0, instance: instance, query: query)
        }

        #expect(sections([reminder]).isEmpty)
        #expect(!sections([meeting]).isEmpty)
        let mixed = sections([reminder, meeting, unknown])
        #expect(mixed.waiting == [.item(unknown, work: nil)])
        #expect(mixed.meetings == [.item(meeting, work: nil)])
        let filtered = sections([meeting, unknown], instance: "example", query: "voice")
        #expect(filtered.meetings == mixed.meetings)
        #expect(filtered.waiting.isEmpty)
        #expect(sections([meeting], query: "missing").isEmpty)
    }

    @Test func waitingWorkIsNotListedTwice() throws {
        let linked = WorkRow(id: "w-1", title: "Contract reply", state: "waiting",
                             change: "Draft ready", next: WorkNext(text: "Next check"), changed: true)
        let unmatched = WorkRow(id: "w-2", title: "Orphan waiting work", state: "waiting",
                                change: "Needs answer", changed: false)
        let skew = WorkRow(id: "w-3", title: "Skewed work", state: "open", change: "Touched")
        let item1 = WaitingItem(kind: "draft", itemID: "d1", instance: "example", title: "Subject",
                                work: WorkRef(id: "w-1", title: "Contract reply"))
        let item3 = WaitingItem(kind: "ask", itemID: "a3", instance: "example", title: "Question",
                                work: WorkRef(id: "w-3", title: "Skewed work"))

        let sections = WorkPage.sections(
            works: [linked, unmatched, skew].map { WorkEntry(instance: "example", row: $0) },
            waiting: [item1, item3],
            live: [],
            routines: [],
            fallbackPromises: [],
            upkeep: [],
            upkeepCount: 0,
            instance: nil,
            query: "",
            now: Self.now
        )

        // Waiting has both waiting items plus the one unmatched waiting work; w-1 and w-3 are never duplicated.
        #expect(sections.waiting.count == 3)
        if case .item(let w, let matched) = sections.waiting[0] {
            #expect(w.id == "draft:d1" && matched?.row.id == "w-1" && matched?.row.changed == true)
        } else {
            Issue.record("Expected waiting item first")
        }
        if case .work(let entry) = sections.waiting[2] {
            #expect(entry.row.id == "w-2")
        } else {
            Issue.record("Expected unmatched waiting work third")
        }
        #expect(sections.inProgress.isEmpty)
        #expect(sections.stuckWorks.isEmpty)
        #expect(sections.open.isEmpty)
        #expect(sections.scheduled.isEmpty)
        #expect(sections.delivered.isEmpty)
    }

    @Test func searchMatchesLinkedWorkAndWaitingFieldsWithoutDuplicates() {
        let work = WorkEntry(instance: "example", row: WorkRow(id: "a", title: "Project",
            next: WorkNext(text: "Tomorrow"), changed: true,
            group: WorkGroupRef(id: "grp-example", name: "Example group")), liveGoal: "Benchmark")
        let item = WaitingItem(kind: "ask", itemID: "q", instance: "example", title: "Question",
                               work: WorkRef(id: "a", title: "Project"))
        let global = WaitingItem(kind: "contact", itemID: "global", instance: nil, title: "Contact")
        for query in ["Tomorrow", "Benchmark", "Question", "Project", "Example group"] {
            let sections = WorkPage.sections(works: [work], waiting: [item, global], live: [], routines: [],
                fallbackPromises: [], upkeep: [], upkeepCount: 0, instance: "example", query: query)
            #expect(sections.waiting.map(\.id) == ["waiting:ask:q"])
            #expect(sections.inProgress.isEmpty)
            #expect(sections.open.isEmpty)
            #expect(sections.changedWorks.map(\.key) == [work.key])
        }
        let sections = WorkPage.sections(works: [work], waiting: [item, global], live: [], routines: [],
            fallbackPromises: [], upkeep: [], upkeepCount: 0, instance: "other", query: "")
        #expect(sections.waiting.map(\.id) == ["waiting:contact:global"])
    }

    @Test func fourOhFourFallbackShowsWaitingPromisesAndRoutinesWithoutError() async throws {
        let waiting = #"{"items":[{"kind":"question","id":"q1","instance":"example","title":"Ship it?","cid":"from"}],"count":1,"by_instance":{"example":1}}"#
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/waiting": return .json(200, waiting)
            case "/app/v1/work/example": return .json(404, #"{"error":{"code":"not_found","message":"Not found."}}"#)
            case "/app/v1/commitments/example": return .json(200, CommitmentsTests.page)
            default: return .json(404, "{}")
            }
        }
        let store = WorkStore(client: server.client)
        await store.refresh(instances: ["example"])
        #expect(store.loaded)
        #expect(store.fallbackInstances == ["example"])
        #expect(store.failures.isEmpty)
        #expect(store.waiting.count == 1)
        #expect(store.fallbackPromises.count == 2)
        #expect(store.routines.count == 3)

        let sections = store.sections(instance: nil, query: "", now: Self.now)
        #expect(sections.waiting.count == 1)
        #expect(sections.failingRoutines.map(\.job.plugin) == ["refresh"])
        #expect(sections.fallbackPromises.map(\.promise.id) == ["c1221-0845-1", "c1216-1930-1"])
        #expect(sections.routines.count == 3)
        server.setAnswer { _ in .json(503, "{}") }
        await store.refresh(instances: ["example"])
        #expect(store.fallbackInstances == ["example"])
        #expect(store.fallbackPromises.count == 2)
        #expect(store.failures["example"] != nil)
    }

    @Test func servedWorkKeepsOtherPromisesSearchableWithoutDuplicateOperatorPromises() async throws {
        let page = #"""
        {"jobs_off":false,"jobs_error":"","commitments_error":"","not_run":[],"changing":[],"jobs":[],
         "commitments":[
           {"id":"operator","promise":"Review report","status":"open","made_to":"operator","criterion":"Report reviewed","self":false},
           {"id":"own","promise":"Weekly check","status":"open","made_to":"self","criterion":"Check recorded","self":true},
           {"id":"other","promise":"Send figures","status":"overdue","made_to":"colleague","criterion":"Figures sent","self":false,
            "group":{"id":"grp-example","name":"Example group"}}]}
        """#
        let server = StubServer { request in
            if request.path == "/app/v1/commitments/example" { return .json(200, page) }
            return .json(200, "{}")
        }
        let store = WorkStore(client: server.client)
        await store.refresh(instances: ["example"])
        #expect(store.fallbackPromises.isEmpty)
        #expect(store.ownPromises.map(\.promise.id) == ["other", "own"])
        let sections = store.sections(instance: "example", query: "Weekly check")
        #expect(sections.ownPromises.map(\.promise.id) == ["own"])
        #expect(!sections.isEmpty && sections.routines.isEmpty)
        #expect(store.sections(instance: nil, query: "Example group").ownPromises.map(\.promise.id) == ["other"])
        #expect(store.sections(instance: "other", query: "Weekly check").isEmpty)
        #expect(store.sections(instance: nil, query: "Review report").ownPromises.isEmpty)
    }

    @Test func promiseGroupsDecodeIndependentlyAndLeniently() throws {
        let json = #"""
        {"id":"w-example","promises":[
          {"id":"p1","group":{"id":"grp-example","name":"Example"}},
          {"id":"p2","group":null}, {"id":"p3","group":"invalid"}, {"id":"p4"}]}
        """#
        let detail = try SHAFTJSON.decoder().decode(WorkDetail.self, from: Data(json.utf8))
        #expect(detail.promises.count == 4)
        #expect(detail.promises.map(\.group?.id) == ["grp-example", nil, nil, nil])
        #expect(detail.promises.first?.asCommitmentPromise.group?.name == "Example")
    }

    @Test func workRefreshCannotEraseGroupRefusal() async throws {
        let gate = WorkReplyGate()
        let server = StubServer { _ in .json(200, "{}") }
        let store = WorkStore(client: server.client)
        await store.refresh(instances: [])
        server.setAnswer { _ in
            var response = StubServer.Response.json(200, "{}")
            response.beforeReply = { await gate.hold() }
            return response
        }
        let refresh = Task { await store.refresh(instances: []) }
        defer { refresh.cancel(); Task { await gate.release() } }
        try #require(await eventually { await gate.entered })
        server.setAnswer { request in
            if request.method == "POST" {
                return .json(409, #"{"error":{"code":"refused","message":"Group refused."}}"#)
            }
            return .json(200, "{}")
        }
        await store.setGroup(instance: "example", work: "promise:p1", group: "grp-example")
        #expect(store.groupError?.message == "Group refused.")
        await gate.release()
        await refresh.value
        #expect(store.groupError?.message == "Group refused.")
        store.dismissGroupError()
        #expect(store.groupError == nil)
    }

    @Test func commitmentsRefreshCannotEraseGroupRefusal() async throws {
        let actionGate = WorkReplyGate()
        let refreshGate = WorkReplyGate()
        let server = StubServer { _ in .json(200, CommitmentsTests.page) }
        let store = CommitmentsStore(client: server.client)
        await store.refresh(instances: ["example"])
        let item = try #require(store.items.first)
        server.setAnswer { request in
            if request.method == "POST" {
                return .json(409, #"{"error":{"code":"refused","message":"Group refused."}}"#)
            }
            var response = StubServer.Response.json(200, CommitmentsTests.page)
            response.beforeReply = { await actionGate.hold() }
            return response
        }
        let action = Task { await store.setGroup(item, group: "grp-example", instances: ["example"]) }
        defer { action.cancel(); Task { await actionGate.release() } }
        try #require(await eventually { await actionGate.entered })
        server.setAnswer { _ in
            var response = StubServer.Response.json(200, CommitmentsTests.page)
            response.beforeReply = { await refreshGate.hold() }
            return response
        }
        let refresh = Task { await store.refresh(instances: ["example"]) }
        defer { refresh.cancel(); Task { await refreshGate.release() } }
        try #require(await eventually { await refreshGate.entered })
        await actionGate.release()
        await action.value
        #expect(store.groupError?.message == "Group refused.")
        await refreshGate.release()
        await refresh.value
        #expect(store.groupError?.message == "Group refused.")
        store.dismissGroupError()
        #expect(store.groupError == nil)
    }

    @Test func seenMarksClearChangedFlagAndSendExpectedPayloads() async throws {
        let server = StubServer { request in
            switch (request.method, request.path) {
            case ("GET", "/app/v1/waiting"): return .json(200, #"{"items":[],"count":0,"by_instance":{}}"#)
            case ("GET", "/app/v1/work/example"): return .json(200, Self.fullList)
            case ("GET", "/app/v1/commitments/example"): return .json(200, #"{"jobs_off":false,"jobs_error":"","commitments_error":"","not_run":[],"changing":[],"jobs":[],"commitments":[]}"#)
            case ("POST", "/app/v1/work/example/w-11111111"): return .json(200, #"{"ok":true}"#)
            case ("POST", "/app/v1/work/example"): return .json(200, #"{"ok":true}"#)
            default: return .json(404, "{}")
            }
        }
        let store = WorkStore(client: server.client)
        await store.refresh(instances: ["example"])
        #expect(store.sections(instance: nil, query: "", now: Self.now).changedCount == 3)

        let key = WorkKey(instance: "example", id: "w-11111111")
        #expect(await store.markSeen(key))
        #expect(store.sections(instance: nil, query: "", now: Self.now).changedCount == 2)
        let seenReq = try #require(server.requests.last { $0.method == "POST" && $0.path.hasSuffix("/w-11111111") })
        let seenJSON = try #require(JSONSerialization.jsonObject(with: seenReq.body) as? [String: Any])
        #expect(seenJSON["action"] as? String == "seen")
        #expect((seenJSON["at"] as? String).flatMap(SHAFTJSON.parseStamp) == SHAFTJSON.parseStamp("2026-12-22T18:25:00+01:00"))

        #expect(await store.markAllSeen(instance: "example", now: Self.now))
        #expect(store.sections(instance: nil, query: "", now: Self.now).changedCount == 0)
        let allReq = try #require(server.requests.last { $0.method == "POST" && $0.path == "/app/v1/work/example" })
        let allJSON = try #require(JSONSerialization.jsonObject(with: allReq.body) as? [String: Any])
        #expect(allJSON["action"] as? String == "seen_all")
        #expect((allJSON["at"] as? String).flatMap(SHAFTJSON.parseStamp) == SHAFTJSON.parseStamp("2026-12-22T17:00:00+01:00"))
    }

    @Test func mergeAndStopUpdateStoreAndRespectRefusals() async throws {
        let server = StubServer { request in
            switch (request.method, request.path) {
            case ("GET", "/app/v1/waiting"): return .json(200, #"{"items":[],"count":0,"by_instance":{}}"#)
            case ("GET", "/app/v1/work/example"): return .json(200, Self.fullList)
            case ("GET", "/app/v1/commitments/example"): return .json(200, #"{"jobs_off":false,"jobs_error":"","commitments_error":"","not_run":[],"changing":[],"jobs":[],"commitments":[]}"#)
            case ("GET", "/app/v1/work/example/w-44444444"):
                return .json(200, #"{"id":"w-44444444","title":"Book shortlist","why":"Weekly","state":"scheduled","change":"","events":[],"results":[],"promises":[],"chats":[],"stopped":false}"#)
            case ("POST", "/app/v1/work/example/w-33333333"):
                let body = (try? JSONSerialization.jsonObject(with: request.body) as? [String: Any]) ?? [:]
                if body["action"] as? String == "merge", body["into"] as? String == "w-33333333" {
                    return .json(409, #"{"error":{"code":"refused","message":"Cannot merge into itself."}}"#)
                }
                if body["action"] as? String == "merge" {
                    return .json(200, #"{"ok":true,"merged_into":"w-44444444"}"#)
                }
                return .json(200, #"{"ok":true}"#)
            case ("POST", "/app/v1/work/example/w-55555555"):
                return .json(200, #"{"ok":true}"#)
            default: return .json(404, "{}")
            }
        }
        let store = WorkStore(client: server.client)
        await store.refresh(instances: ["example"])
        let stuck = WorkKey(instance: "example", id: "w-33333333")
        let delivered = WorkKey(instance: "example", id: "w-55555555")

        // Refused self-merge preserves state and surfaces the server message.
        #expect(await store.merge(stuck, into: "w-33333333") == nil)
        #expect(store.actionError == "Cannot merge into itself.")
        #expect(store.works.contains { $0.key == stuck })

        #expect(store.works.contains { $0.key == delivered })
    }

    @Test func detailRaceAndRedirectUseFullKey() async throws {
        let gate = WorkReplyGate()
        let server = StubServer { request in
            if request.path == "/app/v1/work/one/shared" {
                var response = StubServer.Response.json(200, #"{"id":"shared","title":"Old"}"#)
                response.beforeReply = { await gate.hold() }
                return response
            }
            return .json(200, #"{"id":"resolved","title":"New"}"#, headers: ["ETag": "new"])
        }
        let store = WorkStore(client: server.client)
        let old = Task { await store.loadDetail(WorkKey(instance: "one", id: "shared")) }
        defer { old.cancel(); Task { await gate.release() } }
        try #require(await eventually { await gate.entered })
        await store.loadDetail(WorkKey(instance: "two", id: "shared"))
        await gate.release()
        await old.value
        #expect(store.detailKey == WorkKey(instance: "two", id: "resolved"))
        #expect(store.detail?.row.title == "New")
    }

    @Test(arguments: [200, 404, 409, 500])
    func closingWaitIsOptimisticAndRestoresOnlyOnFailure(status: Int) async throws {
        let gate = WorkReplyGate()
        let server = StubServer { request in
            request.path == "/app/v1/work/example"
                ? .json(200, Self.waitsList, headers: ["ETag": "before-close"])
                : .json(200, "{}")
        }
        let store = WorkStore(client: server.client)
        await store.refresh(instances: ["example"])
        let item = try #require(store.sections(instance: nil, query: "").waits.first)
        server.setAnswer { request in
            if request.path == "/app/v1/waits/example/close", request.method == "POST" {
                let body = status == 200 ? #"{"ok":true}"# : #"{"error":{"code":"refused","message":"Close failed"}}"#
                var response = StubServer.Response.json(status, body)
                response.beforeReply = { await gate.hold() }
                return response
            }
            return request.path == "/app/v1/work/example" ? .json(200, #"{"waits":[]}"#) : .json(200, "{}")
        }

        let mutation = Task { await store.closeWait(item.key) }
        defer { mutation.cancel(); Task { await gate.release() } }
        try #require(await eventually { await gate.entered })
        #expect(store.sections(instance: nil, query: "").waits.isEmpty)
        let post = try #require(server.requests.last { $0.method == "POST" })
        #expect(post.json as? [String: String] == ["id": "wait-1"])
        await gate.release()
        #expect(await mutation.value == (status != 500))
        let rows = store.sections(instance: nil, query: "").waits
        if status == 500 {
            #expect(rows == [item])
            #expect(store.actionError == "Close failed")
        } else {
            #expect(rows.isEmpty)
            #expect(store.actionError == nil)
            let reads = server.requests.filter { $0.path == "/app/v1/work/example" }
            #expect(reads.count == 2)
            #expect(reads.last?.header("If-None-Match") == nil)
        }
    }

    @Test(arguments: [false, true])
    func staleWorkRefreshCannotResurrectClosedWait(duringPost: Bool) async throws {
        let postGate = WorkReplyGate()
        let readGate = WorkReplyGate()
        defer { Task { await postGate.release(); await readGate.release() } }
        let server = StubServer { request in
            request.path == "/app/v1/work/example" ? .json(200, Self.waitsList) : .json(200, "{}")
        }
        let store = WorkStore(client: server.client)
        await store.refresh(instances: ["example"])
        let item = try #require(store.sections(instance: nil, query: "").waits.first)
        server.setAnswer { request in
            switch request.path {
            case "/app/v1/waits/example/close":
                var response = StubServer.Response.json(200, #"{"ok":true}"#)
                response.beforeReply = { await postGate.hold() }
                return response
            case "/app/v1/work/example":
                var response = StubServer.Response.json(200, Self.waitsList)
                response.beforeReply = { await readGate.hold() }
                return response
            default:
                return .json(200, "{}")
            }
        }

        let mutation: Task<Bool, Never>
        let stale: Task<Void, Never>
        if duringPost {
            mutation = Task { await store.closeWait(item.key) }
            try #require(await eventually { await postGate.entered })
            stale = Task { await store.refresh(instances: ["example"]) }
        } else {
            stale = Task { await store.refresh(instances: ["example"]) }
            try #require(await eventually { await readGate.entered })
            mutation = Task { await store.closeWait(item.key) }
        }
        defer {
            mutation.cancel()
            stale.cancel()
        }
        try #require(await eventually { await postGate.entered })
        try #require(await eventually { await readGate.entered })
        if duringPost {
            await readGate.release()
            await stale.value
            #expect(store.sections(instance: nil, query: "").waits.isEmpty)
        }

        server.setAnswer { _ in .json(200, "{}") }
        await postGate.release()
        #expect(await mutation.value)
        await readGate.release()
        await stale.value
        #expect(store.sections(instance: nil, query: "").waits.isEmpty)
    }

    @Test func waitingRefreshDuringMutationCannotResurrectItem() async throws {
        let gate = WorkReplyGate()
        let item = #"{"items":[{"kind":"question","id":"q","title":"Question"}]}"#
        let server = StubServer { _ in .json(200, item) }
        let store = WorkStore(client: server.client)
        await store.refresh(instances: [])
        server.setAnswer { request in
            if request.method == "POST" {
                var response = StubServer.Response.json(200, #"{"ignored":1,"skipped":[]}"#)
                response.beforeReply = { await gate.hold() }
                return response
            }
            return .json(200, item)
        }
        let mutation = Task { await store.ignoreWaiting(.questions(["q"])) }
        defer { mutation.cancel(); Task { await gate.release() } }
        try #require(await eventually { await gate.entered })
        await store.refresh(instances: [])
        #expect(store.waiting.isEmpty)
        server.setAnswer { _ in .json(200, #"{"items":[]}"#) }
        await gate.release()
        #expect(await mutation.value)
        #expect(store.waiting.isEmpty)
    }

    @Test func waitingReadStartedBeforeMutationCannotApplyAfterIt() async throws {
        let gate = WorkReplyGate()
        let item = #"{"items":[{"kind":"question","id":"q","title":"Question"}]}"#
        let server = StubServer { _ in .json(200, item) }
        let store = WorkStore(client: server.client)
        await store.refresh(instances: [])
        server.setAnswer { _ in
            var response = StubServer.Response.json(200, item)
            response.beforeReply = { await gate.hold() }
            return response
        }
        let stale = Task { await store.refresh(instances: []) }
        defer { stale.cancel(); Task { await gate.release() } }
        try #require(await eventually { await gate.entered })
        server.setAnswer { request in
            request.method == "POST"
                ? .json(200, #"{"ignored":1,"skipped":[]}"#)
                : .json(200, #"{"items":[]}"#)
        }
        #expect(await store.ignoreWaiting(.questions(["q"])))
        #expect(store.waiting.isEmpty)
        await gate.release()
        await stale.value
        #expect(store.waiting.isEmpty)
    }

    @Test func searchedSeenUsesSingleActionsAndInstanceScope() async throws {
        let server = StubServer { request in
            if request.method == "POST" { return .json(200, #"{"ok":true}"#) }
            if request.path.hasPrefix("/app/v1/work/") { return .json(200, Self.fullList) }
            return .json(200, "{}")
        }
        let store = WorkStore(client: server.client)
        await store.refresh(instances: ["example", "other"])
        #expect(await store.markAllSeen(instance: "example", query: "digest", now: Self.now))
        let posts = server.requests.filter { $0.method == "POST" }
        #expect(posts.map(\.path) == ["/app/v1/work/example/w-22222222"])
        #expect(posts.first?.json?["action"] as? String == "seen")
        #expect((posts.first?.json?["at"] as? String).flatMap(SHAFTJSON.parseStamp) == SHAFTJSON.parseStamp("2026-12-22T17:00:00+01:00"))
        #expect(store.sections(instance: "other", query: "", now: Self.now).changedCount == 3)
        #expect(store.sections(instance: "example", query: "", now: Self.now).changedCount == 2)
        #expect(await store.markAllSeen(instance: nil, query: "", now: Self.now))
        let bulk = server.requests.filter { $0.method == "POST" && $0.json?["action"] as? String == "seen_all" }
        #expect(bulk.map(\.path) == ["/app/v1/work/example", "/app/v1/work/other"])
        #expect(bulk.allSatisfy {
            ($0.json?["at"] as? String).flatMap(SHAFTJSON.parseStamp) == SHAFTJSON.parseStamp("2026-12-22T18:25:00+01:00")
        })
        #expect(store.sections(instance: nil, query: "", now: Self.now).changedCount == 0)
    }

    @Test func detailSeenUsesDisplayedStampAndRequiresSelection() async throws {
        let server = StubServer { request in
            if request.method == "POST" { return .json(200, #"{"ok":true}"#) }
            if request.path.hasSuffix("/w-11111111") {
                return .json(200, #"{"id":"w-11111111","at":"2026-12-22T18:00:00+01:00","changed":true}"#)
            }
            if request.path == "/app/v1/work/example" { return .json(200, Self.fullList) }
            return .json(200, "{}")
        }
        let store = WorkStore(client: server.client)
        await store.refresh(instances: ["example"])
        let key = WorkKey(instance: "example", id: "w-11111111")
        let shown = SHAFTJSON.parseStamp("2026-12-22T18:00:00+01:00")!
        #expect(!(await store.markDetailSeen(key, at: shown)))
        await store.loadDetail(key)
        #expect(await store.markDetailSeen(key, at: shown))
        #expect(store.works.first { $0.key == key }?.row.changed == true)
        store.clearDetail()
        #expect(!(await store.markDetailSeen(key, at: shown)))
        let posts = server.requests.filter { $0.method == "POST" }
        #expect(posts.count == 1)
        #expect((posts.first?.json?["at"] as? String).flatMap(SHAFTJSON.parseStamp) == shown)
    }

    private nonisolated static func emptyWorkReply(_ request: StubServer.Request) -> StubServer.Response {
        if request.path.hasPrefix("/app/v1/commitments/") {
            return .json(200, #"{"jobs_off":false,"jobs":[],"not_run":[],"changing":[],"jobs_error":"","commitments":[],"commitments_error":""}"#)
        }
        return .json(200, "{}")
    }

    @Test(arguments: ["/app/v1/work/example", "/app/v1/commitments/example"])
    func emptyWaitingDoesNotConfirmBeforeOtherSources(heldPath: String) async throws {
        let gate = WorkReplyGate()
        let server = StubServer { request in
            var response = Self.emptyWorkReply(request)
            if request.path == heldPath { response.beforeReply = { await gate.hold() } }
            return response
        }
        let store = WorkStore(client: server.client)
        let refresh = Task { await store.refresh(instances: ["example"]) }
        defer { refresh.cancel(); Task { await gate.release() } }
        try #require(await eventually {
            await gate.entered && store.state(instance: nil, instances: []).confirmed
        })
        #expect(store.sections(instance: nil, query: "").isEmpty)
        #expect(!store.loaded)
        #expect(!store.state(instance: nil).confirmed)
        #expect(store.state(instance: nil).updating)
        let heldSource: WorkLoadSource = heldPath.contains("/commitments/") ? .routines : .upkeep
        #expect(!store.state(instance: "example", source: heldSource).confirmed)

        await gate.release()
        await refresh.value
        #expect(store.state(instance: nil).confirmed)
        #expect(!store.state(instance: nil).updating)
    }

    @Test(arguments: [false, true])
    func cachedWaitingAndEmptyWorkAreProvisional(cacheEmptyWork: Bool) async throws {
        let folder = try temporaryFolder("work-cache")
        defer { try? FileManager.default.removeItem(at: folder) }
        let cache = ResponseCache(directory: folder)
        let waiting = #"{"items":[{"kind":"question","id":"q","title":"Cached question"}]}"#
        await cache.store(Data(waiting.utf8), etag: "waiting-v1", for: "/app/v1/waiting")
        if cacheEmptyWork {
            await cache.store(Data(#"{"works":[]}"#.utf8), etag: "work-v1", for: "/app/v1/work/example")
        }
        let waitingGate = WorkReplyGate()
        let workGate = WorkReplyGate()
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/waiting":
                var response: StubServer.Response = request.header("If-None-Match") == "waiting-v1" ? .notModified : .json(200, "{}")
                response.beforeReply = { await waitingGate.hold() }
                return response
            case "/app/v1/work/example":
                var response: StubServer.Response = request.header("If-None-Match") == "work-v1" ? .notModified : .json(200, "{}")
                response.beforeReply = { await workGate.hold() }
                return response
            default: return Self.emptyWorkReply(request)
            }
        }
        let client = APIClient(credential: server.credential, session: server.session, cache: cache)
        let store = WorkStore(client: client)
        let refresh = Task { await store.refresh(instances: ["example"]) }
        defer {
            refresh.cancel()
            Task { await waitingGate.release(); await workGate.release() }
        }
        try #require(await eventually {
            let waitingEntered = await waitingGate.entered
            let workEntered = await workGate.entered
            return waitingEntered && workEntered
        })
        #expect(store.waiting.map(\.title) == ["Cached question"])
        #expect(store.works.isEmpty)
        #expect(!store.state(instance: nil, instances: []).confirmed)
        #expect(!store.state(instance: "example", source: .upkeep).confirmed)
        #expect(!store.state(instance: nil).confirmed)
        #expect(store.state(instance: nil).updating)
        #expect(server.requests.first { $0.path == "/app/v1/work/example" }?.header("If-None-Match")
                == (cacheEmptyWork ? "work-v1" : nil))
        await waitingGate.release()
        await workGate.release()
        await refresh.value
        #expect(store.state(instance: nil).confirmed)
        #expect(store.waiting.map(\.title) == ["Cached question"])
    }

    @Test(arguments: ["/app/v1/waiting", "/app/v1/work/example", "/app/v1/commitments/example"])
    func failedSourceStopsUpdatingAndManualRefreshRecovers(failedPath: String) async {
        let server = StubServer { request in
            request.path == failedPath ? .json(503, "{}") : Self.emptyWorkReply(request)
        }
        let store = WorkStore(client: server.client)
        await store.refresh(instances: ["example"])
        let state = store.state(instance: nil)
        #expect(state.hasFailure)
        #expect(!state.confirmed)
        #expect(!state.updating)
        #expect(!store.loaded)
        #expect(!store.isRefreshing)

        server.setAnswer { Self.emptyWorkReply($0) }
        await store.refresh(instances: ["example"], manual: true)
        #expect(store.state(instance: nil).confirmed)
        #expect(!store.state(instance: nil).hasFailure)
    }

    @Test func theSameFailureOfBothReadsIsSaidOnce() async {
        let server = StubServer { request in
            request.path == "/app/v1/waiting" ? .json(200, "{}")
                : .json(500, #"{"error":{"code":"internal","message":"The index is unreadable."}}"#)
        }
        let store = WorkStore(client: server.client)
        await store.refresh(instances: ["example"])
        #expect(store.state(instance: nil).failures == ["example": "The index is unreadable."])
    }

    @Test func oldServerNotFoundConfirmsAnEmptyScope() async {
        let server = StubServer { _ in .json(404, "{}") }
        let store = WorkStore(client: server.client)
        await store.refresh(instances: ["example"])
        #expect(store.state(instance: nil).confirmed)
        #expect(store.state(instance: "example", source: .routines).confirmed)
        #expect(store.state(instance: "example", source: .upkeep).confirmed)
        #expect(store.fallbackInstances == ["example"])
        #expect(store.sections(instance: nil, query: "").isEmpty)
    }

    @Test func cachedCommitmentsAreVisibleBeforeNotModifiedConfirmsThem() async throws {
        let folder = try temporaryFolder("work-routines-cache")
        defer { try? FileManager.default.removeItem(at: folder) }
        let cache = ResponseCache(directory: folder)
        let path = "/app/v1/commitments/example"
        let server = StubServer { request in
            request.path == path ? .json(200, CommitmentsTests.page, headers: ["ETag": "routines-v1"]) : .json(200, "{}")
        }
        let client = APIClient(credential: server.credential, session: server.session, cache: cache)
        await WorkStore(client: client).refresh(instances: ["example"])
        #expect(await cache.load(path)?.etag == "routines-v1")

        let gate = WorkReplyGate()
        server.setAnswer { request in
            guard request.path == path else { return .json(200, "{}") }
            var response = StubServer.Response.notModified
            response.beforeReply = { await gate.hold() }
            return response
        }
        let store = WorkStore(client: client)
        let refresh = Task { await store.refresh(instances: ["example"]) }
        defer { refresh.cancel(); Task { await gate.release() } }
        try #require(await eventually { await gate.entered })
        #expect(store.routines.count == 3)
        #expect(store.hasCachedRoutines(instance: "example", instances: ["example"]))
        #expect(store.state(instance: "example", source: .routines).updating)
        #expect(!store.state(instance: nil).confirmed)
        #expect(server.requests.last { $0.path == path }?.header("If-None-Match") == "routines-v1")
        await gate.release()
        await refresh.value
        #expect(store.state(instance: nil).confirmed)
        #expect(!store.hasCachedRoutines(instance: "example", instances: ["example"]))
        #expect(store.routines.count == 3)
    }

    @Test(arguments: [false, true])
    func newInstanceIsUnconfirmedWithoutBlockingTheExistingInstance(readded: Bool) async throws {
        let server = StubServer { Self.emptyWorkReply($0) }
        let store = WorkStore(client: server.client)
        if readded { await store.refresh(instances: ["example", "other"]) }
        await store.refresh(instances: ["example"])
        #expect(store.state(instance: nil).confirmed)
        #expect(!store.state(instance: nil, instances: ["example", "other"]).confirmed)
        let gate = WorkReplyGate()
        server.setAnswer { request in
            var response = Self.emptyWorkReply(request)
            if request.path == "/app/v1/work/other" { response.beforeReply = { await gate.hold() } }
            return response
        }
        let refresh = Task { await store.refresh(instances: ["example", "other"]) }
        defer { refresh.cancel(); Task { await gate.release() } }
        try #require(await eventually { await gate.entered })
        #expect(store.state(instance: "example").confirmed)
        #expect(!store.state(instance: "example").updating)
        #expect(!store.state(instance: "other").confirmed)
        #expect(store.state(instance: nil).updating)
        await gate.release()
        await refresh.value
        #expect(store.state(instance: nil).confirmed)
    }

    @Test func cancelledRefreshClearsRefreshingAndCanFetchCommitmentsAgain() async throws {
        let gate = WorkReplyGate()
        let server = StubServer { request in
            var response = Self.emptyWorkReply(request)
            if request.path == "/app/v1/commitments/example" { response.beforeReply = { await gate.hold() } }
            return response
        }
        let store = WorkStore(client: server.client)
        let refresh = Task { await store.refresh(instances: ["example"]) }
        defer { refresh.cancel(); Task { await gate.release() } }
        try #require(await eventually { await gate.entered })
        #expect(store.isRefreshing)
        refresh.cancel()
        await gate.release()
        await refresh.value
        #expect(!store.isRefreshing)
        #expect(!store.state(instance: "example", source: .routines).confirmed)
        await store.refresh(instances: ["example"])
        #expect(store.state(instance: nil).confirmed)
    }

    @Test func pollingAppliesWorkBeforeCommitmentsAndRefreshesDetailConditionally() async throws {
        let gate = WorkReplyGate()
        let server = StubServer { request in
            if request.path == "/app/v1/commitments/example" {
                var response = StubServer.Response.json(200, CommitmentsTests.page)
                response.beforeReply = { await gate.hold() }
                return response
            }
            if request.path == "/app/v1/work/example/a" {
                if request.header("If-None-Match") == "detail-v1" { return .notModified }
                return .json(200, #"{"id":"a","title":"Detail"}"#, headers: ["ETag":"detail-v1"])
            }
            if request.path == "/app/v1/work/example" {
                return .json(200, #"{"works":[{"id":"a","title":"Work"}]}"#)
            }
            return .json(200, #"{"items":[{"kind":"question","id":"q","title":"Question"}]}"#)
        }
        let store = WorkStore(client: server.client)
        await store.loadDetail(WorkKey(instance: "example", id: "a"))
        let refresh = Task { await store.refresh(instances: ["example"]) }
        defer { refresh.cancel(); Task { await gate.release() } }
        try #require(await eventually {
            await gate.entered && store.works.count == 1 && store.waiting.count == 1
        })
        await gate.release()
        await refresh.value
        await store.refresh(instances: ["example"])
        #expect(store.detail?.row.title == "Detail")
        #expect(server.requests.filter { $0.path == "/app/v1/work/example/a" }.map { $0.header("If-None-Match") } == [nil, "detail-v1", "detail-v1"])
        #expect(server.requests.filter { $0.path == "/app/v1/commitments/example" }.count == 1)
        await store.refresh(instances: ["example"], manual: true)
        #expect(server.requests.filter { $0.path == "/app/v1/commitments/example" }.count == 2)
    }

    @Test func artifactFactsNormalizePathToSlug() throws {
        let fact = try SHAFTJSON.decoder().decode(WorkFact.self, from: Data(#"{"kind":"artifact","ref":"notes/artifacts/summary/index.html"}"#.utf8))
        #expect(fact.ref == "summary")
        #expect(WorkFact(kind: "artifact", ref: "notes/artifacts/summary").ref == "summary")
        #expect(WorkFact(kind: "artifact", ref: "summary").ref == "summary")
    }

    /// Bug: All work said "No work yet" of a server that has no work list to ask.
    @Test func historyOfAnOlderServerIsNotEmpty() async throws {
        let server = StubServer { _ in .json(404, #"{"error":{"code":"not_found","message":"Nothing at this path"}}"#) }
        let store = WorkStore(client: server.client)
        await store.refresh(instances: ["example"])
        await #expect(throws: (any Error).self) { try await store.history(instances: ["example"]) }
    }

    @Test func historyRequestsAllAndSortsStoppedRows() async throws {
        let server = StubServer { request in
            guard request.query("all") == "1" else { return .json(400, "{}") }
            return .json(200, #"{"works":[{"id":"old","at":"2026-12-21T12:00:00Z","stopped":true},{"id":"new","at":"2026-12-22T12:00:00Z"}]}"#)
        }
        let store = WorkStore(client: server.client)
        #expect(server.requests.isEmpty)
        let rows = try await store.history(instances: ["example"])
        #expect(rows.map(\.row.id) == ["new", "old"])
        #expect(rows.last?.row.stopped == true)
        #expect(server.requests.map { $0.query("all") } == ["1"])
    }

    @Test func savedWaitingAndCommitmentsTabsMigrateToWork() throws {
        let suite = "WorkTests.tabs.\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }

        let initial = WorkspaceTabs(defaults: defaults, key: "tabs")
        initial.open(.place("waiting"), title: "Waiting for You")
        initial.open(.place("commitments"), title: "Commitments")
        initial.open(.place("calendar"), title: "Calendar")
        initial.select("place:commitments")

        let reloaded = WorkspaceTabs(defaults: defaults, key: "tabs")
        #expect(reloaded.tabs.map(\.content) == [.place("work"), .place("calendar")])
        #expect(reloaded.tabs.first?.title == "Work")
        #expect(reloaded.selected == "place:work")
    }

    @Test func demoServerAnswersWorkWaitingAndCommitmentsRoutes() async throws {
        let folder = try temporaryFolder("demo-work")
        defer { try? FileManager.default.removeItem(at: folder) }
        let session = SHAFTSession(
            pairing: PairingStore(store: MemoryCredentialStore()),
            outbox: try Outbox(directory: folder.appending(path: "outbox")),
            drafts: DraftStore(directory: folder.appending(path: "drafts"))
        )
        session.startDemo()
        defer { session.leaveDemo() }
        let client = try #require(session.store?.client)

        let store = WorkStore(client: client)
        await store.refresh(instances: ["tundra", "wisp", "ada"])
        #expect(store.loaded && store.fallbackInstances.isEmpty && store.failures.isEmpty)
        let sections = store.sections(instance: nil, query: "")
        #expect(sections.waiting.count == 3)
        #expect(sections.meetings.count == 1)
        #expect(!sections.inProgress.isEmpty)
        #expect(!sections.stuckWorks.isEmpty)
        #expect(!sections.failingRoutines.isEmpty)
        #expect(!sections.scheduled.isEmpty)
        #expect(!sections.delivered.isEmpty)
        #expect(!sections.routines.isEmpty)
        #expect(sections.upkeepCount > 0)

        let wait = try #require(sections.waits.first)
        #expect(wait.instance == "tundra")
        #expect(await store.closeWait(wait.key))
        #expect(store.sections(instance: nil, query: "").waits.isEmpty)

        // Detail, seen, merge, and stop all work end-to-end against DemoServer.
        let buildKey = WorkKey(instance: "tundra", id: "w-build01")
        await store.loadDetail(buildKey)
        #expect(store.detail?.id == "w-build01")
        #expect(store.detail?.results.isEmpty == false)
        let group = try #require(store.groups(for: buildKey.instance).first)
        let promise = try #require(store.detail?.promises.first)
        await store.setGroup(instance: buildKey.instance, work: "promise:\(promise.id)", group: group.id)
        #expect(store.groupError == nil)
        #expect(store.promiseGroup(instance: buildKey.instance, id: promise.id) == group)
        #expect(store.works.first { $0.key == buildKey }?.row.group == group)
        #expect(store.detail?.row.group == group)
        #expect(store.detail?.promises.first?.group == group)
        let stamp = try #require(store.detail?.row.at)
        #expect(await store.markSeen(buildKey, at: stamp.addingTimeInterval(-1)))
        #expect(store.detail?.row.changed == true)
        #expect(await store.markSeen(buildKey, at: stamp))
        #expect(store.detail?.row.changed == false)
        let stopped = WorkKey(instance: "tundra", id: "w-bench03")
        await store.loadDetail(stopped)
        #expect(store.detailKey == stopped)
        #expect(await store.stop(stopped))
        #expect(store.detail == nil && store.detailKey == nil)
        #expect(!store.works.contains { $0.key == stopped })
        let history = try await store.history(instances: ["tundra"])
        #expect(history.first { $0.key == stopped }?.row.stopped == true)
        #expect(await store.follow(stopped))
        #expect(store.works.contains { $0.key == stopped })
        await store.loadDetail(stopped)
        #expect(await store.merge(stopped, into: buildKey.id) == buildKey)
        #expect(!store.works.contains { $0.key == stopped })
        #expect(store.detailKey == buildKey && store.detail?.id == buildKey.id)
        let waiting = try #require(store.waiting.first { $0.work?.id == "w-cache02" })
        #expect(await store.ignoreWaiting(.items([waiting.id])))
        #expect(store.works.first { $0.row.id == "w-cache02" }?.row.state == "open")
        let cacheKey = WorkKey(instance: buildKey.instance, id: "w-cache02")
        let build = try await client.workDetail(buildKey.instance, id: buildKey.id)
        let cache = try await client.workDetail(cacheKey.instance, id: cacheKey.id)
        guard case .value(let buildDetail, _) = build, case .value(let cacheDetail, _) = cache else {
            Issue.record("Demo details missing")
            return
        }
        #expect(await store.merge(buildKey, into: cacheKey.id) == cacheKey)
        await store.loadDetail(cacheKey)
        #expect(store.detail?.promises.map(\.id) == (buildDetail.promises + cacheDetail.promises).map(\.id))
        #expect(Set(store.detail?.results.map(\.ref) ?? []) == Set((buildDetail.results + cacheDetail.results).map(\.ref)))
        #expect(store.detail?.chats.count == 1)

    }

    @Test func closedAndClosableDecodeLenientlyAndRoundTripThroughDetail() throws {
        let decoder = SHAFTJSON.decoder()
        let withClosed = #"""
        {
          "id": "w-closed",
          "title": "Finished work",
          "state": "delivered",
          "closed": {"at": "2026-12-22T18:00:00+01:00", "by": "operator", "why": "Handled"},
          "closable": false,
          "events": [],
          "results": [],
          "promises": [],
          "chats": [],
          "stopped": false
        }
        """#
        let detail = try decoder.decode(WorkDetail.self, from: Data(withClosed.utf8))
        #expect(detail.row.closed == WorkClosed(
            at: SHAFTJSON.parseStamp("2026-12-22T18:00:00+01:00"),
            by: "operator",
            why: "Handled"
        ))
        #expect(detail.row.closable == false)
        let encodedDetail = try SHAFTJSON.encoder().encode(detail)
        let encodedJSON = try #require(JSONSerialization.jsonObject(with: encodedDetail) as? [String: Any])
        #expect(encodedJSON["closable"] as? Bool == false)
        let encodedClosed = try #require(encodedJSON["closed"] as? [String: Any])
        #expect(encodedClosed["by"] as? String == "operator")
        #expect(encodedClosed["why"] as? String == "Handled")
        #expect((encodedClosed["at"] as? String).flatMap(SHAFTJSON.parseStamp) == SHAFTJSON.parseStamp("2026-12-22T18:00:00+01:00"))
        #expect(try decoder.decode(WorkDetail.self, from: encodedDetail) == detail)

        let openClosable = try decoder.decode(
            WorkRow.self,
            from: Data(#"{"id":"w-open","closed":null,"closable":true}"#.utf8)
        )
        #expect(openClosable.closed == nil)
        #expect(openClosable.closable == true)

        let olderServer = try decoder.decode(WorkRow.self, from: Data(#"{"id":"w-old"}"#.utf8))
        #expect(olderServer.closed == nil)
        #expect(olderServer.closable == false)

        let malformedList = #"""
        {
          "works": [
            {"id": "m1", "closed": "yes", "closable": "yes"},
            {"id": "m2", "closed": {}, "closable": 1},
            {"id": "m3", "closed": 42},
            {"id": "m4", "closed": {"at": "not-a-date", "by": "instance", "why": "Done"}}
          ]
        }
        """#
        let malformed = try decoder.decode(InstanceWork.self, from: Data(malformedList.utf8))
        #expect(malformed.works.count == 4)
        #expect(malformed.works[0].closed == nil && malformed.works[0].closable == false)
        #expect(malformed.works[1].closed == nil && malformed.works[1].closable == false)
        #expect(malformed.works[2].closed == nil && malformed.works[2].closable == false)
        #expect(malformed.works[3].closed == WorkClosed(at: nil, by: "instance", why: "Done"))
    }

    @Test func doneAndReopenActionBodiesEncodeExpectedJSON() throws {
        let doneBody = try SHAFTJSON.encoder().encode(WorkAction.done)
        #expect(String(decoding: doneBody, as: UTF8.self) == #"{"action":"done"}"#)
        let reopenBody = try SHAFTJSON.encoder().encode(WorkAction.reopen)
        #expect(String(decoding: reopenBody, as: UTF8.self) == #"{"action":"reopen"}"#)
    }

    @Test func doneAndReopenWorkAgainstDemoServer() async throws {
        let run = DemoServer.start(replyNow: { Date() })
        defer { DemoServer.finish(run.id) }
        let client = APIClient(credential: .init(baseURL: DemoServer.baseURL, device: "demo", secret: "demo",
                                                 name: "demo", login: "demo"), session: run.session)
        let store = WorkStore(client: client)
        await store.refresh(instances: ["tundra", "wisp", "ada"])

        let stuck = WorkKey(instance: "tundra", id: "w-bench03")
        let working = WorkKey(instance: "tundra", id: "w-build01")
        #expect(store.works.first { $0.key == stuck }?.row.closable == true)
        #expect(store.works.first { $0.key == working }?.row.closable == false)

        await store.loadDetail(stuck)
        #expect(store.detailKey == stuck)
        #expect(await store.done(stuck))
        #expect(store.actionError == nil)
        #expect(store.detail == nil && store.detailKey == nil)
        #expect(!store.works.contains { $0.key == stuck })

        let history = try await store.history(instances: ["tundra"])
        let closedEntry = try #require(history.first { $0.key == stuck })
        #expect(closedEntry.row.closed?.by == "operator")
        #expect(closedEntry.row.closed?.at != nil)
        #expect(closedEntry.row.closable == false)

        await store.loadDetail(stuck)
        #expect(store.detail?.row.closed?.by == "operator")
        #expect(await store.reopen(stuck))
        #expect(store.actionError == nil)
        #expect(store.works.contains { $0.key == stuck })
        #expect(store.detail?.row.closed == nil)
        #expect(store.detail?.row.closable == true)

        #expect(!(await store.done(working)))
        #expect(store.actionError != nil)
        #expect(store.works.contains { $0.key == working })
    }

    @Test func doneConflictLeavesRowInPlaceAndSetsActionError() async throws {
        let server = StubServer { request in
            switch (request.method, request.path) {
            case ("GET", "/app/v1/waiting"): return .json(200, #"{"items":[],"count":0,"by_instance":{}}"#)
            case ("GET", "/app/v1/work/example"): return .json(200, Self.fullList)
            case ("GET", "/app/v1/work/example/w-33333333"):
                return .json(200, #"{"id":"w-33333333","title":"Nightly benchmark","state":"stuck","closable":true}"#)
            case ("POST", "/app/v1/work/example/w-33333333"):
                return .json(409, #"{"error":{"code":"refused","message":"Cannot close while waiting on reply."}}"#)
            default: return .json(200, "{}")
            }
        }
        let store = WorkStore(client: server.client)
        await store.refresh(instances: ["example"])
        let stuck = WorkKey(instance: "example", id: "w-33333333")
        await store.loadDetail(stuck)

        #expect(!(await store.done(stuck)))
        #expect(store.actionError == "Cannot close while waiting on reply.")
        #expect(store.works.contains { $0.key == stuck })
        #expect(store.detailKey == stuck)
    }

    @Test func staleRefreshCannotUndoReopen() async throws {
        let gate = WorkReplyGate()
        let server = StubServer { request in
            if request.path == "/app/v1/work/example" {
                return .json(200, #"{"works":[]}"#)
            }
            return .json(200, "{}")
        }
        let store = WorkStore(client: server.client)
        await store.refresh(instances: ["example"])
        server.setAnswer { request in
            if request.path == "/app/v1/work/example" {
                var response = StubServer.Response.json(200, #"{"works":[]}"#)
                response.beforeReply = { await gate.hold() }
                return response
            }
            return .json(200, "{}")
        }
        let stale = Task { await store.refresh(instances: ["example"]) }
        defer { stale.cancel(); Task { await gate.release() } }
        try #require(await eventually { await gate.entered })
        server.setAnswer { request in
            if request.method == "POST", request.path == "/app/v1/work/example/w-1" {
                return .json(200, #"{"ok":true}"#)
            }
            if request.path == "/app/v1/work/example" {
                return .json(200, #"{"works":[{"id":"w-1","title":"Reopened","state":"open","closable":true}]}"#)
            }
            return .json(200, "{}")
        }
        #expect(await store.reopen(WorkKey(instance: "example", id: "w-1")))
        #expect(store.works.map(\.row.id) == ["w-1"])
        await gate.release()
        await stale.value
        #expect(store.works.map(\.row.id) == ["w-1"])
    }

    @Test func demoMeetingIgnoreAndNamingUpdateWaitingAndSidebarCounts() async throws {
        let run = DemoServer.start(replyNow: { Date() })
        defer { DemoServer.finish(run.id) }
        let client = APIClient(credential: .init(baseURL: DemoServer.baseURL, device: "demo", secret: "demo",
                                                 name: "demo", login: "demo"), session: run.session)
        let store = WorkStore(client: client)
        await store.refresh(instances: ["tundra", "wisp", "ada"])
        let meeting = try #require(store.waiting.first { $0.knownKind == .meeting })
        #expect(meeting.voices == 1 && meeting.instance == nil)
        #expect(await store.ignoreWaiting(.items([meeting.id])))
        #expect(!store.waiting.contains { $0.id == meeting.id })
        #expect(try await client.meeting(meeting.itemID).namesLeft == true)
        guard case .value(let left, _) = try await client.instances() else {
            Issue.record("Demo instances missing")
            return
        }
        #expect(left.meetings?.waiting == 0)
        _ = try await client.leaveMeetingUnnamed(meeting.itemID, leave: false)
        await store.refresh(instances: ["tundra", "wisp", "ada"])
        #expect(store.waiting.contains { $0.id == meeting.id })
        _ = try await client.nameMeetingSpeaker(meeting.itemID, label: "S1", name: "Guest")
        await store.refresh(instances: ["tundra", "wisp", "ada"])
        #expect(!store.waiting.contains { $0.id == meeting.id })
        guard case .value(let named, _) = try await client.instances() else {
            Issue.record("Demo instances missing")
            return
        }
        #expect(named.meetings?.waiting == 0)
    }

}


private actor WorkReplyGate {
    private(set) var entered = false
    private var released = false
    private var continuation: CheckedContinuation<Void, Never>?

    func hold() async {
        entered = true
        if released { return }
        await withCheckedContinuation { continuation = $0 }
    }

    func release() {
        released = true
        continuation?.resume()
        continuation = nil
    }
}
