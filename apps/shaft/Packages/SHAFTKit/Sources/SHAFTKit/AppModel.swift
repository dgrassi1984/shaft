import Foundation
import Observation
import UserNotifications
#if os(macOS)
import AppKit
#endif

/// What both app entry points hold: the session (or why it could not open), the push token's way to the server, and
/// the chat a notification tap asked for. The platform delegates (UIKit, AppKit) feed it; the UI reads it.
@MainActor
@Observable
public final class AppModel {
    public private(set) var session: SHAFTSession?
    /// Why the session could not open (the Keychain group missing from the build, unreadable storage).
    public private(set) var startupError: String?
    /// Why the system gave no push token, when it did not.
    public private(set) var pushError: String?
    /// The chat a notification tap (or a link) asked for, its thread when it named one: the UI opens it, then sets this
    /// to nil.
    public var openChat: ChatTarget?
    /// The meeting a notification tap asked for (ready or failed): the Meetings screen opens on it, then sets this to
    /// nil.
    public var openMeeting: String?
    /// A recording question notification tap asks the shell to show Meetings, then sets this to false.
    public var openMeetings = false
    /// The reminder a notification tap asked for: the Reminders screen opens on it, then sets this to nil.
    public var openReminder: String?
    public struct ReminderSnoozeFocus: Equatable, Sendable {
        public let id: String
        public let firedFor: String?
    }
    public var openReminderSnooze: ReminderSnoozeFocus?
    /// The approval a notification tap asked for. The screen consumes it after saving the card to highlight.
    public var openApproval: String?
    /// A page link asks the shell to open this artifact or document.
    public var openPage: SidebarPin?
    /// A question the Waiting for you list opened: its chat scrolls to it once its feed has it, then sets this to nil.
    public var openQuestion: QuestionFocus?
    /// A document or artifact opened from Unread. Its chat clears the request and opens it in the side panel.
    public var openDocument: DocumentFocus?
    /// A Contacts notification or link asks the shell to show the contact list.
    public var openContacts = false
    /// A widget's row or count asks for the Waiting for you screen: the shell shows it, then sets this to false.
    public var openWaiting = false
    /// A widget or a control asks to write, dictate or talk: the chat does it once on screen, then sets this to nil.
    public var startChat: ChatStartRequest?

    /// Open the chat a widget's or a control's button names (nil: the one last open) and start there. Without a
    /// pairing the app opens on its first screen, and nothing waits to start behind it.
    public func start(_ request: ChatStartRequest) {
        guard let session, session.isPaired, !session.isDemo else { return }
        startChat = request
        if let instance = request.instance { openChat = ChatTarget(instance: instance) }
    }

    /// The Lock Screen's Talk. A link another app made starts nothing.
    public func start(from url: URL) {
        guard let credential = session?.credential,
              let request = ChatStartLink.request(from: url, credential: credential) else { return }
        start(request)
    }

    /// Open what a widget's row links to.
    public func open(_ destination: AppDestination) {
        switch destination {
        case .waiting: openWaiting = true
        case .reminder(let id): openReminder = id
        case .approval(let id): openApproval = id
        case .meeting(let id): openMeeting = id
        case .page(let pin): openPage = pin
        }
    }
    /// The chat on screen while the app is in front (its thread's `cid`, `"from"`, or nil for the current chat), nil
    /// otherwise: a notification about it shows no banner.
    public var visibleChat: ChatTarget? { visibleChats.last }
    /// Every chat on screen: the Mac shows two side by side. The latest shown last.
    public private(set) var visibleChats: [ChatTarget] = []

    public func chatShown(_ chat: ChatTarget) {
        if !visibleChats.contains(chat) { visibleChats.append(chat) }
    }

    public func chatHidden(_ chat: ChatTarget) {
        if visibleChats.contains(chat) { visibleChats.removeAll { $0 == chat } }
    }

    private let start: () throws -> SHAFTSession

    public convenience init() {
        self.init(start: {
            UserDefaults.standard.removeObject(forKey: "artifacts.seen")
            #if os(iOS)
            // The app's defaults disappear on uninstall; the shared Keychain item does not.
            try PairingStore(store: KeychainStore.forMainBundle()).forgetOnFirstLaunch(defaults: .standard)
            #endif
            return try SHAFTSession.standard()
        })
    }

