import Foundation
import Observation
import UserNotifications

/// A reminder the supervisor keeps (docs/app-api.md "Reminders"). The due time is optional.
public struct Reminder: Codable, Sendable, Equatable, Hashable, Identifiable {
    public enum Moment: String, Codable, Sendable {
        case leave, car, unknown

        public init(from decoder: Decoder) throws {
            let value = try? decoder.singleValueContainer().decode(String.self)
            self = value.flatMap(Self.init(rawValue:)) ?? .unknown
        }
    }

    public var id: String
    /// The instance it belongs to (told when it falls due); nil for the operator's own reminder for himself.
    public var instance: String?
    /// The reminder's open thread, if it has one.
    public var threadId: String?
    public var threadInstance: String? = nil
    public var title: String
    public var body: String?
    public var dueAt: Date?
    /// When it fires next: its snooze, else its due time.
    public var fireAt: Date?
    /// Active and past its fire time.
    public var due: Bool
    public var status: String
    public var snoozedUntil: Date?
    public var notifyOperator: Bool
    /// "instance" or "operator".
    public var createdBy: String
    public var createdAt: Date? = nil
    public var updatedAt: Date? = nil
    public var completedBy: String?
    public var completedAt: Date?
    public var note: String?
    public var rev: Int
    /// A place reminder's circle: it fires when the operator's iPhone reports him there, not at a time.
    public var place: ReminderPlace? = nil
    /// When a place reminder's arrival was reported (it has a due time since); nil while it waits.
    public var arrivedAt: Date? = nil
    public var moment: Moment? = nil
    public var group: WorkGroupRef? = nil
    public var groupBy: String? = nil

    public var active: Bool { status == "open" || status == "snoozed" }
    public var thread: (instance: String, id: String)? {
        guard let instance = threadInstance ?? instance, let threadId else { return nil }
        return (instance, threadId)
    }
    /// A place reminder still waiting for him: no time to snooze yet.
    public var waitingForArrival: Bool { place != nil && arrivedAt == nil }
    public var waitingForCar: Bool { moment == .car && dueAt == nil }

    public var waitingMomentTitle: LocalizedStringResource? {
        if waitingForCar {
            return LocalizedStringResource("When you get in the car", table: "ReminderMoments")
        }
        if waitingForArrival, moment == .leave, let place {
            return LocalizedStringResource("When you leave \(place.label)", table: "ReminderMoments")
        }
        return nil
    }

    public init(id: String, instance: String?, title: String, body: String? = nil, dueAt: Date?, fireAt: Date?,
                due: Bool, status: String, snoozedUntil: Date? = nil, notifyOperator: Bool, createdBy: String,
                completedBy: String? = nil, completedAt: Date? = nil, note: String? = nil, rev: Int,
                threadId: String? = nil) {
        self.id = id
        self.instance = instance
        self.threadId = threadId
        self.title = title
        self.body = body
        self.dueAt = dueAt
        self.fireAt = fireAt
        self.due = due
        self.status = status
        self.snoozedUntil = snoozedUntil
        self.notifyOperator = notifyOperator
        self.createdBy = createdBy
        self.completedBy = completedBy
        self.completedAt = completedAt
        self.note = note
        self.rev = rev
    }
}

/// Where a place reminder fires (docs/app-api.md "Reminders").
public struct ReminderPlace: Codable, Sendable, Equatable, Hashable {
    public var label: String
    public var latitude: Double
    public var longitude: Double
    public var radiusM: Double

    public init(label: String, latitude: Double, longitude: Double, radiusM: Double) {
        self.label = label
        self.latitude = latitude
        self.longitude = longitude
        self.radiusM = radiusM
    }
}

/// `GET /app/v1/reminders` lists reminders with and without an original due time separately.
public struct RemindersResponse: Codable, Sendable, Equatable {
    public var reminders: [Reminder]
    public var undated: [Reminder]
    public var due: Int
    public var open: Int
    public var undatedOpen: Int
    public var kept: Int?
    /// The instances that may set reminders (Access → Reminders).
    public var enabled: [String]
    public var groups: [String: [WorkGroupRef]]
    public var canOpenThread: Bool

