import AppIntents
import SHAFTKit
import SwiftUI
import UIKit
import UserNotifications
import WidgetKit

/// The iPhone and iPad app's entry point: the app delegate takes the push token and notification taps, and hands them
/// to `AppModel`; `IOSRoot` draws the chats.
@main
struct SHAFTApp: App {
    @UIApplicationDelegateAdaptor(AppDelegate.self) private var delegate
    @Environment(\.scenePhase) private var scenePhase
    @AppStorage(AppTheme.storageKey) private var rawTheme = AppTheme.system.rawValue

    @State private var pendingInvitation: ContactInvitationLink?

    private var meetingClient: APIClient? { delegate.meetingClient }

    var body: some Scene {
        WindowGroup {
            IOSRoot(model: delegate.model, recorder: delegate.meetings, pendingInvitation: $pendingInvitation)
                .environment(delegate.locationSharing)
                .onChange(of: scenePhase, initial: true) {
                    if scenePhase != .active { delegate.model.session?.store?.flushDrafts() }
                    updateMeetingUploads()
                    if scenePhase == .background { delegate.reloadWidgetTimelines() }
                    if scenePhase == .active {
                        delegate.resumePhotoOriginals()
                        delegate.model.session?.store?.retryReceipts()
                        delegate.locationSharing.becameActive()
                        delegate.watch.updateMailboxKey()
                        Task { await delegate.model.refreshNotificationAuthorization() }
                    }
                }
                .overlay { UXFirstDraw().frame(width: 1, height: 1).allowsHitTesting(false) }
                .onChange(of: meetingClient.map(ObjectIdentifier.init)) {
                    delegate.reloadWidgetTimelines(force: true)     // paired, unpaired or paired anew
                    updateMeetingUploads()
                    delegate.resumePhotoOriginals()
                    delegate.configureMessageLocation()
                    delegate.locationSharing.updateSession()
                    UXApp.updateSession(delegate.model.session)
                    delegate.watch.updateMailboxKey()
                }
                #if DEBUG
                .task {
                    if let link = ProcessInfo.processInfo.environment["SHAFT_DEV_CONTACT_LINK"] {
                        pendingInvitation = ContactInvitationLink(link)
                    }
                }
                #endif
                .preferredColorScheme(AppTheme.stored(rawTheme).colorScheme)
                // shaft://chat/<instance>: the chat a notification tap opens, from a link or a shortcut.
                .onOpenURL { url in
                    if ChatStartLink.matches(url) {
                        UXLog.shared.record(.notice, "widget", ["kind": .word("start_chat")])
                    } else if url == AppLinks.waiting {
                        UXLog.shared.record(.notice, "widget", ["kind": .word("waiting")])
                    } else {
                        UXLog.shared.record(.notice, "link")
                    }
                    if url.scheme?.lowercased() == "shaft", url.host?.lowercased() == "invite" {
                        if let link = ContactInvitationLink(url.absoluteString) { pendingInvitation = link }
                        return
                    }
                    if AppLinks.opensContacts(url) {
                        delegate.model.openContacts = true
                        return
                    }
                    if ChatStartLink.matches(url) {
                        delegate.model.start(from: url)
                        return
                    }
                    if let destination = AppLinks.destination(in: url) {
                        delegate.model.open(destination)
                        return
                    }
                    let target = AppLinks.target(in: url)
                    delegate.model.notificationTapped(instance: target?.instance, cid: target?.cid)
                }
        }
    }

    private func updateMeetingUploads() {
        delegate.meetings.updateUploadContext(foreground: scenePhase == .active, client: meetingClient)
    }
}

@MainActor
final class AppDelegate: NSObject, UIApplicationDelegate, UNUserNotificationCenterDelegate {
    let model = AppModel()
    /// The one app delegate, for the CarPlay scene (UIKit makes its delegate by class name, with no way to hand it this).
    private(set) static weak var shared: AppDelegate?

