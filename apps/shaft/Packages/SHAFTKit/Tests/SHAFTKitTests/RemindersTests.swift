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
        #expect((answer.due, answer.open, answer.enabled) == (1, 1, ["wisp"]))
        #expect(answer.undated.isEmpty)
        #expect(answer.undatedOpen == 0)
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

    @Test func eachNotificationButtonSendsItsAction() {
        #expect(ReminderNotification.action("reminder.done")! == (.complete, nil))
        #expect(ReminderNotification.action("reminder.snooze.15m")! == (.snooze, .fifteen))
        #expect(ReminderNotification.action("reminder.snooze.tomorrow")! == (.snooze, .tomorrow))
        #expect(ReminderNotification.action("reminder.snooze.3d")! == (.snooze, .threeDays))
        #expect(ReminderNotification.action("reminder.snooze.1w")! == (.snooze, .week))
        for button in ReminderNotification.actions {
            #expect(ReminderNotification.action(button.id) != nil)
        }
        #expect(ReminderNotification.action("reminder.snooze.2d") == nil)
        #expect(ReminderNotification.action("choice.0") == nil)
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

    @Test func aPickedTimeKeepsTheDevicesOffset() throws {
        let stamp = SHAFTJSON.formatLocalStamp(Date(timeIntervalSince1970: 1_800_000_000))
        #expect(SHAFTJSON.parseStamp(stamp) == Date(timeIntervalSince1970: 1_800_000_000))
        let body = try JSONSerialization.jsonObject(with: SHAFTJSON.encoder().encode(
            ReminderAction(expectRev: 3, preset: .hour))) as? [String: Any]
        #expect(body?["expect_rev"] as? Int == 3 && body?["preset"] as? String == "1h")
    }
}
