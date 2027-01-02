import AppIntents
import AppKit
import SHAFTKit
import SwiftUI
import UserNotifications

/// The messages reader and browser host exit before the windowed app starts.
@main
enum SHAFTMain {
    @MainActor
    static func main() {
        if let status = MessagesReader.run() { exit(status) }
        if let status = BrowserHost.run() { exit(status) }
        if let message = MacDevSession.refusalMessage(directory: MacDevSession.directory,
                                                      bundleIdentifier: Bundle.main.bundleIdentifier) {
            try? FileHandle.standardError.write(contentsOf: Data((message + "\n").utf8))
            exit(64)
        }
        let browserLink = BrowserLink()
        if browserLink.isInstalledApp {
            for browser in BrowserLink.Browser.allCases { try? browserLink.repair(browser) }
        }
        SHAFTApp.main()
    }
}

/// The Mac app: the main, Meetings and Settings windows, and the menu commands.
/// The app delegate takes the push token and
/// notification clicks, hands them to `AppModel`, and keeps the app running with its window closed, so a push still
/// arrives and a click brings the window back on that chat.
struct SHAFTApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var delegate

    var body: some Scene {
        Window("SHAFT", id: MacRoot.windowID) {
            MacRoot(model: delegate.model, state: delegate.state, setup: delegate.setup, recorder: delegate.meetings)
                .environment(\.appUpdates, delegate.updates)
                .environment(\.sharedWindow, delegate.screenHost.shared)
                .environment(delegate.meetingPrompts)
                .environment(delegate.meetingEnd)
                .environment(delegate.locationSharing)
                .environment(delegate.macCommands)
                .environment(\.coworkSession, delegate.cowork)
                // Pairing, unpairing or another server: sharing follows the session (iOS does the same).
                .onChange(of: (delegate.model.session?.store?.client).map(ObjectIdentifier.init), initial: true) {
                    delegate.locationSharing.updateSession()
                    UXApp.updateSession(delegate.model.session)
                }
                // As iOS at each return to the front: a permission reset since is asked again (once per opt-in).
                .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
                    delegate.locationSharing.becameActive()
                }
                .overlay { UXFirstDraw().frame(width: 1, height: 1).allowsHitTesting(false) }
                .modifier(MacAppearance())
        }
        .defaultSize(width: 1100, height: 760)
        .commands {
            MacCommands(state: delegate.state, menu: delegate.state.menu)
            CommandGroup(after: .appInfo) { CheckForUpdatesCommand(updates: delegate.updates) }
            CommandGroup(replacing: .appTermination) {
                Button("Quit SHAFT") { delegate.quitFromMenu() }.keyboardShortcut("q")
            }
            CommandMenu("Meeting") { meetingItems }
        }

        Window("Meetings", id: MeetingsWindow.windowID) {
            Group {
                if let client = delegate.model.session?.store?.client {
                    MeetingsWindow(client: client, recorder: delegate.meetings, model: delegate.model)
                        .environment(delegate.meetingEnd)
                        .id(ObjectIdentifier(client))
                        .modifier(MacAppearance())
                } else {
                    MarkMessage("Meetings unavailable", message: Text("Pair this Mac in the SHAFT window first."))
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                }
            }
            .uxScreen("meetings.window")
            .uxWindow("meetings")
        }
        .defaultSize(width: 960, height: 700)

        // A separate window for an artifact opened from the inspector.
        WindowGroup("Artifact", id: ArtifactWindowRef.windowID, for: ArtifactWindowRef.self) { $ref in
            if let ref, let store = delegate.model.session?.store {
                ArtifactWindow(client: store.client, ref: ref, main: delegate.state)
                    .environment(store)
                    .environment(\.googleRelogin, delegate.model.session.flatMap { delegate.setup.googleRelogin(for: $0) })
                    .id(ObjectIdentifier(store.client))
                    .uxWindow("artifact")
                    .modifier(MacAppearance())
            } else {
                MarkMessage("Artifact unavailable", message: Text("Pair this Mac in the SHAFT window first."))
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .uxWindow("artifact")
            }
        }
        .defaultSize(width: 1000, height: 760)
        .restorationBehavior(.disabled)

        // A separate window for a document opened from the inspector.
        WindowGroup("Document", id: DocumentWindowRef.windowID, for: DocumentWindowRef.self) { $ref in
            if let ref, let store = delegate.model.session?.store {
                DocumentWindow(store: store, ref: ref, main: delegate.state)
                    .environment(\.googleRelogin, delegate.model.session.flatMap { delegate.setup.googleRelogin(for: $0) })
                    .id(ObjectIdentifier(store.client))
                    .uxWindow("document")
                    .modifier(MacAppearance())
            } else {
                MarkMessage("Document unavailable", message: Text("Pair this Mac in the SHAFT window first."))
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .uxWindow("document")
            }
        }
        .defaultSize(width: 900, height: 760)
        .restorationBehavior(.disabled)

        // One meeting in a window of its own: its tab dragged out.
        WindowGroup("Meeting", id: MeetingPage.windowID, for: String.self) { $id in
            if let id, let store = delegate.model.session?.store {
                MeetingPage(client: store.client, id: id, instances: store)
                    .docksAsTab(delegate.state) { $0.openTab(.meeting(id: id)) }
                    .id(ObjectIdentifier(store.client))
                    .uxWindow("meeting")
                    .modifier(MacAppearance())
            } else {
                MarkMessage("Meeting unavailable", message: Text("Pair this Mac in the SHAFT window first."))
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .uxWindow("meeting")
            }
        }
        .defaultSize(width: 800, height: 760)
        .restorationBehavior(.disabled)

        // Meeting recording from the menu bar, also with the window closed (docs/meetings.md).
        MenuBarExtra {
            meetingItems
            Divider()
            CoworkMenuItems(session: delegate.cowork, open: delegate.openCoworkThread)
            SharedWindowMenuItems(shared: delegate.screenHost.shared)
            MacCommandsMenuItems(host: delegate.macCommands)
        } label: {
            MeetingMenuLabel(recorder: delegate.meetings, coworkListening: delegate.cowork.showsBadge,
                             coworkFlash: delegate.cowork.flash)
        }

        Settings {
            MacSettings(model: delegate.model, setup: delegate.setup, updates: delegate.updates, state: delegate.state)
                .environment(delegate.locationSharing)
                .environment(\.macMailbox, delegate.mailbox)
                .environment(delegate.screenHost)
                .environment(delegate.macCommands)
                .environment(\.coworkSession, delegate.cowork)
                .uxWindow("settings")
                .modifier(MacAppearance())
        }
        .defaultSize(width: 760, height: 560)
        .windowResizability(.contentMinSize)
    }
}