    override init() {
        super.init()
        Self.shared = self
        let openChat: OpenInstanceChatIntent.ChatOpener = { [weak self] instance in
            UXLog.shared.record(.notice, "shortcut", ["action": .word("open_chat")])
            self?.model.notificationTapped(instance: instance)
        }
        AppDependencyManager.shared.add(dependency: openChat)
        let chatStart = ChatStartActions { [weak self] request in
            UXLog.shared.record(.notice, "shortcut", ["action": .word("start_chat")])
            self?.model.start(request)
        }
        AppDependencyManager.shared.add(dependency: chatStart)
        let meetingActions = MeetingIntentActions(
            start: { [weak self] _ in
                UXLog.shared.record(.notice, "shortcut", ["action": .word("record_meeting")])
                guard UIApplication.shared.applicationState != .background else {
                    return "Open SHAFT to record a meeting."
                }
                guard let recorder = self?.meetings else { return "Open SHAFT to record a meeting." }
                guard recorder.started == nil else { return "A meeting is already recording." }
                guard !recorder.starting else { return "A recording is already starting." }
                ReadAloudRequests.shared.stop()
                await recorder.start()
                if recorder.started != nil { return "Recording started" }
                if let problem = recorder.problem { return "\(problem)" }
                return "Could not start recording."
            },
            stop: { [weak self] in
                UXLog.shared.record(.notice, "shortcut", ["action": .word("stop_meeting")])
                guard let self, meetings.started != nil else { return "No meeting is recording." }
                meetings.stop()
                await meetings.settleActivity()
                if let problem = meetings.problem { return "\(problem)" }
                guard let session = model.session, !session.isDemo, session.store?.client != nil else {
                    return "Recording stopped. Pair with SHAFT to send it."
                }
                return "Recording stopped. Upload queued."
            })
        AppDependencyManager.shared.add(dependency: meetingActions)
        SystemMeetingActivity.endOrphans()          // a meeting's activity left by a crash: no recording runs now
    }

    lazy var meetings = IOSMeetingRecorder(
        audio: SystemMeetingAudio(settings: IOSMeetingRecorder.recordingSettings), audioUse: .shared,
        device: { UIDevice.current.name },
        transfer: meetingTransfer,
        holdAwake: {
            let task = BackgroundTask(name: "Meeting upload")
            return { task.end() }
        },
        startActivity: SystemMeetingActivity.start)
    private let meetingTransfer = MeetingTransfer(configuration: MeetingTransfer.background(identifier: AppDelegate.uploads))
    /// The background URL session the recordings' chunks go through.
    private static let uploads = (Bundle.main.bundleIdentifier ?? "shaft") + ".meeting-uploads"
    private static let photoUploads = (Bundle.main.bundleIdentifier ?? "shaft") + ".photo-original-uploads"
    let photoOriginals = PhotoOriginals(configuration: PhotoOriginals.background(identifier: AppDelegate.photoUploads),
                                        holdAwake: {
                                            let task = BackgroundTask(name: "Queue voice photo original")
                                            return { task.end() }
                                        })

    func resumePhotoOriginals() {
        guard let session = model.session else { return }
        // The Keychain may be locked before first unlock. A failed read is not an unpair.
        if session.store == nil, session.problem != nil, session.loss == nil { return }
        photoOriginals.resume(client: meetingClient)
    }

    var meetingClient: APIClient? {
        guard let session = model.session, !session.isDemo else { return nil }
        return session.store?.client
    }

    func reloadWidgetTimelines(force: Bool = false) {
        let fingerprint: Data?
        if let session = model.session, !session.isDemo, let store = session.store {
            fingerprint = store.widgetReloadFingerprint()
        } else if let session = model.session, session.credential == nil, session.problem == nil {
            fingerprint = Data()
        } else {
            fingerprint = nil
        }
        let defaults = UserDefaults.standard
        let key = "widgets.lastReload"
        if !force, let fingerprint, defaults.data(forKey: key) == fingerprint { return }
        defaults.set(fingerprint, forKey: key)
        WidgetCenter.shared.reloadAllTimelines()
    }

    lazy var locationSharing = LocationSharing { [weak self] in
        guard let session = self?.model.session, session.isPaired, !session.isDemo else { return nil }
        return session.store?.client
    }
    func configureMessageLocation() {
        guard locationSharing.supportsMessageLocation, let session = model.session, !session.isDemo,
              let store = session.store else { return }
        store.outbox.messageLocation = locationSharing.messageLocation(using: store.client)
    }