    private enum CodingKeys: String, CodingKey {
        case reminders, undated, due, open, undatedOpen, kept, enabled, groups, canOpenThread
    }

    public init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        reminders = try fields.decode([Reminder].self, forKey: .reminders)
        undated = try fields.decodeIfPresent([Reminder].self, forKey: .undated) ?? []
        due = try fields.decode(Int.self, forKey: .due)
        open = try fields.decode(Int.self, forKey: .open)
        undatedOpen = try fields.decodeIfPresent(Int.self, forKey: .undatedOpen) ?? 0
        kept = try fields.decodeIfPresent(Int.self, forKey: .kept)
        enabled = try fields.decode([String].self, forKey: .enabled)
        groups = try fields.decodeIfPresent([String: [WorkGroupRef]].self, forKey: .groups) ?? [:]
        canOpenThread = try fields.decodeIfPresent(Bool.self, forKey: .canOpenThread) ?? false
    }
}

/// The reminder counts `GET /app/v1/instances` carries: the sidebar's badge without a second request.
public struct ReminderCounts: Codable, Sendable, Equatable {
    public var due: Int
    public var open: Int
    public var undatedOpen: Int? = nil
    /// Every reminder still kept (finished ones of the last 30 days too); nil from a server before it was sent.
    public var kept: Int?
    /// Some instance may set reminders.
    public var enabled: Bool

    public init(due: Int, open: Int, kept: Int? = nil, enabled: Bool) {
        self.due = due
        self.open = open
        self.kept = kept
        self.enabled = enabled
    }

    /// The sidebar shows Reminders when an instance may set them or the server keeps any: finishing the last one
    /// does not take away the way to set a new one.
    public var shown: Bool { enabled || open > 0 || (undatedOpen ?? 0) > 0 || (kept ?? 0) > 0 }
}

/// The operator's new reminder, with an optional due time.
public struct NewReminder: Codable, Sendable, Equatable {
    public var title: String
    public var dueAt: String?
    public var body: String?
    public var instance: String?

    public init(title: String, due: Date?, body: String? = nil, instance: String? = nil) {
        self.title = title
        self.dueAt = due.map(SHAFTJSON.formatLocalStamp)
        self.body = body?.isEmpty == true ? nil : body
        self.instance = instance
    }
}

/// One operator action on a reminder (`POST /app/v1/reminders/<id>/<act>`).
public struct ReminderAction: Codable, Sendable, Equatable {
    public enum Act: String, Sendable { case complete, cancel, reopen, snooze, update }
    /// Snooze presets in display order.
    public enum Snooze: String, Sendable, CaseIterable {
        case threeDays = "3d", tomorrow, evening, hour = "1h", threeHours = "3h", fifteen = "15m",
             saturday, monday, week = "1w"

        var title: String {
            switch self {
            case .threeDays: "3 days"
            case .tomorrow: "Tomorrow 9:00"
            case .evening: "Evening 19:00"
            case .hour: "1 hour"
            case .threeHours: "3 hours"
            case .fifteen: "15 minutes"
            case .saturday: "Saturday 9:00"
            case .monday: "Monday 9:00"
            case .week: "1 week"
            }
        }

        public func label(now: Date, calendar: Calendar) -> String {
            guard self == .evening else { return title }
            return (calendar.component(.hour, from: now) < 19 ? "This evening" : "Tomorrow evening") + " 19:00"
        }
    }

    public var expectRev: Int?
    public var preset: String?
    public var until: String?
    public var timezone: String?
    /// A notification's button: the firing it showed. The server refuses it for a reminder moved since.
    public var firedFor: String?

    public init(expectRev: Int? = nil, preset: Snooze? = nil, until: Date? = nil, firedFor: String? = nil) {
        self.expectRev = expectRev
        self.preset = preset?.rawValue
        self.until = until.map(SHAFTJSON.formatLocalStamp)
        self.timezone = preset.map { _ in TimeZone.current.identifier }
        self.firedFor = firedFor
    }
}

public struct ReminderResponse: Codable, Sendable, Equatable {
    public var reminder: Reminder
}

