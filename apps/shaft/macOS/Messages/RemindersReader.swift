import EventKit
import Foundation

/// The operator's lists in Apple's Reminders app, for the server on this Mac (supervisor/apple_reminders.py is the other
/// half): the `reminders-…` operations of the headless process `MessagesReader` runs. macOS gives the Reminders
/// permission to a signed app, so the server asks this one; the app itself may be closed.
///
/// It decides nothing about instances, but it checks what the server decided: a change names the lists it may touch
/// (`allowed`, null for every one) and an item in, or moved to, any other list is refused. A change is all or nothing.
/// Every request opens the store anew, so it sees what iCloud and the Reminders app changed since the last one.
enum RemindersReader {
    /// Info.plist key the server looks for: an older SHAFT has a reader without these operations.
    static let protocolVersion = 1
    static let maxItems = 100
    /// How far back completed items are listed, in days.
    static let completedDays = 90
    static let fetchTimeout: TimeInterval = 20

    typealias Failure = MessagesReader.Failure

    static func handles(_ operation: String) -> Bool { operation.hasPrefix("reminders-") || operation == "allow-reminders" }

    static func answer(_ operation: String, _ request: [String: Any]) throws -> [String: Any] {
        switch operation {
        case "reminders-status": return ["state": state()]
        case "allow-reminders": return ["state": ask()]
        default: break
        }
        // Whatever can be judged without the store is judged first: a malformed request never reaches it.
        let change = try Change(operation, request)
        let now = state()
        guard now == "ready" else { throw Failure(code: now, message: "SHAFT may not use Reminders") }
        let store = EKEventStore()
        store.refreshSourcesIfNecessary()
        return try change.run(on: store)
    }

    // MARK: The permission

    static func state(_ status: EKAuthorizationStatus = EKEventStore.authorizationStatus(for: .reminder)) -> String {
        switch status {
        case .fullAccess: "ready"
        case .notDetermined: "needs-reminders"
        default: "reminders-denied"
        }
    }

    /// macOS's own prompt, once: after a refusal only System Settings changes the answer.
    private static func ask() -> String {
        guard state() == "needs-reminders" else { return state() }
        let store = EKEventStore(), done = DispatchSemaphore(value: 0)
        store.requestFullAccessToReminders { _, _ in done.signal() }
        done.wait()
        return state()
    }

    // MARK: Requests

    /// A due date as the server writes it: a day, or a day and a time on this Mac's clock.
    struct Due: Equatable {
        var date: String
        var time: String?

        var components: DateComponents {
            get throws {
                let day = date.split(separator: "-", omittingEmptySubsequences: false).map { Int($0) }
                let clock = time?.split(separator: ":", omittingEmptySubsequences: false).map { Int($0) }
                var found = DateComponents()
                found.calendar = Calendar(identifier: .gregorian)
                guard day.count == 3, let year = day[0], let month = day[1], let number = day[2] else { throw invalid }
                (found.year, found.month, found.day) = (year, month, number)
                if let clock {
                    guard clock.count == 2, let hour = clock[0], let minute = clock[1] else { throw invalid }
                    (found.hour, found.minute, found.timeZone) = (hour, minute, .current)
                }
                guard found.isValidDate else { throw invalid }
                return found
            }
        }

        private var invalid: Failure {
            Failure(code: "bad-request", message: "not a date: \(date) \(time ?? "")")
        }
    }

    /// What a request sets on an item: a field left out stays as it is, null clears it.
    struct Fields {
        var title: String?
        var notes: String??
        var url: URL??
        var due: DateComponents??
        var priority: Int?
        var completed: Bool?
        var expectedTitle: String?
        var list: String?