extension SHAFTApp {
    private var meetingItems: MeetingMenuItems {
        MeetingMenuItems(recorder: delegate.meetings, show: { [state = delegate.state] in state.show(.meetings) },
                         openWindow: { [state = delegate.state] in state.openMeetingsWindow() })
    }
}

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate, UNUserNotificationCenterDelegate {
    let model = MacDevSession.model() ?? AppModel()
    let state = MacState()
    /// The setup gate: the wizard, or pairing with this Mac's SHAFT without a link.
    let setup = MacSetup()
    /// Self-update, in the Developer ID download only (`AppUpdates`, `UpdateFeed`).
    let updates = AppUpdates()
    let mailbox = MacMailbox()
    let screenHost = ScreenHost()
    let macCommands = MacCommandHost(configuration: .app())
    /// Meeting recording: the capture, and sending each recording to the paired server.
    /// A dev run (`SHAFT_DEV_DIR`) keeps its recordings in that folder: at launch the recorder sends every pending one to
    /// the paired server, and a dev run's server is a fixture, never the place for the operator's real recordings.
    lazy var meetings = MeetingRecorder(client: { [weak self] in self?.model.session?.store?.client },
                                        folder: MacDevSession.directory?.appending(path: "Meetings", directoryHint: .isDirectory)
                                            ?? MeetingRecorder.defaultFolder)
    /// The floating suggestion to record a meeting about to start, or a call just joined (Settings → Meetings).
    lazy var meetingPrompts = MeetingPrompter(recorder: meetings, client: { [weak self] in self?.model.session?.store?.client })
    /// Asks, and stops, when the meeting being recorded seems over.
    lazy var meetingEnd = MeetingEndPrompter(recorder: meetings)
    /// Says over the call that the recording's microphone changed, went silent or is gone.
    lazy var meetingMicrophone = MeetingMicrophonePrompter(recorder: meetings)
    /// This Mac's share of the operator's location (Settings → Location), on while it is paired with a real server.
    lazy var locationSharing = LocationSharing { [weak self] in
        guard let session = self?.model.session, session.isPaired, !session.isDemo else { return nil }
        return session.store?.client
    }
    /// Co-work's audio, notifications and confirmations (a dev run's driver reads its cues).
    private(set) var coworkSystem: CoworkMacSystem?
    lazy var cowork: CoworkSession = {
        let system = CoworkMacSystem { [weak self] in self?.meetings.isRecording == true }
        coworkSystem = system
        return CoworkSession(system: system) { [weak self] in
            guard let session = self?.model.session, !session.isDemo else { return nil }
            return session.store
        }
    }()
    private lazy var coworkHotKeys = CoworkHotKeys(session: cowork)
    #if DEBUG
    func devCancelCoworkTalk() -> String { coworkHotKeys.devCancelTalk() }
    #endif
    private var keyMonitor: Any?
    private var tabMouseMonitor: Any?
    private var paneMonitor: Any?
    @AppStorage(AppTheme.storageKey) private var rawTheme = AppTheme.system.rawValue

    override init() {
        super.init()
        LinkWindows.main = state
        updates.speaking = { [weak self] in
            ReadAloudRequests.shared.voiceOpen || DictationUnderWay.shared.dictation != nil
                || self.map { $0.meetings.isRecording || $0.meetings.starting || $0.cowork.showsBadge } == true
        }
        let openChat: OpenInstanceChatIntent.ChatOpener = { [weak self] instance in
            guard let self else { return }
            UXLog.shared.record(.notice, "shortcut", ["action": .word("open_chat")])
            model.notificationTapped(instance: instance)
            state.bringForward()
        }
        AppDependencyManager.shared.add(dependency: openChat)
        let meetingActions = MeetingIntentActions(
            start: { [weak self] online in
                UXLog.shared.record(.notice, "shortcut", ["action": .word("record_meeting")])
                guard let recorder = self?.meetings else { return "Open SHAFT to record a meeting." }
                guard !recorder.isRecording else { return "A meeting is already recording." }
                guard !recorder.starting else { return "A recording is already starting." }
                await recorder.start(online: online)
                if recorder.isRecording { return "Recording started" }
                if case .failed(let problem) = recorder.phase { return "\(problem)" }
                return "Could not start recording."
            },
            stop: { [weak self] in
                UXLog.shared.record(.notice, "shortcut", ["action": .word("stop_meeting")])
                guard let self, meetings.isRecording else { return "No meeting is recording." }
                await meetings.stop()
                if model.session?.store?.client == nil { return "Recording stopped. Pair with SHAFT to send it." }
                if let warning = meetings.warning { return "\(warning) Upload queued." }
                return "Recording stopped. Upload queued."
            })
        AppDependencyManager.shared.add(dependency: meetingActions)
    }

    func applicationWillFinishLaunching(_ notification: Notification) {
        UXApp.start()
        UXApp.updateSession(model.session)
        AppTheme.stored(rawTheme).apply()
        screenHost.trackWorkspace()
    }

    func applicationDidBecomeActive(_ notification: Notification) {
        UXApp.presence(true)
        mailbox.refreshIfOff()
    }

    func applicationDidResignActive(_ notification: Notification) {
        model.session?.store?.flushDrafts()
        UXApp.presence(false)
    }

    func applicationWillTerminate(_ notification: Notification) {
        macCommands.shutDown()
        // The Mac's quit put off, and asked again: it comes straight here, asking nothing (measured, macOS 27). What is
        // being saved still gets a few seconds.
        let end = ContinuousClock.now + .seconds(5)
        while quit.running, .now < end { RunLoop.main.run(mode: .default, before: .now + 0.05) }
        if quit.running { quit.leave() }
        model.session?.store?.flushDrafts()
        UXApp.presence(false)
        UXLog.shared.flush()
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        state.presence.observeInstances(model)
        mailbox.observe(model)
        screenHost.observe(model)
        macCommands.observe(model)
        // A recording whose upload did not finish (the app quit, no server) goes out once the session has opened.
        Task { [weak self] in
            try? await Task.sleep(for: .seconds(15))
            await self?.meetings.sendPending()
        }
        HitchMonitor.start()
        meetingPrompts.start()
        meetingEnd.start()
        meetingMicrophone.start()
        #if DEBUG
        FrameMeter.startIfAsked()
        #endif
        UNUserNotificationCenter.current().delegate = self
        cowork.startMonitoring()
        coworkHotKeys.start()
        keyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] event in
            guard let self, self.handlesLocalShortcut(event) else { return event }
            return nil
        }
        tabMouseMonitor = NSEvent.addLocalMonitorForEvents(matching: [.otherMouseDown, .otherMouseUp]) {
            [weak self] event in
            guard let self, self.state.takesTabMouse(event) else { return event }
            return nil
        }
        paneMonitor = NSEvent.addLocalMonitorForEvents(matching: .leftMouseDown) { [weak self] event in
            self?.state.notePaneClick(event)
            return event
        }
        #if DEBUG
        MacDevDriver.delegateMonitor = { [weak self] event in
            guard let self else { return .some(event) }
            return self.handlesLocalShortcut(event) ? .some(nil) : .some(event)
        }
        #endif
        model.registerForRemoteNotifications = { NSApplication.shared.registerForRemoteNotifications() }
        Task { await ApprovalNotification.install() }
        if MacDevSession.asksForNotifications {
            Task {
                // During setup the wizard's Permissions step asks, on a click; a Mac in use is asked at launch.
                if model.session?.isPaired == true, !setup.wizardOpen {
                    await model.enableNotifications()
                    return
                }
                // APNs may change the token: register at every launch once notifications are allowed.
                let settings = await UNUserNotificationCenter.current().notificationSettings()
                if [.authorized, .provisional].contains(settings.authorizationStatus) {
                    model.registerForRemoteNotifications?()
                }
            }
        }
        MacDevSession.pairIfAsked(model)
        #if DEBUG
        MacDevDriver.start(state: state, model: model, delegate: self)
        #endif
    }

    /// What each quit is answered, and what is saved and asked before the app goes.
    private lazy var quit = AppQuit(late: String(localized: "The last changes are not saved yet."), steps: .init(
        pages: { [unowned self] in
            named = NSApp.windows.compactMap(\.attachedSheet)
            return holding.map { $0.page.review(in: $0.window) } + Self.sheets
        },
        ask: { await PageGuard.goesAnyway(String(localized: "Quit and lose what is not saved?"), stay: String(localized: "Don't Quit"),
                                          go: String(localized: "Quit Anyway"), losing: $0) },
        talk: {
            guard VoiceScreenModel.hasWorkForQuit else { return nil }
            return { limit in await VoiceScreenModel.closeForQuit(within: limit) }
        },
        keepTalk: { VoiceScreenModel.keepForQuit() },
        finish: { [unowned self] in
            coworkHotKeys.stop()
            cowork.shutdown()
            meetings.finishForQuit()
        },
        reply: { NSApp.reply(toApplicationShouldTerminate: $0) },
        quit: { [unowned self] in quitNow() }))

    /// The sheets that were open when the pages were last looked at: what is written in these was asked about.
    private var named: [NSWindow] = []

    private var holding: [(page: PageGuard, window: NSWindow?)] {
        let main = PageCloseDelegate.main
        return (state.store == nil ? [] : state.tabs.holding.map { ($0, main) }) + PageCloseDelegate.holding.map { ($0.page, $0.window) }
    }

    /// What is open over a window, whatever it is: a quit cannot save it, and says so, unless the page under it does.
    private static var sheets: [QuitReview.Page] {
        NSApp.windows.compactMap { window in
            guard let panel = window.attachedSheet else { return nil }
            return QuitReview.Page(name: window.title, sheet: .init(over: window, panel: panel), settle: { String(localized: "A panel is open over this window: what is written in it would be lost.") }, reopen: {})
        }
    }

    /// ⌘Q. With a sheet open AppKit refuses every quit with a beep and never asks the app: this asks, naming the sheet. The
    /// sheet itself must go on refusing until then: let through, SwiftUI closes it before the app is asked, and what was
    /// written in it goes without a word (measured, macOS 27). A quit from elsewhere is still refused while it is open.
    func quitFromMenu() {
        guard NSApp.windows.contains(where: { $0.attachedSheet != nil }) else { return NSApp.terminate(nil) }
        if askToQuit(byMac: false) == .now { quitNow() }
    }

    private func askToQuit(byMac: Bool) -> AppQuit.Answer {
        model.session?.store?.flushDrafts()
        let answer = quit.asked(byMac: byMac)
        if quit.watched, heldTimer?.isValid != true { answerIfHeld() }     // ⌘Q held down asks again and again
        return answer
    }

    /// The Mac is shutting down, restarting or logging out: the quit event says so.
    private static var askedByMac: Bool {
        guard let event = NSAppleEventManager.shared().currentAppleEvent else { return false }
        let key = AEKeyword(kAEQuitReason)
        guard let why = event.attributeDescriptor(forKeyword: key) ?? event.paramDescriptor(forKeyword: key) else { return false }
        return [kAEQuitAll, kAEShutDown, kAERestart, kAEReallyLogOut].contains { OSType($0) == why.typeCodeValue || OSType($0) == why.enumCodeValue }
    }

    /// Text typed is saved and talk finished first, then a recording's file (review 2026-11-27: a quit left an .m4a without
    /// its index, which no decoder opens); it is sent at the next launch. The window and the menu bar say a recording is
    /// running; a Sparkle update relaunch also comes here, as an ordinary quit (`AppQuit`).
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        return switch askToQuit(byMac: Self.askedByMac) {
        case .now: .terminateNow
        case .later: .terminateLater
        case .no: .terminateCancel
        }
    }

    /// From the next turn, not from within the task that saved: nothing on the main actor runs while that one waits.
    private func quitNow() {
        RunLoop.main.perform(inModes: [.common]) { [self] in
            MainActor.assumeIsolated {
                // What is lost with a sheet was asked about: it lets the app go now. One opened since goes on refusing.
                let sheets = named.filter { $0.isVisible && $0.preventsApplicationTerminationWhenModal }
                named = []
                sheets.forEach { $0.preventsApplicationTerminationWhenModal = false }
                NSApp.terminate(nil)
                sheets.forEach { $0.preventsApplicationTerminationWhenModal = true }
                quit.stayed()                                   // refused by AppKit: the pages take typing again
                holding.forEach { $0.page.reopen?() }
            }
        }
    }

    /// Looks whether the saving can go on (`AppQuit.held`), also while an alert keeps every task waiting.
    private func answerIfHeld() {
        heldSince = .now
        let timer = Timer(timeInterval: 0.25, repeats: true) { [weak self] timer in
            nonisolated(unsafe) let timer = timer
            MainActor.assumeIsolated { self?.checkHeld(timer) ?? timer.invalidate() }
        }
        heldTimer = timer
        for mode in [RunLoop.Mode.common, .modalPanel] { RunLoop.main.add(timer, forMode: mode) }
    }

    private func checkHeld(_ timer: Timer) {
        if quit.held(for: ContinuousClock.now - heldSince) { NSSound.beep() }   // the alert in front is to be answered first
        if !quit.watched { timer.invalidate() }
    }

    private var heldTimer: Timer?
    private var heldSince = ContinuousClock.now

    /// A push still arrives, and the Dock icon still shows the badge, with the window closed.
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    /// The Dock icon clicked with no window open brings the window back.
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
        if !hasVisibleWindows { state.bringForward() }
        return true
    }

    func application(_ application: NSApplication, didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data) {
        model.didRegister(token: deviceToken)
    }

    func application(_ application: NSApplication, didFailToRegisterForRemoteNotificationsWithError error: any Error) {
        model.didFailToRegister(error)
    }

    func openCoworkThread(_ target: ChatTarget) {
        model.notificationTapped(instance: target.instance, cid: target.cid)
        state.bringForward()
    }

    private func handlesLocalShortcut(_ event: NSEvent) -> Bool {
        if cowork.shortcuts.isRecording { return false }
        if let window = event.window, MacRoot.isMain(window), state.store != nil, state.takesTabKey(event) { return true }
        if event.charactersIgnoringModifiers == "\u{1b}", cowork.canClearManually {
            UXLog.shared.record(.control, "shortcut", ["action": .word("cowork_clear"), "via": .word("key")])
            cowork.clear()
            return true
        }
        return slashFocusesComposer(event)
    }

    /// "/" writes, as on the web: it focuses the composer unless the keyboard is already in a text field.
    private func slashFocusesComposer(_ event: NSEvent) -> Bool {
        let flags = event.modifierFlags.intersection([.command, .control, .option])
        guard event.characters == "/", flags.isEmpty, let window = event.window,
              window.identifier?.rawValue.hasPrefix(MacRoot.windowID) == true, state.currentScreen != nil else {
            return false
        }
        if let field = window.firstResponder as? NSTextView, field.isEditable { return false }
        UXLog.shared.record(.control, "shortcut", ["action": .word("focus_composer"), "via": .word("key")])
        state.focusComposer()
        return true
    }

    // The center calls these off the main actor: read what is needed there, then hop. The chat on screen in the
    // window in front shows its reply itself: no banner for it.
    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification)
        async -> UNNotificationPresentationOptions {
        let identifier = notification.request.identifier
        let coworkPrefix = CoworkMacSystem.notificationPrefix
        if identifier.hasPrefix(coworkPrefix) {
            let id = String(identifier.dropFirst(coworkPrefix.count))
            return await cowork.canPresentNotification(id: id) ? [.banner, .list] : []
        }
        let userInfo = notification.request.content.userInfo
        let instance = NotificationContent.approval(from: userInfo) == nil && !NotificationContent.contacts(from: userInfo)
            ? NotificationContent.instance(from: userInfo) : nil
        let cid = NotificationContent.cid(from: userInfo)
        let model = model
        return await MainActor.run { AppModel.presentation(for: instance, cid: cid, visibleChats: model.visibleChats) }
    }

    /// A notification clicked: the window comes forward (opened again if it was closed) on that chat.
    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter,
                                            didReceive response: UNNotificationResponse) async {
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
            if let approval, response.notification.request.content.categoryIdentifier == ApprovalNotification.category,
               ApprovalNotification.action(response.actionIdentifier) != nil {
                await model.actOnApprovalNotification(approval, actionIdentifier: response.actionIdentifier)
                return
            }
            if let reminder, response.actionIdentifier == ReminderNotification.chooseIdentifier {
                let firedFor = NotificationContent.reminderAt(from: userInfo)
                await MainActor.run {
                    model.chooseReminderSnooze(reminder, firedFor: firedFor)
                    state.bringForward()
                }
                return
            }
            if let reminder, ReminderNotification.action(response.actionIdentifier) != nil {
                await actOnReminder(reminder, response.actionIdentifier, NotificationContent.reminderAt(from: userInfo))
                return
            }
            let request = NotificationQuestion.answer(actionIdentifier: response.actionIdentifier, userInfo: userInfo,
                typedText: (response as? UNTextInputNotificationResponse)?.userText,
                requestIdentifier: response.notification.request.identifier)
            await model.answerNotification(request, instance: instance)
            return
        }
        await MainActor.run {
            if contacts {
                model.openContacts = true
            } else {
                model.notificationTapped(instance: instance, cid: cid, meeting: meeting, reminder: reminder,
                                         approval: approval)
            }
            // A meeting's or a reminder's shows in the main window's detail pane (MacChats); a chat's opens that chat.
            state.bringForward()
        }
    }

    private func actOnReminder(_ reminder: String, _ action: String, _ firedFor: String?) async {
        await model.actOnReminderNotification(reminder, actionIdentifier: action, firedFor: firedFor)
    }
}

