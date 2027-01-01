import Foundation
import UserNotifications

/// The notification service extensions' work (§11): the APNs payload carries only the title, the badge and what the
/// push is about, by id; the body is fetched from `/app/v1/push/latest` over the tailnet with the app's shared
/// credential. Any failure (not paired, offline, too slow, its event gone) leaves the notification title only.
public enum NotificationContent {
    static var carPlayCategoryOptions: UNNotificationCategoryOptions {
        #if os(iOS)
        .allowInCarPlay
        #else
        []
        #endif
    }

    /// An instance's ordinary message. CarPlay shows and reads only notifications whose category allows it, and in the
    /// car an instance speaks with one of these. No category elsewhere.
    static var messageCategory: String {
        #if os(iOS)
        "shaft.message"
        #else
        ""
        #endif
    }

    static var messageNotificationCategory: UNNotificationCategory {
        UNNotificationCategory(identifier: "shaft.message", actions: [], intentIdentifiers: [],
                               options: carPlayCategoryOptions)
    }

    /// The instance a notification is about: the payload's `instance` (PLAN §2.2), for the tap to open its chat.
    /// Nil for an empty one: a push about no instance (a meeting) carries `""`.
    public static func instance(from userInfo: [AnyHashable: Any]) -> String? {
        guard let instance = userInfo["instance"] as? String, !instance.isEmpty else { return nil }
        return instance
    }

    /// The meeting a notification is about (ready or failed): the payload's `meeting`, for the tap to open it.
    public static func meeting(from userInfo: [AnyHashable: Any]) -> String? {
        guard let meeting = userInfo["meeting"] as? String, !meeting.isEmpty else { return nil }
        return meeting
    }

    /// The reminder a notification is about (fallen due): the payload's `reminder`, for Done/Snooze and the tap.
    public static func reminder(from userInfo: [AnyHashable: Any]) -> String? {
        guard let reminder = userInfo["reminder"] as? String, !reminder.isEmpty else { return nil }
        return reminder
    }

    /// The approval a notification asks for: the payload's `approval`, for Approve/Decline and the tap.
    public static func approval(from userInfo: [AnyHashable: Any]) -> String? {
        guard let approval = userInfo["approval"] as? String, !approval.isEmpty else { return nil }
        return approval
    }

    public static func contacts(from userInfo: [AnyHashable: Any]) -> Bool {
        guard let address = userInfo["url"] as? String, let url = URL(string: address) else { return false }
        return AppLinks.opensContacts(url)
    }

    /// The firing of the reminder the notification shows (`reminder_at`), for its buttons.
    public static func reminderAt(from userInfo: [AnyHashable: Any]) -> String? {
        userInfo["reminder_at"] as? String
    }

    /// The thread a notification is about: the payload's `cid` (a chat id, or `"from"` for the From feed), or the one
    /// the extension found in the event it showed. Nil from a server before threads: the tap opens the instance's
    /// default conversation.
    public static func cid(from userInfo: [AnyHashable: Any]) -> String? {
        guard let cid = userInfo["cid"] as? String, !cid.isEmpty else { return nil }
        return cid
    }

    /// The push's own event, a random id: two pushes close together each show their own. Nil from an older server.
    public static func event(from userInfo: [AnyHashable: Any]) -> String? {
        guard let event = userInfo["event"] as? String, !event.isEmpty else { return nil }
        return event
    }

    /// What to show for a push: its own event (`choose`). Nil on any failure. `session` is for
    /// tests; the extension's own is ephemeral, with `timeout` on the whole fetch.
    public static func fetch(instance: String?, cid: String? = nil, meeting: String? = nil, reminder: String? = nil,
                             approval: String? = nil, event: String? = nil, store: any CredentialStore,
                             timeout: TimeInterval = 20, session: URLSession? = nil) async -> Filled? {
        guard let credential = try? store.load() else { return nil }
        let own: URLSession? = session == nil ? {
            let configuration = URLSessionConfiguration.ephemeral
            configuration.timeoutIntervalForRequest = timeout
            configuration.timeoutIntervalForResource = timeout
            return URLSession(configuration: configuration)
        }() : nil
        defer { own?.finishTasksAndInvalidate() }
        let client = APIClient(credential: credential, session: session ?? own!)
        guard let latest = try? await client.pushLatest(instance: instance, meeting: meeting, reminder: reminder,
                                                        approval: approval, event: event) else { return nil }
        return choose(latest, instance: instance, cid: cid, meeting: meeting, reminder: reminder,
                      approval: approval, event: event)
    }