        init(_ raw: [String: Any]) throws {
            for (key, value) in raw {
                switch (key, value) {
                case ("title", let text as String) where !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty:
                    title = text
                case ("notes", let text as String): notes = .some(text)
                case ("notes", is NSNull): notes = .some(nil)
                case ("url", let text as String):
                    guard let link = URL(string: text) else { throw Self.bad(key) }
                    url = .some(link)
                case ("url", is NSNull): url = .some(nil)
                case ("due", let day as [String: Any]):
                    guard let date = day["date"] as? String else { throw Self.bad(key) }
                    due = .some(try Due(date: date, time: day["time"] as? String).components)
                case ("due", is NSNull): due = .some(nil)
                case ("priority", let word as String):
                    guard let number = RemindersReader.priorities[word] else { throw Self.bad(key) }
                    priority = number
                case ("completed", let flag as Bool): completed = flag
                case ("expected_title", let text as String): expectedTitle = text
                case ("list", let id as String): list = id
                default: throw Self.bad(key)
                }
            }
        }

        private static func bad(_ key: String) -> Failure {
            Failure(code: "bad-request", message: "\(key) is not a field, or not a value for it")
        }

        func set(on item: EKReminder) {
            if let title { item.title = title }
            if let notes { item.notes = notes }
            if let url { item.url = url }
            if let priority { item.priority = priority }
            if let due {
                // Reminders notifies through an alarm at the due time: that one follows the due date. The others are the
                // operator's, and stay; one counted from the due date goes only when there is none left to count from.
                let before = item.dueDateComponents?.hour == nil ? nil : RemindersReader.instant(item.dueDateComponents)
                for alarm in item.alarms ?? [] where alarm.structuredLocation == nil {
                    if let at = alarm.absoluteDate {
                        if at == before { item.removeAlarm(alarm) }
                    } else if due == nil {
                        item.removeAlarm(alarm)
                    }
                }
                item.dueDateComponents = due
                if due == nil {
                    item.startDateComponents = nil
                    item.recurrenceRules = nil     // nothing repeats without a date: saving would be refused
                } else if let due, due.hour != nil, let date = due.date {
                    item.addAlarm(EKAlarm(absoluteDate: date))
                }
            }
            if let completed, item.isCompleted != completed { item.isCompleted = completed }
        }
    }

    static let priorities = ["none": 0, "high": 1, "medium": 5, "low": 9]

    static func priority(_ number: Int) -> String {
        switch number {
        case 1 ... 4: "high"
        case 5: "medium"
        case 6 ... 9: "low"
        default: "none"
        }
    }

    enum Change {
        case lists
        case items(lists: [String], done: Bool)
        case add(list: String, items: [Fields], allowed: Set<String>?)
        case edit(ids: [String], set: Fields, allowed: Set<String>?)
        case remove(ids: [String], allowed: Set<String>?)
        case newList(title: String)

