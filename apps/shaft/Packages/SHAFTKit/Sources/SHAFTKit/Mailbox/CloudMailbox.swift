import CloudKit
import Foundation

/// Only sealed envelopes enter the private database. The change token belongs to this zone.
public actor CloudMailbox: MailboxTransport {
    private static let recordType = "Item"
    private let zone = CKRecordZone(zoneName: "Mailbox")
    private let containerID: String
    /// Made at first use: a build signed without the iCloud entitlement must open with the mailbox off.
    private lazy var container = CKContainer(identifier: containerID)
    private var zoneCreation: Task<Void, any Error>?
    private var retryUntil = Date.distantPast
    private var retryMessage = ""

    public init?(bundle: Bundle = .main) {
        guard let id = bundle.object(forInfoDictionaryKey: "SHAFTCloudContainer") as? String,
              id.hasPrefix("iCloud.") else { return nil }
        containerID = id
    }

    private var database: CKDatabase { container.privateCloudDatabase }

    public func put(_ item: MailboxEnvelope) async throws {
        let record = CKRecord(recordType: Self.recordType, recordID: recordID(item.id))
        record["kind"] = item.kind.rawValue
        record["keyID"] = item.keyID
        record["created"] = item.created
        record["sealed"] = item.sealed
        try await inZone { _ in
            do {
                _ = try await database.save(record)
            } catch let error as CKError where error.code == .serverRecordChanged {
                // A replay of this item can keep the previously saved envelope.
                guard let existing = error.userInfo[CKRecordChangedErrorServerRecordKey] as? CKRecord,
                      existing["kind"] as? String == item.kind.rawValue,
                      existing["keyID"] as? String == item.keyID else { throw error }
            }
        }
    }

    public func changes(since token: Data?) async throws -> MailboxChanges {
        let previous = try token.flatMap {
            try NSKeyedUnarchiver.unarchivedObject(ofClass: CKServerChangeToken.self, from: $0)
        }
        return try await inZone { created in
            do {
                return try await changes(from: created ? nil : previous)
            } catch let error as CKError where error.code == .changeTokenExpired {
                return try await changes(from: nil)
            }
        }
    }

    private func changes(from previous: CKServerChangeToken?) async throws -> MailboxChanges {
        var items: [UUID: MailboxEnvelope] = [:]
        var cursor = previous
        while true {
            try Task.checkCancellation()
            let page = try await database.recordZoneChanges(inZoneWith: zone.zoneID, since: cursor)
            for result in page.modificationResultsByID.values {
                let record = try result.get().record
                if let item = Self.envelope(record) { items[item.id] = item }
            }
            for deletion in page.deletions {
                if let id = UUID(uuidString: deletion.recordID.recordName) { items[id] = nil }
            }
            cursor = page.changeToken
            if !page.moreComing {
                let token = try NSKeyedArchiver.archivedData(withRootObject: page.changeToken, requiringSecureCoding: true)
                return MailboxChanges(items: items.values.sorted { $0.created < $1.created }, token: token)
            }
        }
    }

    public func delete(_ id: UUID) async throws {
        try await perform {
            do {
                _ = try await database.deleteRecord(withID: recordID(id))
            } catch let error as CKError where error.code == .unknownItem || Self.zoneMissing(error) {
                // The record is already gone.
            }
        }
    }

    public func subscribeToAnswers() async throws {
        try await inZone { _ in
            let id = "shaft-watch-mailbox-answers"
            do {
                _ = try await database.subscription(for: id)
            } catch let error as CKError where error.code == .unknownItem {
                let subscription = CKQuerySubscription(
                    recordType: Self.recordType, predicate: NSPredicate(format: "kind == %@", "answer"),
                    subscriptionID: id, options: [.firesOnRecordCreation])
                subscription.zoneID = zone.zoneID
                let notification = CKSubscription.NotificationInfo()
                notification.alertBody = "SHAFT replied"
                subscription.notificationInfo = notification
                _ = try await database.save(subscription)
            }
        }
    }

    private func recordID(_ id: UUID) -> CKRecord.ID {
        CKRecord.ID(recordName: id.uuidString.lowercased(), zoneID: zone.zoneID)
    }

    private static func envelope(_ record: CKRecord) -> MailboxEnvelope? {
        guard record.recordType == recordType,
              let id = UUID(uuidString: record.recordID.recordName),
              let kind = (record["kind"] as? String).flatMap(MailboxItem.Kind.init(rawValue:)),
              let keyID = record["keyID"] as? String, let created = record["created"] as? Date,
              let sealed = record["sealed"] as? Data else { return nil }
        return MailboxEnvelope(kind: kind, id: id, keyID: keyID, created: created, sealed: sealed)
    }

    private static func zoneMissing(_ error: CKError) -> Bool {
        error.code == .zoneNotFound || error.code == .userDeletedZone
    }

    private func inZone<T>(_ operation: (Bool) async throws -> T) async throws -> T {
        try await perform {
            do {
                return try await operation(false)
            } catch let error as CKError where Self.zoneMissing(error) {
                try await createZone()
                try Task.checkCancellation()
                return try await operation(true)
            }
        }
    }

    private func createZone() async throws {
        if let zoneCreation { return try await zoneCreation.value }
        let creation = Task { _ = try await database.save(zone) }
        zoneCreation = creation
        defer { zoneCreation = nil }
        try await creation.value
    }

    private func perform<T>(_ operation: () async throws -> T) async throws -> T {
        try Task.checkCancellation()
        let remaining = retryUntil.timeIntervalSinceNow
        if remaining > 0 { throw MailboxUnavailable(retryMessage, retryAfter: remaining) }
        do {
            return try await operation()
        } catch let error as CKError {
            let delay = error.retryAfterSeconds ?? 0
            let message: String
            switch error.code {
            case .notAuthenticated: message = "Sign in to iCloud to use the Watch mailbox."
            case .quotaExceeded: message = "Your iCloud storage is full."
            case .networkUnavailable, .networkFailure: message = "The Watch mailbox cannot reach iCloud."
            case .serviceUnavailable, .requestRateLimited, .zoneBusy, .accountTemporarilyUnavailable:
                message = "The Watch mailbox is temporarily unavailable in iCloud."
            default: message = "iCloud could not complete the Watch mailbox operation."
            }
            if delay > 0 {
                retryUntil = max(retryUntil, Date().addingTimeInterval(delay))
                retryMessage = message
            }
            throw MailboxUnavailable(message, retryAfter: delay)
        }
    }
}