extension SHAFTJSON {
    /// A date with this device's UTC offset (`2026-12-01T09:00:00+01:00`): a time the operator picked, kept in his zone.
    public static func formatLocalStamp(_ date: Date) -> String {
        Date.ISO8601FormatStyle(timeZoneSeparator: .colon, timeZone: .current).format(date)
    }
}

extension APIClient {
    public func reminders(etag: String? = nil) async throws -> Conditional<RemindersResponse> {
        try await conditionalGet("/app/v1/reminders", etag: etag, caching: true)
    }

    public func createReminder(_ reminder: NewReminder) async throws -> Reminder {
        let answer: ReminderResponse = try await post("/app/v1/reminders", json: reminder)
        return answer.reminder
    }

    public func reminder(_ id: String, _ act: ReminderAction.Act, _ action: ReminderAction = ReminderAction())
        async throws -> Reminder {
        let answer: ReminderResponse = try await post("/app/v1/reminders/\(id)/\(act.rawValue)", json: action)
        return answer.reminder
    }

    public func reminderThread(_ id: String, instance: String? = nil) async throws -> Reminder {
        let body = instance.map { ["instance": $0] } ?? [:]
        let answer: ReminderResponse = try await post("/app/v1/reminders/\(id)/thread", json: body)
        return answer.reminder
    }
}

/// The Reminders screen's list: loaded on open and polled while shown; actions answer with the changed row, applied
/// at once, and a refusal (changed elsewhere, past time) is shown and the list read again.
@MainActor
@Observable
public final class RemindersStore {
    public private(set) var reminders: [Reminder] = []
    public private(set) var enabled: [String] = []
    public private(set) var groups: [String: [WorkGroupRef]] = [:]
    public private(set) var canOpenThread = false
    public private(set) var loaded = false
    public private(set) var listRead = ReadState()
    public var error: APIError?
    /// Reminders with an action on its way: their buttons show it and take no second tap.
    public private(set) var working: Set<String> = []
    @ObservationIgnored public let client: APIClient
    @ObservationIgnored private var etag: String?
    @ObservationIgnored private var generation = 0

    public init(client: APIClient) {
        self.client = client
    }

    public var due: [Reminder] { reminders.filter { $0.active && $0.due } }
    public var upcoming: [Reminder] { reminders.filter { $0.active && !$0.due && $0.fireAt != nil } }
    public var undated: [Reminder] { reminders.filter { $0.active && $0.fireAt == nil } }
    public var finished: [Reminder] { reminders.filter { !$0.active } }

    public func refresh() async {
        await client.restoreCached("/app/v1/reminders", as: RemindersResponse.self,
                                   if: { !loaded && generation == 0 }) { value, tag in
            reminders = (value.reminders + value.undated).sorted(by: Self.precedes)
            enabled = value.enabled
            groups = value.groups
            canOpenThread = value.canOpenThread
            etag = tag
            loaded = true
        }
        guard !Task.isCancelled else { return }
        generation += 1
        let request = generation
        do {
            let response = try await client.reminders(etag: etag)
            guard request == generation, !Task.isCancelled else { return }
            switch response {
            case .notModified:
                break
            case .value(let answer, let etag):
                reminders = (answer.reminders + answer.undated).sorted(by: Self.precedes)
                enabled = answer.enabled
                groups = answer.groups
                canOpenThread = answer.canOpenThread
                self.etag = etag
            }
            loaded = true
            listRead.succeed()
            error = nil
        } catch {
            guard request == generation, !Task.isCancelled else { return }
            listRead.fail(error)
        }
    }

    /// Done, Cancel, Reopen or a Snooze, for the revision shown.
    @discardableResult
    public func act(_ reminder: Reminder, _ act: ReminderAction.Act, snooze: ReminderAction.Snooze? = nil) async -> Bool {
        await send(reminder, act, ReminderAction(expectRev: reminder.rev, preset: snooze))
    }

    @discardableResult
    public func snooze(_ reminder: Reminder, until: Date, firedFor: String? = nil) async -> Bool {
        await send(reminder, .snooze, ReminderAction(expectRev: reminder.rev, until: until, firedFor: firedFor))
    }