    /// `start` opens the session; a failure is `startupError`, and `retryStart()` runs it again.
    init(start: @escaping () throws -> SHAFTSession) {
        self.start = start
        retryStart()
    }

    /// Run the startup again (the Try again of the "could not start" screen), e.g. after the cause was removed.
    public func retryStart() {
        do {
            session = try start()
            startupError = nil
            connectBadge()
        } catch {
            session = nil
            startupError = "SHAFT could not start: \(error.localizedDescription)"
        }
    }

    public init(session: SHAFTSession) {
        self.start = { session }
        self.session = session
        connectBadge()
    }

    private func connectBadge() {
        session?.onBadge = { [weak self] count in self?.setBadge(count) }
    }

    /// Whether the system lets SHAFT notify (nil until read): Settings offers Allow when undecided and the system's
    /// notification settings when denied (2026-11-27: a refusal at first launch left push off for good, unsaid).
    public private(set) var notificationAuthorization: UNAuthorizationStatus?
    /// This device's Time Sensitive Notifications setting (nil until read).
    public private(set) var timeSensitiveSetting: UNNotificationSetting?
    /// Registers for remote notifications on this platform; set by the app delegate.
    public var registerForRemoteNotifications: (@MainActor () -> Void)?

    private nonisolated static func readNotificationSettings() async -> (UNAuthorizationStatus, UNNotificationSetting) {
        let settings = await UNUserNotificationCenter.current().notificationSettings()
        return (settings.authorizationStatus, settings.timeSensitiveSetting)
    }

    public func refreshNotificationAuthorization() async {
        let (authorization, timeSensitive) = await Self.readNotificationSettings()
        notificationAuthorization = authorization
        timeSensitiveSetting = timeSensitive
        #if os(macOS)
        await session?.reregisterPushIfChanged(timeSensitive: "unsupported")
        #else
        await session?.reregisterPushIfChanged(timeSensitive: PushRegistrar.timeSensitiveValue(timeSensitive))
        #endif
    }

    /// Whether to offer the one-time iOS Time Sensitive Notifications prompt right after notifications are allowed
    /// at first launch or pairing. Never shown in the demo, when already enabled, or after it was offered once.
    nonisolated public static func shouldOfferTimeSensitive(authorization: UNAuthorizationStatus?,
                                                            setting: UNNotificationSetting?,
                                                            alreadyOffered: Bool,
                                                            isDemo: Bool) -> Bool {
        var allowed = authorization == .authorized || authorization == .provisional
        #if os(iOS)
        allowed = allowed || authorization == .ephemeral
        #endif
        return allowed && setting == .disabled && !alreadyOffered && !isDemo
    }

    /// Settings' Allow Notifications: ask, and register for a push token when allowed.
    public func enableNotifications() async {
        if await requestNotifications() {
            pushError = nil
            registerForRemoteNotifications?()
        }
        await refreshNotificationAuthorization()
    }

    /// Ask for alerts, badges and sounds. True when allowed; the caller then registers for remote notifications.
    public func requestNotifications() async -> Bool {
        do {
            var options: UNAuthorizationOptions = [.alert, .badge, .sound]
            #if os(iOS)
            options.insert(.carPlay)
            #endif
            return try await UNUserNotificationCenter.current().requestAuthorization(options: options)
        } catch {
            pushError = error.localizedDescription
            return false
        }
    }

    /// The system's APNs token: sent to the server now, and again after a pairing.
    public func didRegister(token: Data) {
        pushError = nil
        Task {
            let timeSensitive = await PushRegistrar.currentTimeSensitive()
            await session?.registerPush(token: token, timeSensitive: timeSensitive)
        }
    }

    public func didFailToRegister(_ error: any Error) {
        pushError = "No push token: \(error.localizedDescription)"
    }

    /// As below, with several chats on screen: each shows its own reply.
    nonisolated public static func presentation(for instance: String?, cid: String? = nil, visibleChats: [ChatTarget])
        -> UNNotificationPresentationOptions {
        let shown = visibleChats.first { $0.instance == instance && ($0.cid ?? ChatRef.fromID) == (cid ?? ChatRef.fromID) }
        return presentation(for: instance, cid: cid, visibleChat: shown)
    }

