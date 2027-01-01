import Foundation
import Testing
@testable import SHAFTKit

struct WidgetReloadFingerprintTests {
    private let credential = ServerCredential(baseURL: URL(string: "https://example.test")!,
                                              device: "example-device", secret: "", name: "Example", login: "example")
    private let now = Date(timeIntervalSinceReferenceDate: 100)

    @Test
    func instanceChangesAndPairingAffectTheKeptFingerprint() throws {
        var row = InstanceRow(name: "example", state: "idle", since: "", model: "", usdToday: 0,
                              line: "A reply", replying: false, unread: true, nextCycle: "", voiceMode: "")
        let original = try #require(fingerprint(instances: [row]))
        row.usdToday = 1
        #expect(fingerprint(instances: [row])?.digest == original.digest)
        row.unread = false
        let read = try #require(fingerprint(instances: [row]))
        #expect(read != original)
        #expect(read.digest != original.digest)
        var account = credential
        account.login = "another"
        #expect(fingerprint(instances: [row], credential: account)?.digest != read.digest)
        var pairing = credential
        pairing.device = "another-device"
        #expect(fingerprint(instances: [row], credential: pairing)?.digest != read.digest)
    }

    @Test
    func waitingDetailsAndCompletionChangeTheFingerprint() throws {
        let due = ReminderCounts(due: 1, open: 1, enabled: true)
        let reminder = WaitingItem(kind: "reminder", itemID: "example", instance: nil, title: "Check notes", rev: 1)
        let edited = WaitingItem(kind: "reminder", itemID: "example", instance: nil, title: "Check notes", rev: 2)
        let before = try #require(fingerprint(waiting: [reminder], counts: due))
        #expect(fingerprint(waiting: [edited], counts: due) != before)
        #expect(fingerprint(waiting: [], counts: due) == nil)
        #expect(fingerprint(waiting: []) != before)

        let question = WaitingItem(kind: "question", itemID: "example", instance: "example", title: "Which date?")
        #expect(fingerprint(waiting: [question], waitingCount: 1) != fingerprint(waiting: [], waitingCount: 0))
        #expect(fingerprint(waitingCount: 1) == nil)
        #expect(fingerprint(meetingCount: nil) == nil)
    }

    @Test
    func nextReminderUsesKnownFutureTimesWhenNothingWaits() throws {
        let counts = ReminderCounts(due: 0, open: 1, enabled: true)
        let fire = now.addingTimeInterval(60)
        var reminder = Reminder(id: "example", instance: nil, title: "Check notes", dueAt: fire, fireAt: fire,
                                due: false, status: "open", notifyOperator: true, createdBy: "operator", rev: 1)
        #expect(fingerprint(counts: counts) == nil)
        let before = try #require(fingerprint(counts: counts, reminders: [reminder]))
        reminder.fireAt = fire.addingTimeInterval(30)
        #expect(fingerprint(counts: counts, reminders: [reminder]) != before)
        #expect(fingerprint(change: UUID()) != fingerprint())
    }

    @Test
    func actionRequestsInvalidateAndRoutineHousekeepingDoesNot() {
        for path in ["/app/v1/chat/example/answer", "/app/v1/reminders/example/complete",
                     "/app/v1/approvals/example/approve", "/app/v1/unread/read", "/app/v1/chat/example/voice/heard",
                     "/app/v1/artifacts/wisp/rename", "/app/v1/artifacts/wisp/delete", "/app/v1/artifacts/wisp/state",
                     "/app/v1/docs/wisp/rename", "/app/v1/docs/wisp/delete", "/app/v1/docs/wisp/save"] {
            #expect(WidgetReloadState.effect(method: "POST", path: path) == .change)
        }
        for path in ["/app/v1/chat/example/away", "/app/v1/push/register", "/app/v1/receipts/example",
                     "/app/v1/location/background", "/app/v1/transcribe/warm"] {
            #expect(WidgetReloadState.effect(method: "POST", path: path) == .none)
        }
        // Leaving the app while a read mark is on its way: the row still says unread, so nothing looks changed.
        #expect(WidgetReloadState.effect(method: "POST", path: "/app/v1/chat/example/seen") == .whileInFlight)
        #expect(WidgetReloadState.effect(method: "GET", path: "/app/v1/waiting") == .none)
    }

    @Test
    func olderWaitingReadCannotRestoreAnAnsweredQuestion() {
        var state = WidgetReloadState()
        let earlier = state.startRead(.waiting)
        let later = state.startRead(.waiting)
        state.recordRead(.waiting, id: later, value: WaitingResponse(items: [], count: 0, byInstance: [:]),
                         succeeded: true)
        let question = WaitingItem(kind: "question", itemID: "example", instance: "example", title: "Which date?")
        state.recordRead(.waiting, id: earlier,
                         value: WaitingResponse(items: [question], count: 1, byInstance: ["example": 1]),
                         succeeded: true)
        #expect(state.waiting == [])
    }

    private func fingerprint(instances: [InstanceRow] = [], waiting: [WaitingItem]? = nil,
                             waitingCount: Int = 0, meetingCount: Int? = 0,
                             counts: ReminderCounts = ReminderCounts(due: 0, open: 0, enabled: false),
                             reminders: [Reminder]? = nil, credential: ServerCredential? = nil,
                             change: UUID? = nil) -> WidgetReloadFingerprint? {
        WidgetReloadFingerprint(credential: credential ?? self.credential, instances: instances, waiting: waiting,
                                waitingCount: waitingCount, meetingCount: meetingCount, reminderCounts: counts,
                                reminders: reminders, change: change, now: now)
    }
}