    /// The event to show: the one named by the push when supported by the server. Otherwise, the newest for
    /// `instance` (or the newest of all when the payload named none), of the thread
    /// `cid` when the payload named one and an event of it is there. Nil when no event of the instance matches: a body
    /// from another instance's chat would be wrong, so the title stays alone. A push about a meeting shows only that
    /// meeting's event.
    public static func choose(_ latest: PushLatest, instance: String?, cid: String? = nil,
                              meeting: String? = nil, reminder: String? = nil, approval: String? = nil,
                              event eventID: String? = nil) -> Filled? {
        var events = latest.events
        if let eventID, events.contains(where: { $0.event != nil }) {
            events = events.filter { $0.event == eventID }
        }
        if let approval {   // an approval's push shows only its own event, and no buttons without its text
            guard let event = events.last(where: { $0.approval == approval }),
                  !event.body.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return nil }
            var filled = Filled(title: event.title, body: event.body, badge: latest.badge, instance: nil)
            filled.approval = approval
            return filled
        }
        if let reminder {   // a reminder's push shows only its own event, with Done and Snooze
            guard let event = events.last(where: { $0.reminder == reminder }) else { return nil }
            var filled = Filled(title: event.title, body: event.body, badge: latest.badge, instance: nil)
            filled.reminder = reminder
            filled.reminderAt = event.reminderAt
            filled.grouped = event.grouped == true
            return filled
        }
        if let meeting {
            guard let event = events.last(where: { $0.meeting == meeting }) else { return nil }
            var filled = Filled(title: event.title, body: event.body, badge: latest.badge, instance: nil)
            filled.meeting = meeting
            return filled
        }
        let messages = events.filter { $0.approval == nil }
        let mine = instance.map { name in messages.filter { $0.instance == name } } ?? messages
        let event = cid.flatMap { cid in mine.last { $0.cid == cid } } ?? mine.last
        guard let event else { return nil }
        var filled = Filled(title: event.title, body: event.body, badge: latest.badge, instance: event.instance,
                            cid: event.cid)
        filled.question = event.question
        return filled
    }

    /// What `fetch` found, to lay onto the notification.
    public struct Filled: Sendable, Equatable {
        public var title: String
        public var body: String
        public var badge: Int
        public var instance: String?
        /// The thread the event is about (`PushEvent.cid`): kept in `userInfo["cid"]`, so the tap opens it.
        public var cid: String?
        public var question: NotificationQuestion? = nil
        /// The meeting the event is about: kept in `userInfo["meeting"]`, so the tap opens it.
        public var meeting: String? = nil
        /// The reminder the event is about: kept in `userInfo["reminder"]`, with the reminder category's actions.
        public var reminder: String? = nil
        public var reminderAt: String? = nil
        /// It tells several reminders (`PushEvent.grouped`): no Done or Snooze, which would act on one of them.
        public var grouped = false
        /// The approval the event asks for: kept in `userInfo["approval"]`, with the approval category's actions.
        public var approval: String? = nil

        public init(title: String, body: String, badge: Int, instance: String?, cid: String? = nil) {
            self.title = title
            self.body = body
            self.badge = badge
            self.instance = instance
            self.cid = cid
        }

        public func apply(to content: UNMutableNotificationContent) {
            if !title.isEmpty { content.title = title }
            content.body = body
            content.badge = NSNumber(value: badge)
            if let instance {
                content.threadIdentifier = instance
                content.userInfo["instance"] = instance
            }
            if let cid { content.userInfo["cid"] = cid }
            if let meeting { content.userInfo["meeting"] = meeting }
            content.categoryIdentifier = instance == nil || meeting != nil ? "" : NotificationContent.messageCategory
            if let reminder {
                content.userInfo["reminder"] = reminder
                if let reminderAt { content.userInfo["reminder_at"] = reminderAt }
                content.categoryIdentifier = grouped ? NotificationContent.messageCategory : ReminderNotification.category
            }
            if let approval, !body.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                content.userInfo["approval"] = approval
                content.categoryIdentifier = ApprovalNotification.showsWhole(body) ? ApprovalNotification.category : ""
            }
            content.userInfo.removeValue(forKey: "question_file")
            content.userInfo.removeValue(forKey: "question_option_count")
            if let question {
                content.userInfo["question_file"] = question.file
                content.userInfo["cid"] = question.cid
                if let category = question.category {
                    content.categoryIdentifier = category.identifier
                    content.userInfo["question_option_count"] = question.choices.options.count
                }
            }
        }
    }
}