    /// How a notification that arrives while the app is open shows: nothing but the badge for the chat already on
    /// screen (its feed shows the reply), a banner for another conversation. A push without cid names Main.
    nonisolated public static func presentation(for instance: String?, cid: String? = nil, visibleChat: ChatTarget?)
        -> UNNotificationPresentationOptions {
        if let instance, let visibleChat, instance == visibleChat.instance, (cid ?? ChatRef.fromID) == (visibleChat.cid ?? ChatRef.fromID) {
            return [.badge]
        }
        return [.banner, .list, .sound, .badge]
    }

    /// Open the destination named by a notification tap.
    public func notificationTapped(instance: String?, cid: String? = nil, meeting: String? = nil,
                                   reminder: String? = nil, approval: String? = nil) {
        if let approval { openApproval = approval }
        else if let reminder { openReminder = reminder }
        else if let meeting { openMeeting = meeting }
        else if let instance { openChat = ChatTarget(instance: instance, cid: cid) }
    }

    public func chooseReminderSnooze(_ reminder: String, firedFor: String?) {
        openReminderSnooze = ReminderSnoozeFocus(id: reminder, firedFor: firedFor)
        notificationTapped(instance: nil, reminder: reminder)
    }

    /// Notification actions run without opening a chat. Every refusal, including an answer made elsewhere, is shown.
    public func answerNotification(_ request: ChoiceAnswerRequest?, instance: String?) async {
        let reason: String
        do {
            guard var request, let instance else {
                throw APIError.badLink("The notification has no valid question or answer. Open the chat to answer it.")
            }
            guard let client = session?.store?.client else { throw APIError.notPaired }
            // An iPhone notification can be answered from the Watch, and the app is not told which.
            request.surface = .unknown
            _ = try await client.answer(instance, request)
            return
        } catch {
            reason = APIError.from(error)?.message ?? "Sending was interrupted. Open the chat to check the answer."
        }
        let content = UNMutableNotificationContent()
        content.title = "Answer not sent"
        content.body = "Your answer was not sent. \(reason)"
        content.sound = .default
        // No instance metadata: this failure must show a banner even when its chat is already visible.
        let notification = UNNotificationRequest(identifier: "answer-failed-" + (request?.mid ?? UUID().uuidString),
                                                  content: content, trigger: nil)
        do {
            try await UNUserNotificationCenter.current().add(notification)
        } catch {
            pushError = "\(content.body) The failure notification could not be posted: \(error.localizedDescription)"
        }
    }

    /// A reminder notification's Done or Snooze, without opening the app. A refusal (finished elsewhere) is shown.
    public func actOnReminderNotification(_ reminder: String, actionIdentifier: String, firedFor: String? = nil) async {
        guard let (act, snooze) = ReminderNotification.action(actionIdentifier) else { return }
        let reason: String
        do {
            guard let client = session?.store?.client else { throw APIError.notPaired }
            _ = try await client.reminder(reminder, act, ReminderAction(preset: snooze, firedFor: firedFor))
            return
        } catch {
            reason = APIError.from(error)?.message ?? "The request was interrupted. Open Reminders to check it."
        }
        let content = UNMutableNotificationContent()
        content.title = act == .complete ? "Reminder not marked done" : "Reminder not snoozed"
        content.body = reason
        content.sound = .default
        let notification = UNNotificationRequest(identifier: "reminder-failed-" + reminder, content: content, trigger: nil)
        try? await UNUserNotificationCenter.current().add(notification)
    }

    public func actOnApprovalNotification(_ approval: String, actionIdentifier: String) async {
        guard let act = ApprovalNotification.action(actionIdentifier) else { return }
        let reason: String
        do {
            guard let client = session?.store?.client else { throw APIError.notPaired }
            let changed = try await client.approval(approval, act)
            guard let failure = changed.failureReason else { return }
            reason = failure
        } catch {
            reason = APIError.from(error)?.message ?? "The request was interrupted. Open Approvals to check it."
        }
        let content = UNMutableNotificationContent()
        content.title = act == .approve ? "Approval failed" : "Decline failed"
        content.body = reason
        content.sound = .default
        content.userInfo["approval"] = approval
        let notification = UNNotificationRequest(identifier: "approval-failed-" + approval, content: content, trigger: nil)
        try? await UNUserNotificationCenter.current().add(notification)
    }

    /// Show the server's badge (§12) on the app icon.
    public func setBadge(_ count: Int) {
        UNUserNotificationCenter.current().setBadgeCount(count) { _ in }
        #if os(macOS)
        NSApp.dockTile.badgeLabel = count > 0 ? "\(count)" : nil
        #endif
    }
}
