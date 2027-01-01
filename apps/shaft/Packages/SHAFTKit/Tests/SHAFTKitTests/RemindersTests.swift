import Foundation
import Testing
import UserNotifications
@testable import SHAFTKit

/// Reminders (docs/app-api.md "Reminders"): what the list decodes, the push that opens one with Done and Snooze, and
/// what each notification button sends.
struct RemindersTests {
    static let row = #"""
    {"id": "r-20261130-0123abcd", "instance": "wisp", "title": "Renew the passport", "body": "", "due_at":
     "2026-11-30T11:29:00+01:00", "fire_at": "2026-11-30T11:29:00+01:00", "due": true, "status": "open",
     "snoozed_until": null, "notify_operator": true, "created_by": "instance", "created_at": "2026-11-30T11:28:00+01:00",
     "updated_at": "2026-11-30T11:28:00+01:00", "completed_at": null, "completed_by": null, "note": null,
     "source": {"cid": "web-1"}, "rev": 1, "fired_for": "2026-11-30T11:29:00+01:00"}
    """#

    @Test func theListDecodesWithItsCounts() throws {
        let threadedRow = Self.row.replacingOccurrences(of: #""rev": 1"#,
            with: #""rev": 1, "thread_id": "web-3f9a1c0d7e2b4a65""#)
        let json = #"{"reminders": [\#(threadedRow)], "due": 1, "open": 1, "enabled": ["wisp"]}"#
        let answer = try SHAFTJSON.decoder().decode(RemindersResponse.self, from: Data(json.utf8))
        let reminder = try #require(answer.reminders.first)
        #expect(reminder.active && reminder.due && reminder.notifyOperator)
        #expect(reminder.threadId == "web-3f9a1c0d7e2b4a65")
        #expect(reminder.threadInstance == nil)
        #expect(reminder.thread?.instance == "wisp")
        #expect(reminder.thread?.id == reminder.threadId)
        #expect(!answer.canOpenThread)
        #expect((answer.due, answer.open, answer.enabled) == (1, 1, ["wisp"]))
        #expect(answer.undated.isEmpty)
        #expect(answer.undatedOpen == 0)
    }

    @Test func anOwnReminderDecodesTheInstanceItsThreadBelongsTo() throws {
        let json = #"""
        {"reminders": [{"id":"example","instance":null,"thread_id":"thread-1","thread_instance":"example",
                       "title":"Check the list","due":false,"status":"open","notify_operator":true,
                       "created_by":"operator","rev":1}],
         "due":0,"open":1,"enabled":[],"can_open_thread":true}
        """#
        let answer = try SHAFTJSON.decoder().decode(RemindersResponse.self, from: Data(json.utf8))
        let reminder = try #require(answer.reminders.first)
        #expect(answer.canOpenThread)
        #expect(reminder.instance == nil)
        #expect(reminder.threadInstance == "example")
        #expect(reminder.thread?.instance == "example")
        #expect(reminder.thread?.id == "thread-1")
    }

    @Test func aPlaceReminderDecodesItsCircleAndWaitsForArrival() throws {
        let json = #"""
        {"reminders": [], "undated": [
          {"id":"r-20261215-0a1b2c3d","instance":"wisp","title":"Buy milk","due_at":null,"fire_at":null,"due":false,
           "status":"open","notify_operator":false,"created_by":"instance","rev":1,"arrived_at":null,
           "place":{"label":"the shop","latitude":45.4642,"longitude":9.19,"radius_m":200}}],
         "due": 0, "open": 0, "undated_open": 1, "enabled": ["wisp"]}
        """#
        let answer = try SHAFTJSON.decoder().decode(RemindersResponse.self, from: Data(json.utf8))
        let reminder = try #require(answer.undated.first)
        #expect(reminder.place == ReminderPlace(label: "the shop", latitude: 45.4642, longitude: 9.19, radiusM: 200))
        #expect(reminder.waitingForArrival)
        let state = try SHAFTJSON.decoder().decode(LocationState.self, from: Data(#"""
        {"last": null, "instances": ["wisp"], "days": 7,
         "places": [{"id": "r-20261215-0a1b2c3d", "latitude": 45.4642, "longitude": 9.19, "radius_m": 200}]}
        """#.utf8))
        #expect(state.places == [WatchedPlace(id: "r-20261215-0a1b2c3d", latitude: 45.4642, longitude: 9.19,
                                              radiusM: 200)])
        let older = try SHAFTJSON.decoder().decode(LocationState.self,
                                                   from: Data(#"{"last": null, "instances": [], "days": 7}"#.utf8))
        #expect(older.places == nil)
    }

    @Test func waitingMomentLabelsAndUnknownValues() throws {
        let decoder = SHAFTJSON.decoder()
        let base = #"{"id":"example","title":"Pick up the parcel","due":false,"status":"open","notify_operator":true,"created_by":"instance","rev":1"#
        let place = #","place":{"label":"the shop","latitude":1,"longitude":2,"radius_m":200}"#
        func row(_ fields: String) throws -> Reminder {
            try decoder.decode(Reminder.self, from: Data((base + fields + "}").utf8))
        }
        func title(_ reminder: Reminder) throws -> String {
            var title = try #require(reminder.waitingMomentTitle)
            title.locale = Locale(identifier: "en")
            return String(localized: title)
        }

        let departure = try row(place + #","moment":"leave""#)
        #expect(departure.moment == .leave)
        #expect(try title(departure) == "When you leave the shop")
        let car = try row(#","moment":"car","place":null,"due_at":null"#)
        #expect(car.waitingForCar)
        #expect(try title(car) == "When you get in the car")
        let fired = try row(#","moment":"car","due_at":"2026-12-31T12:00:00+01:00""#)
        #expect(fired.waitingMomentTitle == nil)
        for field in ["", #","moment":null"#, #","moment":"train""#, #","moment":42"#] {
            let arrival = try row(place + field)
            #expect(arrival.waitingForArrival)
            #expect(arrival.waitingMomentTitle == nil)
        }
    }

    @MainActor
    @Test func theStoreMergesDatedAndUndatedRowsIntoSections() async throws {
        let json = #"""
        {"reminders": [\#(Self.row),
          {"id":"later","title":"Later","due_at":"2026-11-30T14:00:00+01:00","fire_at":"2026-11-30T14:00:00+01:00",
           "due":false,"status":"open","notify_operator":true,"created_by":"operator","rev":1}],
         "undated": [
          {"id":"snoozed","title":"Snoozed","due_at":null,"fire_at":"2026-11-30T12:00:00+01:00",
           "due":false,"status":"snoozed","notify_operator":true,"created_by":"operator","rev":2},
          {"id":"older","title":"Older","due_at":null,"fire_at":null,"created_at":"2026-11-29T11:00:00+01:00",
           "due":false,"status":"open","notify_operator":true,"created_by":"operator","rev":1},
          {"id":"newer","title":"Newer","due_at":null,"fire_at":null,"created_at":"2026-11-30T11:00:00+01:00",
           "due":false,"status":"open","notify_operator":true,"created_by":"operator","rev":1},
          {"id":"finished","title":"Finished","due_at":null,"fire_at":null,"completed_at":"2026-11-30T10:00:00+01:00",
           "due":false,"status":"done","notify_operator":true,"created_by":"operator","rev":2}],
         "due":1,"open":3,"undated_open":2,"kept":6,"enabled":[]}
        """#
        let answer = try SHAFTJSON.decoder().decode(RemindersResponse.self, from: Data(json.utf8))
        #expect(answer.undatedOpen == 2)
        #expect(answer.undated.map(\.id) == ["snoozed", "older", "newer", "finished"])
        #expect(answer.undated.allSatisfy { $0.dueAt == nil })
        let server = StubServer { _ in .json(200, json) }
        let store = RemindersStore(client: server.client)
        await store.refresh()
        #expect(store.due.map(\.id) == ["r-20261130-0123abcd"])
        #expect(store.upcoming.map(\.id) == ["snoozed", "later"])
        #expect(store.undated.map(\.id) == ["newer", "older"])
        #expect(store.finished.map(\.id) == ["finished"])
        #expect(store.finished.first?.completedAt == SHAFTJSON.parseStamp("2026-11-30T10:00:00+01:00"))
    }

    @Test func aNewReminderWithoutADateOmitsTheDueTime() throws {
        let data = try SHAFTJSON.encoder().encode(NewReminder(title: "Review the checklist", due: nil))
        let object = try #require(JSONSerialization.jsonObject(with: data) as? [String: String])
        #expect(object == ["title": "Review the checklist"])
    }

    @Test func aRowWithoutAThreadIdDecodesAsNil() throws {
        let reminder = try SHAFTJSON.decoder().decode(Reminder.self, from: Data(Self.row.utf8))
        #expect(reminder.threadId == nil)
        #expect(reminder.thread == nil)
    }

    @MainActor
    @Test(arguments: [false, true])
    func openingAThreadPostsOnlyTheRequiredInstanceAndAppliesTheRow(own: Bool) async throws {
        let row = own ? Self.row.replacingOccurrences(of: #""instance": "wisp""#, with: #""instance": null"#) : Self.row
        let changed = row.replacingOccurrences(of: #""rev": 1"#,
            with: #""rev": 1, "thread_id": "thread-1", "thread_instance": "wisp""#)
        let server = StubServer { request in
            if request.method == "GET" {
                return .json(200, #"{"reminders":[\#(row)],"due":1,"open":1,"enabled":[],"can_open_thread":true}"#)
            }
            return .json(200, #"{"reminder":\#(changed),"opened":true}"#)
        }
        let store = RemindersStore(client: server.client)
        await store.refresh()
        #expect(store.canOpenThread)
        let reminder = try #require(store.reminders.first)
        let opened = try #require(await store.openThread(reminder, instance: own ? "wisp" : nil))
        #expect(store.reminders == [opened])
        #expect(opened.thread?.id == "thread-1")
        #expect(opened.thread?.instance == "wisp")
        #expect(server.requests.map(\.method) == ["GET", "POST"])
        let request = try #require(server.requests.last)
        #expect(request.path == "/app/v1/reminders/\(reminder.id)/thread")
        #expect(request.json as? [String: String] == (own ? ["instance": "wisp"] : [:]))
    }

    @MainActor
    @Test func openingARefusedThreadRefreshesAndKeepsTheRefusal() async throws {
        let server = StubServer { request in
            if request.method == "POST" {
                return .json(409, #"{"error":{"code":"refused","message":"Choose an available instance."}}"#)
            }
            return .json(200, #"{"reminders":[\#(Self.row)],"due":1,"open":1,"enabled":[]}"#)
        }
        let store = RemindersStore(client: server.client)
        await store.refresh()
        let reminder = try #require(store.reminders.first)
        #expect(await store.openThread(reminder) == nil)
        #expect(server.requests.map(\.method) == ["GET", "POST", "GET"])
        #expect(store.error == .server(status: 409, error: ServerError(code: "refused", message: "Choose an available instance.")))
        #expect(store.reminders == [reminder])
        #expect(store.working.isEmpty)
    }

    @MainActor
    @Test func theDemoReusesAnOpenReminderThreadAndReplacesItAfterEnding() async throws {
        struct Reply: Decodable {
            let reminder: Reminder
            let opened: Bool
        }
        let run = DemoServer.start(replyNow: { Date() })
        defer { DemoServer.finish(run.id) }
        let client = APIClient(credential: .init(baseURL: DemoServer.baseURL, device: "demo", secret: "demo",
                                                 name: "demo", login: "demo"), session: run.session)
        let store = RemindersStore(client: client)
        await store.refresh()
        #expect(store.canOpenThread)
        let own = try #require(store.reminders.first { $0.instance == nil })
        #expect(own.thread == nil)
        await #expect(throws: APIError.server(status: 400,
                                             error: ServerError(code: "bad_request", message: "Choose an instance for this reminder."))) {
            _ = try await client.reminderThread(own.id)
        }
        let path = "/app/v1/reminders/\(own.id)/thread"
        let body = ["instance": "wisp"]
        let before = try await client.threads("wisp")
        let first: Reply = try await client.post(path, json: body)
        let second: Reply = try await client.post(path, json: body)
        let thread = try #require(first.reminder.thread)
        #expect(first.opened && !second.opened)
        #expect(second.reminder == first.reminder)
        #expect(thread.instance == "wisp")
        let after = try await client.threads(thread.instance)
        #expect(after.threads.count == before.threads.count + 1)
        #expect(after.threads.first { $0.id == thread.id }?.kind == .reminder)
        if case .value(let feed, _) = try await client.feed(thread.instance, cid: thread.id) {
            #expect(feed.content?.items.isEmpty == true)
        } else {
            Issue.record("Expected a full reminder thread feed")
        }
        await store.refresh()
        #expect(store.reminders.first { $0.id == own.id } == first.reminder)
        _ = try await client.end(thread.instance, cid: thread.id)
        await store.refresh()
        #expect(store.reminders.first { $0.id == own.id }?.thread == nil)
        let replacement: Reply = try await client.post(path, json: body)
        #expect(replacement.opened)
        #expect(replacement.reminder.thread?.id != thread.id)
    }

    @Test func theSidebarRowShowsWhenSomeInstanceMaySetRemindersOrOneIsKept() throws {
        #expect(!ReminderCounts(due: 0, open: 0, enabled: false).shown)
        #expect(ReminderCounts(due: 0, open: 0, enabled: true).shown)
        #expect(ReminderCounts(due: 0, open: 1, enabled: false).shown)
        let json = #"{"due":0,"open":0,"undated_open":1,"enabled":false}"#
        let counts = try SHAFTJSON.decoder().decode(ReminderCounts.self, from: Data(json.utf8))
        #expect(counts.undatedOpen == 1 && counts.shown)
        #expect(ReminderCounts(due: 0, open: 0, kept: 1, enabled: false).shown)   // the last one finished
    }

    @Test func snoozePresetsHaveTheSameOrderAndLabelChangesAtSeven() throws {
        let presets = ReminderAction.Snooze.allCases
        #expect(presets.map(\.rawValue) == ["3d", "tomorrow", "evening", "1h", "3h", "15m", "saturday", "monday", "1w"])
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = try #require(TimeZone(identifier: "Europe/Rome"))
        let before = try #require(SHAFTJSON.parseStamp("2026-03-29T16:59:59Z"))
        #expect(presets.map { $0.label(now: before, calendar: calendar) } == [
            "3 days", "Tomorrow 9:00", "This evening 19:00", "1 hour", "3 hours", "15 minutes",
            "Saturday 9:00", "Monday 9:00", "1 week",
        ])
        let atSeven = before.addingTimeInterval(1)
        #expect(ReminderAction.Snooze.evening.label(now: atSeven, calendar: calendar) == "Tomorrow evening 19:00")
    }

    @Test func eachNotificationButtonSendsItsAction() throws {
        let actions = ReminderNotification.notificationCategory.actions
        #expect(actions.count <= 10)
        #expect(actions.map(\.identifier) == [
            "reminder.done", "reminder.snooze.3d", "reminder.snooze.tomorrow", "reminder.snooze.evening",
            "reminder.snooze.1h", "reminder.snooze.15m", "reminder.snooze.saturday", "reminder.snooze.monday",
            "reminder.snooze.1w", "reminder.snooze.choose",
        ])
        #expect(actions.map(\.title) == [
            "Done", "3 days", "Tomorrow 9:00", "Evening 19:00", "1 hour", "15 minutes", "Saturday 9:00",
            "Monday 9:00", "1 week", "Choose…",
        ])
        #expect(ReminderNotification.action("reminder.done")! == (.complete, nil))
        for preset in ReminderAction.Snooze.allCases {
            let action = try #require(ReminderNotification.action("reminder.snooze." + preset.rawValue))
            #expect(action == (.snooze, preset))
        }
        let choose = try #require(actions.last)
        #expect(choose.identifier == ReminderNotification.chooseIdentifier)
        #expect(choose.options.contains(.foreground))
        #expect(actions.dropLast().allSatisfy { !$0.options.contains(.foreground) })
        #expect(ReminderNotification.action(choose.identifier) == nil)
        #expect(ReminderNotification.action("reminder.snooze.2d") == nil)
        #expect(ReminderNotification.action("choice.0") == nil)
    }

    @MainActor
    @Test func choosingADateOpensTheReminderAndKeepsTheNotificationFiring() {
        let model = AppModel(start: { throw StubServer.NetworkDown() })
        let id = "r-20261130-0123abcd"
        let firing = "2026-11-30T11:29:00+01:00"
        model.chooseReminderSnooze(id, firedFor: firing)
        #expect(model.openReminder == id)
        #expect(model.openReminderSnooze?.id == id && model.openReminderSnooze?.firedFor == firing)
    }

    /// A reminder's push shows its own event (not the instance's newest chat message) and carries the Done/Snooze
    /// category and the id the buttons act on.
    @Test func aReminderPushShowsItsOwnEventWithItsButtons() throws {
        let events = [
            PushEvent(title: "wisp: Renew the passport", body: "Reminder", url: "/reminders?reminder=r-20261130-0123abcd",
                      tag: "reminder-r-20261130-0123abcd", instance: nil, reminder: "r-20261130-0123abcd",
                      reminderAt: "2026-11-30T11:29:00+01:00"),
            PushEvent(title: "wisp", body: "a newer chat message", url: "/i/wisp/chat", tag: "t", instance: "wisp"),
        ]
        let latest = PushLatest(events: events, badge: 1)
        let filled = try #require(NotificationContent.choose(latest, instance: nil, reminder: "r-20261130-0123abcd"))
        #expect(filled.title == "wisp: Renew the passport")
        #expect(NotificationContent.choose(latest, instance: nil, reminder: "r-20261130-ffffffff") == nil)
        let content = UNMutableNotificationContent()
        filled.apply(to: content)
        #expect(content.categoryIdentifier == ReminderNotification.category)
        #expect(NotificationContent.reminder(from: content.userInfo) == "r-20261130-0123abcd")
        // the buttons act on the firing shown: a reminder moved since is refused by the server
        #expect(NotificationContent.reminderAt(from: content.userInfo) == "2026-11-30T11:29:00+01:00")
    }

    /// One car connection can fire several reminders: one notification tells them all. Its Done would finish only the
    /// first, so it has no buttons, and CarPlay may still read it.
    @Test func aPushForSeveralRemindersHasNoButtonsAndOpensReminders() throws {
        let id = "r-20261231-0123abcd"
        let json = """
            {"badge":0,"events":[{"title":"2 reminders","body":"wisp: Bring a bag. wisp: Call","tag":"t",
             "url":"/reminders?reminder=\(id)","instance":null,"cid":null,"reminder":"\(id)","reminder_at":null,
             "grouped":true}]}
            """
        let latest = try SHAFTJSON.decoder().decode(PushLatest.self, from: Data(json.utf8))
        let filled = try #require(NotificationContent.choose(latest, instance: nil, reminder: id))
        let content = UNMutableNotificationContent()
        filled.apply(to: content)
        #expect(content.body == "wisp: Bring a bag. wisp: Call")
        #expect(content.categoryIdentifier == NotificationContent.messageCategory)
        #expect(content.categoryIdentifier != ReminderNotification.category)
        #expect(NotificationContent.reminder(from: content.userInfo) == id)
    }

    @Test func aPickedTimeKeepsTheDevicesOffset() throws {
        let date = Date(timeIntervalSince1970: 1_800_000_000)
        let action = ReminderAction(expectRev: 3, until: date)
        let stamp = try #require(action.until)
        #expect(SHAFTJSON.parseStamp(stamp) == date)
        #expect(action.timezone == nil)
    }

    @Test func everyPresetSendsTheDevicesTimeZone() throws {
        for preset in ReminderAction.Snooze.allCases {
            let data = try SHAFTJSON.encoder().encode(ReminderAction(expectRev: 3, preset: preset))
            let body = try #require(JSONSerialization.jsonObject(with: data) as? [String: Any])
            #expect(body["expect_rev"] as? Int == 3 && body["preset"] as? String == preset.rawValue)
            #expect(body["timezone"] as? String == TimeZone.current.identifier)
        }
    }
}