/// One notification in a service extension: delivers exactly once, whichever comes first — the body fetched, or the
/// system's "time is up" (`serviceExtensionTimeWillExpire`), which delivers the title alone.
public final class NotificationDelivery: @unchecked Sendable {
    private let lock = NSLock()
    private var content: UNMutableNotificationContent?
    private var handler: ((UNNotificationContent) -> Void)?

    public init(content: UNMutableNotificationContent, handler: @escaping (UNNotificationContent) -> Void) {
        self.content = content
        self.handler = handler
    }

    /// Fetch the body and deliver. Runs `NotificationContent.fetch` with the shared Keychain credential.
    public func run(store: any CredentialStore, timeout: TimeInterval = 20) {
        let (instance, cid, meeting, reminder, approval, event) = lock.withLock {
            (content.flatMap { NotificationContent.instance(from: $0.userInfo) },
             content.flatMap { NotificationContent.cid(from: $0.userInfo) },
             content.flatMap { NotificationContent.meeting(from: $0.userInfo) },
             content.flatMap { NotificationContent.reminder(from: $0.userInfo) },
             content.flatMap { NotificationContent.approval(from: $0.userInfo) },
             content.flatMap { NotificationContent.event(from: $0.userInfo) })
        }
        Task {
            let filled = await NotificationContent.fetch(instance: instance, cid: cid, meeting: meeting,
                                                         reminder: reminder, approval: approval, event: event,
                                                         store: store, timeout: timeout)
            if filled != nil {
                await QuestionCategoryRegistry.shared.ensureFixedCategories()
            }
            await self.deliverAfterRegistration(filled) { category in
                await QuestionCategoryRegistry.shared.register(category)
            }
        }
    }

    /// Expiry may deliver the original content while registration waits. A late completion cannot deliver again.
    func deliverAfterRegistration(_ filled: NotificationContent.Filled?,
                                  register: @Sendable (NotificationQuestion.Category) async -> Bool) async {
        guard lock.withLock({ handler != nil }) else { return }
        if let category = filled?.question?.category, !(await register(category)) {
            deliver(nil)
            return
        }
        deliver(filled)
    }

    /// Deliver with the body when there is one, else as it came. A second call does nothing.
    public func deliver(_ filled: NotificationContent.Filled?) {
        let (content, handler): (UNMutableNotificationContent?, ((UNNotificationContent) -> Void)?) = lock.withLock {
            defer {
                self.content = nil
                self.handler = nil
            }
            return (self.content, self.handler)
        }
        guard let content, let handler else { return }
        filled?.apply(to: content)
        handler(content)
    }

    /// The system's time is up: deliver the title alone.
    public func expire() {
        deliver(nil)
    }
}

/// The app's own links: `shaft://chat/<instance>` opens that instance's chat, as a notification tap does;
/// `shaft://chat/<instance>/<cid>` one thread of it (`cid` `from`: its From feed).
public enum AppLinks {
    public static func chat(_ instance: String, cid: String? = nil) -> URL? {
        URL(string: "shaft://chat/\(instance)" + (cid.map { "/\($0)" } ?? ""))
    }

    public static func opensContacts(_ url: URL) -> Bool {
        URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems?.contains {
            $0.name == "contacts" && $0.value == "1"
        } == true
    }

    /// The instance a link names, nil for any other link (or a name the server could not have: §1.3).
    public static func instance(in url: URL) -> String? {
        target(in: url)?.instance
    }

    /// The instance a link names and the thread, when it names one.
    public static func target(in url: URL) -> ChatTarget? {
        guard url.scheme == "shaft", url.host() == "chat" else { return nil }
        let parts = url.pathComponents.dropFirst()
        let name = parts.first ?? ""
        guard Self.isName(name) else { return nil }
        let cid = parts.dropFirst().first
        guard let cid else { return ChatTarget(instance: name, cid: nil) }
        return Self.isName(cid) ? ChatTarget(instance: name, cid: cid) : nil
    }

    static func isName(_ text: String) -> Bool {
        let allowed = CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")
        return !text.isEmpty && text.unicodeScalars.allSatisfy(allowed.contains)
    }
}

/// A conversation a notification or a link asks for: the instance, and the thread (a chat id, `"from"`) when it names
/// one. `ref` is what the app opens; nil leaves it to the instance's default.
public struct ChatTarget: Hashable, Sendable {
    public var instance: String
    public var cid: String?

    public init(instance: String, cid: String? = nil) {
        self.instance = instance
        self.cid = cid
    }

    public var ref: ChatRef? { ChatRef(cid: cid) ?? .from }
}
