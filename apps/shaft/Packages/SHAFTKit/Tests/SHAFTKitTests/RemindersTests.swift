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
    }

    @Test func aRowWithoutAThreadIdDecodesAsNil() throws {
        let reminder = try SHAFTJSON.decoder().decode(Reminder.self, from: Data(Self.row.utf8))
        #expect(reminder.threadId == nil)
    }

    @Test func theSidebarRowShowsOnlyWhenSomeInstanceMaySetThemOrOneIsActive() {
        #expect(!ReminderCounts(due: 0, open: 0, enabled: false).shown)
        #expect(ReminderCounts(due: 0, open: 0, enabled: true).shown)
        #expect(ReminderCounts(due: 0, open: 1, enabled: false).shown)
        #expect(ReminderCounts(due: 0, open: 0, kept: 1, enabled: false).shown)   // the last one finished
    }

    @Test func eachNotificationButtonSendsItsAction() {
        #expect(ReminderNotification.action("reminder.done")! == (.complete, nil))
        #expect(ReminderNotification.action("reminder.snooze.15m")! == (.snooze, .fifteen))
        #expect(ReminderNotification.action("reminder.snooze.tomorrow")! == (.snooze, .tomorrow))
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