    /// The Apple Watch app's way to the server (it has none of its own).
    lazy var watch = WatchRelay(model: model, meetings: meetings) { [weak self] in
        guard let self, let client = meetingClient else { return }   // sent once SHAFT is paired
        await meetings.upload(client: client)
    }

    func application(_ application: UIApplication,
                     didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        #if os(iOS)
        ScreenAwake.shared.apply = { UIApplication.shared.isIdleTimerDisabled = $0 }
        #endif
        UXApp.start()
        HitchMonitor.start()
        Task.detached(priority: .utility) { MarkDraft.pruneAll() }
        #if DEBUG
        FrameMeter.startIfAsked()
        // SHAFT_START_DEMO=1 (SIMCTL_CHILD_SHAFT_START_DEMO through simctl): open the demo at launch, so the watch app
        // has the iPhone's sample instances for its App Store screenshot (AppStore/take-screenshots.sh).
        if ProcessInfo.processInfo.environment["SHAFT_START_DEMO"] == "1" { model.session?.startDemo() }
        // SHAFT_DEV_RECORD=1: start a meeting recording at launch, as Record does, to see the recording pill and the
        // Live Activity in a simulator (its microphone granted with `simctl privacy`).
        if ProcessInfo.processInfo.environment["SHAFT_DEV_RECORD"] == "1" {
            Task { [weak self] in
                try? await Task.sleep(for: .seconds(3))
                await self?.meetings.start()
            }
        }
        #endif
        configureMessageLocation()
        resumePhotoOriginals()
        locationSharing.updateSession()
        UXApp.updateSession(model.session)
        UNUserNotificationCenter.current().delegate = self
        // At launch, before anything waits: a watch message may be what woke the app.
        watch.start()
        Task {
            // APNs may change the token: register at every launch (§11.1).
            model.registerForRemoteNotifications = { UIApplication.shared.registerForRemoteNotifications() }
            await ApprovalNotification.install()
            if await model.requestNotifications() { application.registerForRemoteNotifications() }
            await model.refreshNotificationAuthorization()
        }
        return true
    }

    /// iOS sent the last chunk of a recording while the app was suspended or ended, and woke it: finish the meeting.
    func application(_ application: UIApplication, handleEventsForBackgroundURLSession identifier: String,
                     completionHandler: @escaping () -> Void) {
        if identifier == Self.photoUploads {
            var done: (() -> Void)? = completionHandler
            let task = BackgroundTask(name: "Voice photo original finished")
            task.onExpiration = {
                done?()
                done = nil
            }
            Task {
                await photoOriginals.deliverEvents()
                done?()
                done = nil
                task.end()
            }
            return
        }
        guard identifier == Self.uploads else { return completionHandler() }
        var done: (() -> Void)? = completionHandler
        let task = BackgroundTask(name: "Meeting upload finished")
        task.onExpiration = {
            done?()
            done = nil
        }
        Task {
            await meetingTransfer.deliverEvents()
            if let client = meetingClient { await meetings.upload(client: client) }
            done?()
            done = nil
            task.end()
        }
    }