    public func openThread(_ reminder: Reminder, instance: String? = nil) async -> Reminder? {
        await send(reminder) { try await client.reminderThread(reminder.id, instance: instance) }
    }

    private func send(_ reminder: Reminder, _ act: ReminderAction.Act, _ action: ReminderAction) async -> Bool {
        await send(reminder) { try await client.reminder(reminder.id, act, action) } != nil
    }

    private func send(_ reminder: Reminder, request: () async throws -> Reminder) async -> Reminder? {
        guard working.insert(reminder.id).inserted else { return nil }
        defer { working.remove(reminder.id) }
        do {
            let changed = try await request()
            apply(changed)
            error = nil
            return changed
        } catch {
            let refused = APIError.from(error)
            etag = nil
            await refresh()
            if let refused { self.error = refused }   // after the refresh, which clears it: the reason stays shown
            return nil
        }
    }

    public func setGroup(_ reminder: Reminder, group: String?) async {
        guard let instance = reminder.instance, working.insert(reminder.id).inserted else { return }
        defer { working.remove(reminder.id) }
        do {
            _ = try await client.setWorkGroup(instance, work: "reminder:\(reminder.id)", group: group)
            etag = nil
            await refresh()
        } catch {
            let refused = APIError.from(error)
            etag = nil
            await refresh()
            if let refused { self.error = refused }
        }
    }

    @discardableResult
    public func create(_ new: NewReminder) async -> Bool {
        do {
            apply(try await client.createReminder(new))
            error = nil
            return true
        } catch {
            if let error = APIError.from(error) { self.error = error }
            return false
        }
    }

    private func apply(_ changed: Reminder) {
        generation += 1
        etag = nil
        if let at = reminders.firstIndex(where: { $0.id == changed.id }) { reminders[at] = changed }
        else { reminders.insert(changed, at: 0) }
        reminders.sort(by: Self.precedes)
    }

    private nonisolated static func precedes(_ lhs: Reminder, _ rhs: Reminder) -> Bool {
        if lhs.active != rhs.active { return lhs.active }
        if !lhs.active {
            return (lhs.updatedAt ?? lhs.completedAt ?? lhs.fireAt ?? .distantPast)
                 > (rhs.updatedAt ?? rhs.completedAt ?? rhs.fireAt ?? .distantPast)
        }
        switch (lhs.fireAt, rhs.fireAt) {
        case let (left?, right?): return left < right
        case (_?, nil): return true
        case (nil, _?): return false
        case (nil, nil): return (lhs.createdAt ?? .distantPast) > (rhs.createdAt ?? .distantPast)
        }
    }
}

/// A due reminder's notification offers Done, snooze presets, and a shortcut to the date picker.
public enum ReminderNotification {
    public static let category = "shaft.reminder"
    public static let chooseIdentifier = "reminder.snooze.choose"
    private static let snoozePrefix = "reminder.snooze."
    static let actions: [(id: String, title: String)] =
        [("reminder.done", "Done")] + ReminderAction.Snooze.allCases.filter { $0 != .threeHours }
            .map { (snoozePrefix + $0.rawValue, $0.title) } + [(chooseIdentifier, "Choose…")]

    static var notificationCategory: UNNotificationCategory {
        UNNotificationCategory(identifier: category, actions: actions.map {
            UNNotificationAction(identifier: $0.id, title: $0.title,
                                 options: $0.id == chooseIdentifier ? .foreground : [])
        }, intentIdentifiers: [], options: NotificationContent.carPlayCategoryOptions)
    }

    /// What a background Done or Snooze button sends to the server.
    public static func action(_ identifier: String) -> (ReminderAction.Act, ReminderAction.Snooze?)? {
        if identifier == "reminder.done" { return (.complete, nil) }
        guard identifier.hasPrefix(snoozePrefix),
              let snooze = ReminderAction.Snooze(rawValue: String(identifier.dropFirst(snoozePrefix.count)))
        else { return nil }
        return (.snooze, snooze)
    }

    /// Add the category at launch, so a reminder's buttons show even before the extension ever ran.
    public static func install() async {
        await QuestionCategoryRegistry.shared.ensureFixedCategories()
    }
}