        init(_ operation: String, _ request: [String: Any]) throws {
            func bad(_ message: String) -> Failure { Failure(code: "bad-request", message: message) }
            /// Left out is an error, never "every list".
            func allowed() throws -> Set<String>? {
                if request["allowed"] is NSNull { return nil }
                guard let ids = request["allowed"] as? [String] else { throw bad("allowed is a list of ids, or null") }
                return Set(ids)
            }
            func ids() throws -> [String] {
                guard let ids = request["ids"] as? [String], !ids.isEmpty, ids.count <= RemindersReader.maxItems,
                      Set(ids).count == ids.count else { throw bad("ids is a list of 1 to \(RemindersReader.maxItems) ids") }
                return ids
            }
            switch operation {
            case "reminders-lists": self = .lists
            case "reminders-items":
                guard let lists = request["lists"] as? [String], let done = request["done"] as? Bool else {
                    throw bad("lists and done are needed")
                }
                self = .items(lists: lists, done: done)
            case "reminders-add":
                guard let list = request["list"] as? String, let raw = request["items"] as? [[String: Any]],
                      !raw.isEmpty, raw.count <= RemindersReader.maxItems else {
                    throw bad("list and 1 to \(RemindersReader.maxItems) items are needed")
                }
                let items = try raw.map(Fields.init)
                guard items.allSatisfy({ $0.title != nil && $0.list == nil }) else { throw bad("every item needs a title") }
                guard items.allSatisfy({ $0.expectedTitle == nil }) else { throw bad("expected_title requires an edit") }
                self = .add(list: list, items: items, allowed: try allowed())
            case "reminders-edit":
                guard let raw = request["set"] as? [String: Any], !raw.isEmpty else { throw bad("set is empty") }
                let wanted = try ids(), fields = try Fields(raw)
                if fields.expectedTitle != nil && (wanted.count != 1 || fields.completed != true) {
                    throw bad("expected_title requires completing one reminder")
                }
                self = .edit(ids: wanted, set: fields, allowed: try allowed())
            case "reminders-remove": self = .remove(ids: try ids(), allowed: try allowed())
            case "reminders-new-list":
                guard let title = (request["title"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines),
                      !title.isEmpty else { throw bad("title is needed") }
                self = .newList(title: title)
            default: throw bad("unknown operation \(operation)")
            }
        }

        // MARK: The store

        func run(on store: EKEventStore) throws -> [String: Any] {
            switch self {
            case .lists:
                let lists = store.calendars(for: .reminder)
                let open = try fetch(store, store.predicateForIncompleteReminders(
                    withDueDateStarting: nil, ending: nil, calendars: nil))
                let counts = Dictionary(grouping: open) { $0.calendar?.calendarIdentifier ?? "" }.mapValues(\.count)
                return ["lists": lists.map { describe($0, in: store, open: counts[$0.calendarIdentifier] ?? 0) }]
            case .items(let ids, let done):
                let lists = store.calendars(for: .reminder).filter { ids.contains($0.calendarIdentifier) }
                guard !lists.isEmpty else { return ["items": []] }     // an empty filter would mean every list
                let since = Calendar.current.date(byAdding: .day, value: -RemindersReader.completedDays, to: .now)
                let found = try fetch(store, done
                    ? store.predicateForCompletedReminders(withCompletionDateStarting: since, ending: nil, calendars: lists)
                    : store.predicateForIncompleteReminders(withDueDateStarting: nil, ending: nil, calendars: lists))
                return ["items": found.map(describe)]
            case .add(let id, let items, let allowed):
                let list = try writable(id, in: store, allowed: allowed)
                let made = items.map { fields in
                    let item = EKReminder(eventStore: store)
                    item.calendar = list
                    fields.set(on: item)
                    return item
                }
                try commit(store) { for item in made { try store.save(item, commit: false) } }
                return ["items": made.map(describe)]
            case .edit(let ids, let fields, let allowed):
                let items = try existing(ids, in: store, allowed: allowed)
                if let title = fields.expectedTitle, items[0].title != title {
                    throw Failure(code: "changed", message: "the reminder title changed")
                }
                let target = try fields.list.map { try writable($0, in: store, allowed: allowed) }
                for item in items {
                    if let target, item.calendar != target { item.calendar = target }
                    fields.set(on: item)
                }
                try commit(store) { for item in items { try store.save(item, commit: false) } }
                return ["items": items.map(describe)]
            case .remove(let ids, let allowed):
                let items = try existing(ids, in: store, allowed: allowed)
                let gone = items.map(describe)
                try commit(store) { for item in items { try store.remove(item, commit: false) } }
                return ["items": gone]
            case .newList(let title):
                guard let source = store.defaultCalendarForNewReminders()?.source else {
                    throw Failure(code: "failed", message: "Reminders has no default list on this Mac: open Reminders once")
                }
                let list = EKCalendar(for: .reminder, eventStore: store)
                list.title = title
                list.source = source
                try commit(store) { try store.saveCalendar(list, commit: false) }
                return ["list": describe(list, in: store, open: 0)]
            }
        }

        private func commit(_ store: EKEventStore, _ body: () throws -> Void) throws {
            do {
                try body()
                try store.commit()
            } catch {
                store.reset()     // nothing half-made is left for a later commit
                throw Failure(code: "failed", message: "Reminders did not save it: \(error.localizedDescription)")
            }
        }

        private func writable(_ id: String, in store: EKEventStore, allowed: Set<String>?) throws -> EKCalendar {
            guard allowed?.contains(id) != false else { throw Failure(code: "not-allowed", message: "that list is not granted") }
            guard let list = store.calendars(for: .reminder).first(where: { $0.calendarIdentifier == id }) else {
                throw Failure(code: "not-found", message: "that list is not in Reminders any more")
            }
            try checkWritable(list)
            return list
        }

        private func checkWritable(_ list: EKCalendar) throws {
            guard list.allowsContentModifications else {
                throw Failure(code: "read-only", message: "the list \(list.title) cannot be changed")
            }
        }

        private func existing(_ ids: [String], in store: EKEventStore, allowed: Set<String>?) throws -> [EKReminder] {
            try ids.map { id in
                guard let item = store.calendarItem(withIdentifier: id) as? EKReminder, let list = item.calendar else {
                    throw Failure(code: "not-found", message: "an item is not in Reminders any more")
                }
                guard allowed?.contains(list.calendarIdentifier) != false else {
                    throw Failure(code: "not-allowed", message: "an item is in a list that is not granted")
                }
                try checkWritable(list)
                return item
            }
        }

        private func fetch(_ store: EKEventStore, _ predicate: NSPredicate) throws -> [EKReminder] {
            final class Box: @unchecked Sendable { var found: [EKReminder]? }     // written once, before the signal
            let box = Box(), done = DispatchSemaphore(value: 0)
            store.fetchReminders(matching: predicate) { box.found = $0; done.signal() }
            guard done.wait(timeout: .now() + RemindersReader.fetchTimeout) == .success, let found = box.found else {
                throw Failure(code: "failed", message: "Reminders did not answer")
            }
            return found
        }

        private func describe(_ list: EKCalendar, in store: EKEventStore, open: Int) -> [String: Any] {
            ["id": list.calendarIdentifier, "title": list.title, "account": list.source?.title ?? "",
             "writable": list.allowsContentModifications, "open": open,
             "default": list.calendarIdentifier == store.defaultCalendarForNewReminders()?.calendarIdentifier]
        }

        private func describe(_ item: EKReminder) -> [String: Any] {
            func text(_ date: Date?) -> Any { date.map { $0.ISO8601Format() } ?? NSNull() }
            return ["id": item.calendarItemIdentifier, "list": item.calendar?.calendarIdentifier ?? "",
                    "title": item.title ?? "", "notes": item.notes ?? NSNull(), "url": item.url?.absoluteString ?? NSNull(),
                    "due": RemindersReader.due(item.dueDateComponents) ?? NSNull(),
                    "priority": RemindersReader.priority(item.priority), "completed": item.isCompleted,
                    "completed_at": text(item.completionDate), "created_at": text(item.creationDate),
                    "repeats": item.hasRecurrenceRules] as [String: Any]
        }
    }

    /// The moment a due date stands for; one without a zone is on this Mac's clock.
    static func instant(_ found: DateComponents?) -> Date? {
        guard let found else { return nil }
        var calendar = found.calendar ?? Calendar(identifier: .gregorian)
        calendar.timeZone = found.timeZone ?? .current
        return calendar.date(from: found)
    }

    /// A due date in the server's words. A time set in another zone is said on this Mac's clock.
    static func due(_ found: DateComponents?, zone: TimeZone = .current) -> [String: Any]? {
        guard var found, found.year != nil, found.month != nil, found.day != nil else { return nil }
        var calendar = Calendar(identifier: .gregorian)
        if found.hour != nil, let its = found.timeZone, its != zone {
            calendar.timeZone = its
            guard let date = calendar.date(from: found) else { return nil }
            calendar.timeZone = zone
            found = calendar.dateComponents([.year, .month, .day, .hour, .minute], from: date)
        }
        return ["date": String(format: "%04d-%02d-%02d", found.year ?? 0, found.month ?? 0, found.day ?? 0),
                "time": found.hour.map { String(format: "%02d:%02d", $0, found.minute ?? 0) } ?? NSNull()] as [String: Any]
    }
}
