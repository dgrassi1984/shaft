import CryptoKit
import Foundation

/// What the app knows the widgets can show, without making a widget request.
struct WidgetReloadFingerprint: Encodable, Equatable {
    private struct Instance: Encodable, Equatable {
        let name: String
        let status: String
        let brief: String?
        let line: String
        let unread: Bool

        init(_ row: InstanceRow) {
            name = row.name
            status = row.replying ? "replying" : row.state
            brief = row.brief?.lines.first?.text
            line = row.line
            unread = row.unread
        }
    }

    private struct Item: Encodable, Equatable {
        let kind: String
        let id: String
        let title: String
        let instance: String?
        let detail: String?
        let at: Date?
        let until: Date?
        let revision: Int?
        let link: URL

        init(_ row: WaitingItem) {
            kind = row.kind
            id = row.itemID
            title = row.title
            instance = row.instance
            detail = row.detail
            at = row.at
            until = row.until
            revision = row.rev
            link = AppLinks.link(to: row)
        }
    }

    private let server: URL
    private let device: String
    private let login: String
    private let instances: [Instance]
    private let waiting: [Item]
    private let nextReminder: Date?
    // A write can change the server's view before these lists catch up.
    private let change: UUID?

    init?(credential: ServerCredential, instances: [InstanceRow], waiting: [WaitingItem]?,
          waitingCount: Int?, meetingCount: Int?, reminderCounts: ReminderCounts?, reminders: [Reminder]?,
          change: UUID? = nil, now: Date = .now) {
        guard let waitingCount, let meetingCount, let reminderCounts else { return nil }
        let rows = waiting ?? []
        guard rows.count(where: \.instanceWaits) == waitingCount,
              rows.count(where: { $0.knownKind == .meeting }) == meetingCount,
              rows.count(where: { $0.knownKind == .reminder }) == reminderCounts.due else { return nil }
        if rows.isEmpty, reminderCounts.open > 0 {
            guard let reminders, reminders.count(where: { $0.active && $0.fireAt != nil }) == reminderCounts.open,
                  let next = WidgetSnapshot.nextReminder(in: reminders, after: now) else { return nil }
            nextReminder = next
        } else {
            nextReminder = nil
        }
        server = credential.baseURL
        device = credential.device
        login = credential.login
        self.instances = instances.map(Instance.init)
        self.waiting = rows.map(Item.init)
        self.change = change
    }

    /// Keep a comparison across launches without putting widget text or account details in preferences.
    var digest: Data? {
        let encoder = JSONEncoder()
        encoder.outputFormatting = .sortedKeys
        guard let bytes = try? encoder.encode(self) else { return nil }
        return Data(SHA256.hash(data: bytes))
    }
}

/// Reads and writes made by the app's client. A pending write makes its view of widget content uncertain.
struct WidgetReloadState: Sendable {
    enum Read: String, Sendable {
        case waiting = "/app/v1/waiting"
        case reminders = "/app/v1/reminders"
    }

    var waiting: [WaitingItem]?
    var reminders: [Reminder]?
    var failedWaitingRead = false
    var failedReminderRead = false
    var pendingWrites = 0
    var change: UUID?
    private var latestReads: [Read: UUID] = [:]

    mutating func startRead(_ read: Read) -> UUID {
        let id = UUID()
        latestReads[read] = id
        return id
    }

    mutating func recordRead(_ read: Read, id: UUID, value: (any Sendable)?, succeeded: Bool) {
        guard latestReads[read] == id else { return }
        switch read {
        case .waiting:
            failedWaitingRead = !succeeded
            if let value = value as? WaitingResponse { waiting = value.items }
        case .reminders:
            failedReminderRead = !succeeded
            if let value = value as? RemindersResponse { reminders = value.reminders + value.undated }
        }
    }

    enum Effect: Equatable {
        case none
        /// The app's own rows show it once it is answered. Until then the widgets may be behind.
        case whileInFlight
        /// The server's view may change before the app's rows do.
        case change
    }

    static func effect(method: String?, path: String) -> Effect {
        guard let method, ["POST", "PUT", "PATCH", "DELETE"].contains(method) else { return .none }
        let parts = path.split(separator: "/").dropFirst(2)
        switch parts.first {
        case "push", "receipts", "transcribe": return .none
        case "chat" where parts.count == 3 && parts.last == "seen": return .whileInFlight
        case "chat" where parts.count == 3 && parts.last == "away": return .none
        // Keep actual arrival reports. Only toggling the background status is bookkeeping.
        case "location" where parts.last == "background": return .none
        default: return .change
        }
    }
}

#if os(iOS)
extension InstancesStore {
    public func widgetReloadFingerprint(now: Date = .now) -> Data? {
        guard listRead.confirmed else { return nil }
        let state = client.widgetReloadState.withLock { $0 }
        guard state.pendingWrites == 0, !state.failedWaitingRead else { return nil }
        return WidgetReloadFingerprint(
            credential: client.credential, instances: instances, waiting: state.waiting,
            waitingCount: waiting?.count, meetingCount: meetings?.waiting, reminderCounts: reminders,
            reminders: state.failedReminderRead ? nil : state.reminders, change: state.change, now: now
        )?.digest
    }
}
#endif