/// The Settings window (⌘,). Before pairing it shows General, Appearance and Permissions.
struct MacSettings: View {
    let model: AppModel
    let setup: MacSetup
    let updates: AppUpdates
    let state: MacState

    var body: some View {
        Group {
            if let session = model.session {
                SettingsView(session: session)
                    .environment(\.serverUpdater, setup.updater(for: session))
                    .environment(\.serverRestartFallback, setup.restartFallback(for: session))
                    .environment(\.phoneAccess, setup.phoneAccess(for: session))
                    .environment(\.serverKeys, setup.serverKeys(for: session))
                    .environment(\.googleRelogin, setup.googleRelogin(for: session))
                    .environment(\.addInstance, {
                        setup.addInstance(session)
                        state.bringForward()
                    })
            } else {
                SettingsView(session: nil)
            }
        }
        .environment(model)
        .environment(\.appUpdates, updates)
        #if DEBUG
        .environment(\.contactsDevRequest, state.contactsDevRequest)
        #endif
        .containerBackground(Color.canvas, for: .window)
    }
}

private struct MacAppearance: ViewModifier {
    @AppStorage(AppTheme.storageKey) private var rawTheme = AppTheme.system.rawValue

    func body(content: Content) -> some View {
        content.onChange(of: rawTheme, initial: true) { _, raw in AppTheme.stored(raw).apply() }
    }
}

private extension AppTheme {
    @MainActor func apply() {
        switch self {
        case .system: NSApp.appearance = nil
        case .light: NSApp.appearance = NSAppearance(named: .aqua)
        case .dark: NSApp.appearance = NSAppearance(named: .darkAqua)
        }
    }
}

private extension View {
    func uxWindow(_ name: UXWord) -> some View {
        onAppear { UXLog.shared.record(.notice, "window", ["kind": .word(name)]) }
    }
}