    func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data) {
        model.didRegister(token: deviceToken)
    }

    func applicationWillTerminate(_ application: UIApplication) {
        model.session?.store?.flushDrafts()
    }

    func application(_ application: UIApplication, didFailToRegisterForRemoteNotificationsWithError error: any Error) {
        model.didFailToRegister(error)
    }

    // The center calls these off the main actor: read what is needed there, then hop. The chat on screen shows its
    // reply itself: no banner for it.
    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification)
        async -> UNNotificationPresentationOptions {
        let userInfo = notification.request.content.userInfo
        let instance = NotificationContent.approval(from: userInfo) == nil && !NotificationContent.contacts(from: userInfo)
            ? NotificationContent.instance(from: userInfo) : nil
        let cid = NotificationContent.cid(from: userInfo)
        let model = model
        return await MainActor.run { AppModel.presentation(for: instance, cid: cid, visibleChat: model.visibleChat) }
    }

    /// With the completion handler, not the `async` form: UIKit takes the app's snapshot inside that handler and ends
    /// the app when it is not on the main thread, and the `async` form calls it from wherever the method returned. Every
    /// notification tapped, and every button of one, crashed the app right after it was handled.
    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter,
                                            didReceive response: UNNotificationResponse,
                                            withCompletionHandler completionHandler: @escaping () -> Void) {
        nonisolated(unsafe) let response = response
        nonisolated(unsafe) let completionHandler = completionHandler
        Task {
            await respond(to: response)
            await MainActor.run { completionHandler() }
        }
    }

    private nonisolated func respond(to response: UNNotificationResponse) async {
        let content = response.notification.request.content
        UXApp.notification(content, action: response.actionIdentifier)
        let userInfo = content.userInfo
        let instance = NotificationContent.instance(from: userInfo)
        let cid = NotificationContent.cid(from: userInfo)
        let meeting = NotificationContent.meeting(from: userInfo)
        let reminder = NotificationContent.reminder(from: userInfo)
        let approval = NotificationContent.approval(from: userInfo)
        let contacts = NotificationContent.contacts(from: userInfo)
        if response.actionIdentifier != UNNotificationDefaultActionIdentifier {
            guard response.actionIdentifier != UNNotificationDismissActionIdentifier else { return }
            if MeetingEndNotification.isCategory(content.categoryIdentifier) {
                if let answer = MeetingEndNotification.Answer(actionIdentifier: response.actionIdentifier, content: content) {
                    await actOnMeetingEnd(answer)
                }
                return
            }
            if let approval, content.categoryIdentifier == ApprovalNotification.category,
               ApprovalNotification.action(response.actionIdentifier) != nil {
                await actOnApproval(approval, response.actionIdentifier)
                return
            }
            if let reminder, response.actionIdentifier == ReminderNotification.chooseIdentifier {
                await model.chooseReminderSnooze(reminder, firedFor: NotificationContent.reminderAt(from: userInfo))
                return
            }
            if let reminder, ReminderNotification.action(response.actionIdentifier) != nil {
                await actOnReminder(reminder, response.actionIdentifier, NotificationContent.reminderAt(from: userInfo))
                return
            }
            let request = NotificationQuestion.answer(actionIdentifier: response.actionIdentifier, userInfo: userInfo,
                typedText: (response as? UNTextInputNotificationResponse)?.userText,
                requestIdentifier: response.notification.request.identifier)
            await sendAnswer(request, instance: instance)
            return
        }
        let meetingQuestion = MeetingEndNotification.isCategory(content.categoryIdentifier)
        await MainActor.run {
            if contacts {
                model.openContacts = true
            } else if meetingQuestion {
                model.openMeetings = true
            } else {
                model.notificationTapped(instance: instance, cid: cid, meeting: meeting, reminder: reminder,
                                         approval: approval)
            }
        }
    }

    private func actOnMeetingEnd(_ answer: MeetingEndNotification.Answer) async {
        meetings.answer(answer)
        if meetings.started == nil { await meetings.settleActivity() }
    }

    private func actOnApproval(_ approval: String, _ action: String) async {
        let background = BackgroundTask(name: "Approval action")
        let send = Task { await model.actOnApprovalNotification(approval, actionIdentifier: action) }
        background.onExpiration = { send.cancel() }
        defer { background.end() }
        await send.value
        reloadWidgetTimelines(force: true)
    }

    private func actOnReminder(_ reminder: String, _ action: String, _ firedFor: String?) async {
        let background = BackgroundTask(name: "Reminder action")
        let send = Task { await model.actOnReminderNotification(reminder, actionIdentifier: action, firedFor: firedFor) }
        background.onExpiration = { send.cancel() }
        defer { background.end() }
        await send.value
        reloadWidgetTimelines(force: true)
    }

    private func sendAnswer(_ request: ChoiceAnswerRequest?, instance: String?) async {
        let background = BackgroundTask(name: "Notification answer")
        let send = Task { await model.answerNotification(request, instance: instance) }
        background.onExpiration = { send.cancel() }
        defer { background.end() }
        await send.value
        reloadWidgetTimelines(force: true)
    }
}
