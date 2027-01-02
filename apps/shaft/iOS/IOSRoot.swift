import SHAFTKit
import SwiftUI
import UIKit
import UserNotifications

/// The iPhone and iPad layouts over the shared views. A phone shows the chat full screen, the conversations in a drawer
/// from the leading side (`PhoneDrawer`). An iPad shows the instances in a sidebar beside the chat, at every window size:
/// one layout, so a resize or a turn keeps the chat and the open document where they are (spec §5). The chat last open
/// comes back at launch, and a notification tap opens its chat, its thread when it names one. An instance's threads are
/// listed under it, in the drawer and the sidebar alike. Meetings and Reminders show where a chat does: in the iPad's
/// detail pane, pushed over the chat on a phone.
struct IOSRoot: View {
    let model: AppModel
    let recorder: IOSMeetingRecorder
    @Binding var pendingInvitation: ContactInvitationLink?
    @Environment(\.openURL) private var openURL
    @Environment(\.scenePhase) private var scenePhase
    @Environment(LocationSharing.self) private var locationSharing: LocationSharing?
    @AppStorage("notifications.timeSensitiveOffered") private var timeSensitiveOffered = false
    private enum PermissionOffer {
        case timeSensitive, arrival
    }
    @State private var permissionOffer: PermissionOffer?
    @State private var carSetup = false
    @State private var settings = false
    @State private var place = SidebarPlace.chat

    /// Whether SessionRoot shows the chats, where each navigation stack holds the bar itself.
    private var showsChats: Bool {
        guard let store = model.session?.store else { return false }
        if case .needsNewerServer = store.compatibility { return false }
        return true
    }

    var body: some View {
        SessionRoot(model: model) { session, store in
            ChatsLayout(session: session, store: store, recorder: recorder, place: $place, settings: $settings)
                .task { await VoiceReporter.atLaunch(client: store.client) }
        }
        .sheet(isPresented: $settings) {
            SettingsView(session: model.session)
                .environment(model)
        }
        .sheet(isPresented: $carSetup) {
            if let locationSharing {
                NavigationStack {
                    CarSetupSection(offersSharing: true)
                        .settingsForm()
                        .toolbar {
                            ToolbarItem(placement: .confirmationAction) {
                                Button(String(localized: "Done", table: "CarSetup")) { carSetup = false }
                            }
                        }
                }
                .environment(locationSharing)
                .task(id: scenePhase) {
                    if scenePhase == .active { await locationSharing.refresh() }
                }
            }
        }
        .modifier(ContactInvitationPresenter(session: model.session, pending: $pendingInvitation,
                                             enabled: !settings))
        // A link opened while Settings shows would wait unseen behind it.
        .onChange(of: pendingInvitation) { _, link in if link != nil { settings = false } }
        // No chats shown (pairing, a server too old, a start that failed): a recording started from Siri or Shortcuts
        // stays in sight, with Stop, over whatever shows instead.
        .modifier(RecordingInset(recorder: recorder, place: $place, active: !showsChats))
        .onChange(of: place) { _, shown in
            if shown == .meetings { recorder.markProblemSeen() }
            if shown != .reminders {
                model.openReminder = nil
                model.openReminderSnooze = nil
            }
        }
        // A notification about a meeting or a reminder shows it.
        .onChange(of: model.openMeeting, initial: true) { _, meeting in if meeting != nil { place = .meetings } }
        .onChange(of: model.openMeetings, initial: true) { _, requested in
            guard requested else { return }
            settings = false
            place = .meetings
            model.openMeetings = false
        }
        .onChange(of: model.openApproval, initial: true) { _, approval in if approval != nil { place = .approvals } }
        .onChange(of: model.openReminder, initial: true) { _, reminder in if reminder != nil { place = .reminders } }
        .task(id: permissionOfferCheck) {
            guard permissionOfferCheck.canPresent else { return }
            // Give Settings or the previous alert time to dismiss before presenting the next alert.
            do { try await Task.sleep(for: .milliseconds(400)) }
            catch { return }
            checkPermissionOffers()
        }
        .alert(permissionOffer == .arrival ? Text(LocationSharing.arrivalWarningTitle)
               : Text("Allow Time Sensitive Notifications"), isPresented: showingPermissionOffer,
               presenting: permissionOffer) { offer in
            switch offer {
            case .timeSensitive:
                Button("Open Notification Settings") {
                    if let url = URL(string: UIApplication.openNotificationSettingsURLString) { openURL(url) }
                }
            case .arrival:
                if let locationSharing {
                    Button(locationSharing.arrivalFixTitle) {
                        Task {
                            if await locationSharing.fixArrivalDetection(), let url = LocationSharing.settingsURL {
                                openURL(url)
                            }
                        }
                    }
                }
            }
            Button(String(localized: "Not Now", table: "ArrivalDetection"), role: .cancel) {}
        } message: { offer in
            switch offer {
            case .timeSensitive:
                Text("Turn on Time Sensitive Notifications for SHAFT so urgent alerts you ask for in chat can pass a Focus. Also allow Time Sensitive Notifications in Settings → Focus.")
            case .arrival:
                Text(locationSharing?.arrivalWarningMessage ?? "")
            }
        }
    }

    private var showingPermissionOffer: Binding<Bool> {
        Binding(get: { permissionOffer != nil }, set: { if !$0 { permissionOffer = nil } })
    }

    private struct PermissionOfferCheck: Equatable {
        let canPresent: Bool
        let client: ObjectIdentifier?
        let notifications: UNAuthorizationStatus?
        let timeSensitive: UNNotificationSetting?
        let arrival: ArrivalDetection?
        let hasLocationAccess: Bool
        let waitingPlaces: [String]
        let carWaiting: Bool
        let carSeen: Bool
    }

    private var permissionOfferCheck: PermissionOfferCheck {
        let session = model.session
        let canPresent = !settings && !carSetup && scenePhase == .active
            && permissionOffer == nil && session?.isDemo != true
        let canOfferArrival = showsChats && locationSharing?.supportsMessageLocation == true
            && locationSharing?.isUnsupported == false && locationSharing?.deletionPending == false
            && locationSharing?.arrivalPermissionPending == false
        return PermissionOfferCheck(
            canPresent: canPresent, client: session?.store.map { ObjectIdentifier($0.client) },
            notifications: model.notificationAuthorization, timeSensitive: model.timeSensitiveSetting,
            arrival: canOfferArrival ? locationSharing?.arrivalDetection : nil,
            hasLocationAccess: locationSharing?.instances?.isEmpty == false,
            waitingPlaces: locationSharing?.waitingPlaces ?? [],
            carWaiting: locationSharing?.carWaiting == true, carSeen: locationSharing?.car != nil)
    }

    private func checkPermissionOffers() {
        guard permissionOfferCheck.canPresent else { return }
        if let auth = model.notificationAuthorization,
           auth == .authorized || auth == .provisional || auth == .ephemeral,
           model.timeSensitiveSetting == .enabled {
            timeSensitiveOffered = true
        }
        if AppModel.shouldOfferTimeSensitive(authorization: model.notificationAuthorization,
                                             setting: model.timeSensitiveSetting,
                                             alreadyOffered: timeSensitiveOffered, isDemo: false) {
            timeSensitiveOffered = true
            permissionOffer = .timeSensitive
            return
        }
        guard permissionOfferCheck.arrival != nil, let session = model.session, session.isPaired,
              let client = session.store?.client, let locationSharing else { return }
        if locationSharing.takeArrivalOffer(using: client, isDemo: session.isDemo) {
            permissionOffer = .arrival
        } else if locationSharing.takeCarOffer(using: client) {
            carSetup = true
        }
    }
}

/// A screen pushed over the phone's chat: a sidebar destination, or an earlier chat.
private enum PhoneRoute: Hashable {
    case place(SidebarPlace)
    case archived(ArchivedRoute)
}

struct ChatsLayout: View {
    let session: SHAFTSession
    let store: InstancesStore
    let recorder: IOSMeetingRecorder
    /// What shows where the chat does: the chat, Meetings or Reminders.
    @Binding var place: SidebarPlace
    @Binding var settings: Bool
    @Environment(AppModel.self) private var model
    @Environment(ContactsStore.self) private var contactsStore
    @AppStorage("chat.last") private var last = ""
    @State private var selection: ChatSelection?
    @State private var path: [ArchivedRoute] = []
    /// The page over a chat just opened, about to close (`open`): a newer choice cancels it.
    @State private var uncovering: Task<Void, Never>?
    @State private var switching = false
    @Environment(\.openURL) private var openURL
    @State private var contactsVisit = 0
    @State private var workVisit = WorkVisit()
    /// The iPad's contact conversation pushed over Contacts: here, so leaving Contacts takes it away. Left in Contacts'
    /// own state it stayed over the next destination, Calendar chosen and Morgan still shown (2026-12-15).
    @State private var contactOpen: String?
    @State private var columns = NavigationSplitViewVisibility.all
    @State private var compactColumn = NavigationSplitViewColumn.detail
    /// The documents, not the operator, put the sidebar away: closing them brings it back.
    @State private var sidebarCollapsed = false
    /// The inspector on screen: a moment after `showDocuments` where the sidebar has to go first.
    @State private var inspector = false
    @State private var inspectorRestore: Task<Void, Never>?
    @State private var sidebarLeaving = false
    @State private var resized = Date.distantPast
    @State private var shell = ChatShell(sheetsDocuments: UIDevice.current.userInterfaceIdiom == .phone)

    // In three steps: as one chain the compiler gives up type-checking it on a busy Mac.
    var body: some View {
        arriving
        .onAppear(perform: restore)
        .onDisappear { inspectorRestore?.cancel() }
        .onChange(of: shell.screen.map(ObjectIdentifier.init)) {
            inspectorRestore?.cancel()
            fitColumns()
        }
        .onChange(of: shell.screen?.openDocument) { inspectorRestore?.cancel() }
        .onChange(of: shell.screen?.showDocuments) { inspectorRestore?.cancel() }
        .onChange(of: store.instances.map(\.name)) { restore() }
        .onChange(of: model.openChat) { _, target in
            guard let target else { return }
            openNotification(target)
            model.openChat = nil
        }
        // A server without an archive: its row went from the sidebar, and its screen goes with it.
        .onChange(of: store.loaded && !store.hasArchive, initial: true) { _, missing in
            if missing, place == .archive { place = .chat }
        }
        // Threads read: the default named by its thread, an ended thread given way.
        .onChange(of: store.threadStates) {
            if let settled = store.settle(selection) { selection = settled }
        }
    }

    private var screens: some View {
        Group {
            if shell.sheetsDocuments {
                phone
            } else {
                pad
            }
        }
        .environment(shell)
        // The drawer adds itself (PhoneDrawer).
        .environment(\.chatCovered, settings || place != .chat)
        .environment(\.pageCovered, settings)
        .environment(\.openApprovals, { show(.approvals) })
        .environment(\.openWork, { instance in
            show(.work)
            workVisit.instance = instance
        })
    }

    /// What asks for a screen from outside: a notification, a link, a widget.
    private var arriving: some View {
        screens
        .onChange(of: model.openApproval) { _, approval in
            guard approval != nil else { return }
            switching = false
            settings = false
        }
        .onChange(of: model.openContacts, initial: true) { _, requested in
            guard requested else { return }
            switching = false
            settings = false
            contactsVisit += 1
            show(.contacts)
            model.openContacts = false
        }
        .onChange(of: model.openPage, initial: true) { _, pin in
            guard let pin else { return }
            model.openPage = nil
            shell.screen?.dismissPresentations()
            switching = false
            settings = false
            show(.page(store.pins.first { $0.id == pin.id } ?? pin))
        }
        .onChange(of: model.openWaiting, initial: true) { _, requested in
            guard requested else { return }
            shell.screen?.dismissPresentations()
            switching = false
            settings = false
            show(.work)
            model.openWaiting = false
        }
        // Write, dictate or talk in the chat last open: it comes to the front, and ChatScreen starts. One with an
        // instance opens that chat through `openChat`.
        .onChange(of: model.startChat?.id, initial: true) {
            guard let request = model.startChat, request.instance == nil else { return }
            shell.screen?.dismissPresentations()
            switching = false
            settings = false
            show(.chat)
            aimStart()
        }
        .onChange(of: model.openReminder) { _, reminder in if reminder != nil { switching = false } }
        .onChange(of: model.openMeeting) { _, meeting in if meeting != nil { switching = false } }
        // Whatever set it (the sidebar, a notification, the recording pill): an earlier chat pushed over the last
        // one goes, and a collapsed iPad split shows the pane (review 2026-11-30).
        .onChange(of: place) { _, shown in
            contactOpen = shown.keeping(contact: contactOpen, chosen: false)
            fitColumns()                 // the documents give the sidebar back where no chat shows them
            guard shown != .chat else { return }
            switching = false
            inspectorRestore?.cancel()
            path.removeAll()
            compactColumn = .detail
        }
    }

    private var phone: some View {
        // Meetings, Reminders and the rest are pushed over the chat, Back returning to it (HIG: a destination is pushed on
        // a phone, not presented over it). All through the stack's path: with a `navigationDestination(isPresented:)` for
        // each, SwiftUI on a busy device could read those bindings and redraw the pushed screen thousands of times, the
        // app frozen meanwhile. One `navigationDestination(item:)` for all stopped that, but a page opened from Work's
        // detail then came up underneath it (2026-12-22).
        PhoneDrawer(isOpen: $switching, opens: place == .chat && path.isEmpty) {
            NavigationStack(path: phonePath) {
                chat.navigationDestination(for: PhoneRoute.self) { phoneScreen($0) }
            }
            .environment(\.openConversationSwitcher, { switching = true })
            .environment(\.openReminders, {
                logPlace(.reminders)
                place = .reminders
            })
        } panel: {
            NavigationStack { switcher }
                .environment(store)
                .environment(contactsStore)
        }
    }

    /// The phone's drawer: the iPad's sidebar, with a Close.
    private var switcher: some View {
        InstancesList(switcher: true, selection: Binding(get: { selection }, set: { chosen in
            if let chosen {
                logPlace(.chat)
                open(chosen)
                switching = false
            }
        }), settings: {
            switching = false
            settings = true
        }, meetings: session.isDemo ? nil : {
            leaveSwitcher(for: .meetings)
        }, approvals: {
            leaveSwitcher(for: .approvals)
        }, work: {
            leaveSwitcher(for: .work)
        }, unread: {
            leaveSwitcher(for: .unread)
        }, contacts: {
            leaveSwitcher(for: .contacts)
        }, calendar: {
            leaveSwitcher(for: .calendar)
        }, artifacts: {
            leaveSwitcher(for: .artifacts)
        }, archive: {
            leaveSwitcher(for: .archive)
        }, reminders: {
            leaveSwitcher(for: .reminders)
        }, openArtifact: { pin in
            leaveSwitcher(for: .page(pin))
        }, openArchived: { route in
            switching = false
            openArchived(route)
        })
        .listStyle(.plain)
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .cancellationAction) {
                Button { switching = false } label: { Image(systemName: "xmark") }.accessibilityLabel("Close")
            }
        }
    }

    /// A destination chosen in the drawer: in place under it at once, so it is what the drawer uncovers as it goes. Its
    /// push would run across the drawer's own way out.
    private func leaveSwitcher(for destination: SidebarPlace) {
        logPlace(destination)
        if destination == .work { workVisit = WorkVisit(revision: workVisit.revision + 1) }
        var still = Transaction()
        still.disablesAnimations = true
        withTransaction(still) { place = destination }
        switching = false
    }

    private var pad: some View {
        NavigationSplitView(columnVisibility: $columns, preferredCompactColumn: $compactColumn) {
            // No chat row is chosen while Meetings or Reminders show: a tap on the chat last shown opens it again.
            InstancesList(selection: Binding(get: { place == .chat ? selection : nil },
                                             set: { chosen in
                                                 guard let chosen else { return }
                                                 logPlace(.chat)
                                                 open(chosen)
                                             }),
                          settings: { settings = true },
                          meetings: session.isDemo ? nil : { show(.meetings) },
                          approvals: { show(.approvals) },
                          work: { show(.work) },
                          unread: { show(.unread) },
                          contacts: { show(.contacts) },
                          calendar: { show(.calendar) },
                          artifacts: { show(.artifacts) },
                          archive: { show(.archive) },
                          reminders: { show(.reminders) },
                          place: place,
                          recordingSince: recorder.started,
                          openArtifact: { show(.page($0)) }, openArchived: openArchived, sidebarVisible: columns != .detailOnly)
                .navigationSplitViewColumnWidth(min: 260, ideal: 340, max: 380)   // threads' titles: 300 cut them at ~15 letters
        } detail: {
            NavigationStack(path: Binding(get: { path }, set: { routes in
                if routes.isEmpty, !path.isEmpty { logPopToRoot() }
                path = routes
            })) {
                padDetail
                    // Registered here, not in Contacts: a destination left behind by a screen that went stayed on top.
                    .navigationDestination(item: $contactOpen) { id in
                        ContactDestination(id: id, instances: store, isDemo: session.isDemo)
                            .environment(contactsStore)
                            .modifier(RecordingInset(recorder: recorder, place: $place))
                    }
                    .navigationDestination(for: ArchivedRoute.self) { route in
                        // The stack's environment does not reach its pushed views (found on the Mac): an
                        // earlier chat's screen needs the shell for its own documents.
                        ArchivedChatView(route: route, openThread: { ref in
                            open(ChatSelection(route.instance, ref), clearing: true)
                        }) { popToRoot() }
                            .modifier(RecordingInset(recorder: recorder, place: $place))
                            .environment(shell)
                    }
            }
            .environment(shell)
            .background(SidebarTiles(overlays: documentsTakeSidebar))
        }
        .navigationSplitViewStyle(.balanced)
        // The documents beside the chat, outside its navigation stack (ChatShell): inside it, their own pages
        // were pushed onto the chat's stack.
        .documentsInspector(shell, store: store,
                            isPresented: Binding(get: { place == .chat && inspector }, set: inspectorChanged))
        // The system turns an inspector into a sheet at compact width, keeping what it shows. It would stay beside the
        // chat down to about 680 pt: under 700 there is no room for both (spec §5), so that band reads as compact.
        .environment(\.horizontalSizeClass, shell.documentsCover ? .compact : .regular)
        .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { width in
            shell.width = width
            resized = .now
            fitColumns()
        }
        .onChange(of: shell.screen?.showDocuments) { fitColumns() }
        .onChange(of: columns) { columnsChanged() }
    }

    /// The sidebar's toggle stays in the header while the documents have its room: there the operator's tap lays the
    /// sidebar over the chat (`SidebarTiles`), for a moment, and that is left alone. A change the resize made is asked
    /// again: leaving compact width shows the sidebar.
    private func columnsChanged() {
        if documentsTakeSidebar && inspector && !sidebarLeaving && columns != .detailOnly
            && Date.now.timeIntervalSince(resized) > 0.5 { return }
        fitColumns()
    }

    /// The system's own changes to the inspector. In a resize that turns it between column and sheet, it closes it and
    /// opens it again with what it held: that close is not the operator's, and acted on it would lose the open document.
    /// It also opens it unasked, restoring a window whose documents were open or reopening them after a turn of the
    /// device: left alone that is an empty column, so the documents follow.
    private func inspectorChanged(_ open: Bool) {
        inspectorRestore?.cancel()
        if !open {
            if Date.now.timeIntervalSince(resized) > 0.5 { shell.screen?.showDocuments = false }
        } else if let screen = shell.screen {
            inspectorRestore = Task { @MainActor in
                do { try await Task.sleep(for: .seconds(0.3)) }
                catch { return }
                guard !Task.isCancelled, shell.screen === screen else { return }
                // A restored screen may already have documents open. Reconcile its columns just as a manual open does.
                screen.showDocuments = true
                fitColumns()
            }
        }
    }

    /// Under 1000 pt, sidebar, chat and documents do not fit together.
    private var documentsTakeSidebar: Bool {
        place == .chat && shell.screen?.showDocuments == true && shell.collapsesSidebar
    }

    /// Open documents put the sidebar away where all three do not fit; it comes back when they close or the window has
    /// room again. Asked again when the split view changes its columns (leaving compact width shows the sidebar).
    /// A new inspector waits for that collapse to end: presented during it, the split view drops it unseen.
    private func fitColumns() {
        if documentsTakeSidebar {
            if columns != .detailOnly {
                sidebarCollapsed = true
                columns = .detailOnly
                sidebarLeaving = true
                Task {
                    try? await Task.sleep(for: .seconds(0.4))
                    sidebarLeaving = false
                    fitColumns()
                }
            }
        } else if sidebarCollapsed {
            sidebarCollapsed = false
            columns = .all
        }
        let open = shell.screen?.showDocuments == true
        if !open || !sidebarLeaving { inspector = open }
    }

    /// The iPad's detail pane: the chat chosen, Meetings or Reminders.
    @ViewBuilder
    private var padDetail: some View {
        switch place {
        case .chat: chat
        case .meetings: meetingsScreen(.pane)
        case .reminders: remindersScreen
        case .approvals: approvalsScreen
        case .contacts: contactsScreen(opened: $contactOpen)
        case .work: workScreen
        case .unread: unreadScreen
        case .calendar: calendarScreen
        case .artifacts: artifactsScreen
        case .archive: archiveScreen(.pane)
        case .page(let pin): pinnedPage(pin)
        }
    }

    /// A pinned artifact or document where the chat shows (PinnedPage). A document's Reply quotes the passage in the
    /// instance's Main, which then shows.
    private func pinnedPage(_ pin: SidebarPin, open openPage: ((SidebarPin) -> Void)? = nil,
                            close: (() -> Void)? = nil) -> some View {
        PinnedPage(pin: pin, reply: { text, path in
            if let ref = store.addDocumentQuote(text, path: path, instance: pin.instance, visible: nil) {
                open(ChatSelection(pin.instance, ref))
            }
        }, open: openPage ?? { show(.page($0)) }, close: close ?? {
            // A delete that ends after another row was chosen leaves that one on screen.
            if place.shows(pin) { place = .chat }
        })
            .environment(store)
            .modifier(RecordingInset(recorder: recorder, place: $place))
    }

    private func meetingsScreen(_ layout: MeetingsLayout) -> some View {
        IOSMeetingsScreen(client: store.client, recorder: recorder, model: model, layout: layout)
            .id(ObjectIdentifier(store.client))
    }

    private var calendarScreen: some View {
        CalendarScreen(client: store.client, instance: selection?.instance, openThread: { open($0) },
                       openMeeting: { id in
                           model.openMeeting = id
                           show(.meetings)
                       }, joinAndRecord: { url in
                           guard !recorder.starting, recorder.started == nil else {
                               throw CalendarActionError.recording("A meeting recording is already in progress.")
                           }
                           // Start the microphone while SHAFT is still in the foreground.
                           await recorder.start()
                           guard recorder.started != nil else {
                               throw CalendarActionError.recording(recorder.problem ?? "Could not start recording.")
                           }
                           let opened = await withCheckedContinuation { continuation in
                               openURL(url) { continuation.resume(returning: $0) }
                           }
                           if !opened {
                               recorder.stop()
                               throw CalendarActionError.joinLink
                           }
                       }, recording: recorder.starting || recorder.started != nil)
            .environment(store)
            .modifier(RecordingInset(recorder: recorder, place: $place))
    }

    /// `opened` on the iPad, whose detail stack pushes the conversation; the phone's Contacts pushes its own.
    private func contactsScreen(opened: Binding<String?>? = nil) -> some View {
        ContactsScreen(instances: store, isDemo: session.isDemo, opened: opened)
            .environment(contactsStore)
            .id(contactsVisit)
            .modifier(RecordingInset(recorder: recorder, place: $place))
    }

    private var approvalsScreen: some View {
        ApprovalsScreen(client: store.client)
            .environment(store)
            .modifier(RecordingInset(recorder: recorder, place: $place))
    }

    private var workScreen: some View {
        WorkScreen(client: store.client, openPage: { show(.page($0)) }, openThread: { open($0) })
            .environment(\.workVisit, workVisit)
            .environment(store)
            .modifier(RecordingInset(recorder: recorder, place: $place))
    }

    private var unreadScreen: some View {
        UnreadScreen(client: store.client)
            .environment(store)
            .modifier(RecordingInset(recorder: recorder, place: $place))
    }

    private var artifactsScreen: some View {
        ArtifactsScreen(client: store.client, open: { show(.page($0)) }, archive: { show(.archive) })
            .environment(store)
            .modifier(RecordingInset(recorder: recorder, place: $place))
    }

    private func archiveScreen(_ layout: ArchiveLayout) -> some View {
        // On the phone an instance's document is pushed over the archive, so that Back returns there and not to the chat.
        DocumentArchiveScreen(client: store.client, layout: layout,
                              file: layout == .stack ? { pin, open, close in
                                  AnyView(pinnedPage(pin, open: open, close: close))
                              } : nil,
                              open: { show(.page($0)) })
            .id(ObjectIdentifier(store.client))
            .environment(store)
            .modifier(RecordingInset(recorder: recorder, place: $place))
    }

    private var remindersScreen: some View {
        @Bindable var model = model
        return RemindersScreen(client: store.client, focus: model.openReminder, snoozeFocus: $model.openReminderSnooze,
                               openThread: { open($0) })
            .environment(store)
            .modifier(RecordingInset(recorder: recorder, place: $place))
    }

    /// What is pushed over the phone's chat: a destination or an earlier chat, never both (`place` changes a moment before
    /// `path` is emptied). Back sets the chat again; a path that still names a destination since replaced changes nothing.
    private var phonePath: Binding<[PhoneRoute]> {
        Binding(get: {
            place == .chat ? path.map(PhoneRoute.archived) : [.place(place)]
        }, set: { routes in
            if place == .chat {
                if routes.isEmpty, !path.isEmpty { logPopToRoot() }
                path = routes.compactMap { if case .archived(let route) = $0 { route } else { nil } }
            } else if routes.isEmpty {
                logPopToRoot()
                place = .chat
            }
        })
    }

    @ViewBuilder
    private func phoneScreen(_ route: PhoneRoute) -> some View {
        switch route {
        case .archived(let route):
            ArchivedChatView(route: route, openThread: { ref in
                open(ChatSelection(route.instance, ref), clearing: true)
            }) { popToRoot() }
                .modifier(RecordingInset(recorder: recorder, place: $place))
        case .place(.chat): EmptyView()     // the stack's root, never pushed
        case .place(.meetings): meetingsScreen(.stack)
        case .place(.approvals): approvalsScreen
        case .place(.work): workScreen
        case .place(.unread): unreadScreen
        case .place(.contacts): contactsScreen()
        case .place(.calendar): calendarScreen
        case .place(.artifacts): artifactsScreen
        case .place(.archive): archiveScreen(.stack)
        case .place(.reminders): remindersScreen
        case .place(.page(let pin)): pinnedPage(pin)
        }
    }

    /// Meetings or Reminders in the iPad's detail pane, the sidebar's choice.
    private func show(_ shown: SidebarPlace) {
        logPlace(shown)
        if shown == .work { workVisit = WorkVisit(revision: workVisit.revision + 1) }
        inspectorRestore?.cancel()
        uncovering?.cancel()
        path.removeAll()
        contactOpen = shown.keeping(contact: contactOpen, chosen: true)
        place = shown
        compactColumn = .detail
    }

    private func logPlace(_ place: SidebarPlace) {
        let name: UXWord = switch place {
        case .chat: "chat"
        case .meetings: "meetings"
        case .reminders: "reminders"
        case .approvals: "approvals"
        case .contacts: "contacts"
        case .work: "work"
        case .unread: "unread"
        case .calendar: "calendar"
        case .artifacts: "artifacts"
        case .archive: "archive"
        case .page: "page"
        }
        UXLog.shared.record(.control, "place", ["kind": .word(name)])
    }

    private func popToRoot() {
        guard !path.isEmpty else { return }
        logPopToRoot()
        path.removeAll()
    }

    private func logPopToRoot() { UXLog.shared.record(.control, "pop_to_root") }

    private var chat: some View {
        chatContent.modifier(RecordingInset(recorder: recorder, place: $place))
    }

    @ViewBuilder
    private var chatContent: some View {
        if !store.loaded, let error = store.error {
            InstancesLoadFailure(error: error, settings: { settings = true })
        } else if let selection {
            let chat = store.chat(selection)
            ChatScreen(chat: chat, openArchived: { cid in
                path.append(ArchivedRoute(instance: selection.instance, cid: cid))
            }, openThread: { ref in open(ChatSelection(selection.instance, ref)) })
            .id(ChatSelection(selection.instance, chat.ref))
        } else if store.loaded {
            MarkMessage("No chat open", message: Text("Choose an instance to chat with."))
        } else {
            ProgressView()
        }
    }

    /// A start that names no instance is for the chat on screen, or at launch the one restored: named here at once, so
    /// another chat chosen while this one loads does not take it.
    private func aimStart() {
        guard let request = model.startChat, request.instance == nil, let selection else { return }
        model.startChat = request.aimed(at: selection.instance, store.resolve(selection))
    }

    private func openNotification(_ target: ChatTarget) {
        shell.screen?.dismissPresentations()
        switching = false
        settings = false
        open(ChatSelection(target.instance, target.ref), clearing: true)
    }

    /// Show `chosen`. `showing: false` only chooses it (the chat restored at launch), leaving Meetings or Reminders on
    /// screen when a notification opened one.
    /// `clearing`: whatever is pushed goes, an archived page over the very chat asked for too.
    private func open(_ chosen: ChatSelection, showing: Bool = true, clearing: Bool = false) {
        inspectorRestore?.cancel()
        uncovering?.cancel()
        let settled = ChatSelection.settled(chosen.instance, store.resolve(chosen))
        // A chat put in the place of another in the update that also closes the page over it is told it appeared, then
        // at once that it disappeared, and in the session that paired nothing more: it never loaded (2026-12-25). So it
        // changes while the page still covers it, and the page closes after.
        let clearing = clearing || selection != chosen || (showing && place != .chat)
        let covered = !path.isEmpty || (shell.sheetsDocuments && place != .chat)
        if covered && settled != selection {
            uncovering = Task {
                guard !Task.isCancelled else { return }
                uncover(chosen, clearing: clearing, showing: showing)
            }
        } else {
            uncover(chosen, clearing: clearing, showing: showing)
        }
        SidebarDisclosure.set(chosen.instance, expanded: true)
        selection = settled
        last = chosen.instance
        aimStart()
        compactColumn = .detail
        if documentsTakeSidebar { columns = .detailOnly }       // the sidebar laid over the chat goes with the choice
    }

    /// Close what is over the chat just opened, its own archived page too (reopened from the sidebar with it still up).
    private func uncover(_ chosen: ChatSelection, clearing: Bool, showing: Bool) {
        path.removeAll { clearing || $0.shows(chosen) }
        if showing { place = .chat }
    }

    /// A closed thread from the sidebar (its Archive, a search result), read-only over the chat on screen, whatever
    /// its instance (Back returns to it). Opening its instance first dropped the push: the instance's chat settles on
    /// its default thread a moment later and takes the stack with it (iPad, 2026-12-15).
    private func openArchived(_ route: ArchivedRoute) {
        uncovering?.cancel()
        if place != .chat { place = .chat }
        compactColumn = .detail
        path.append(route)
    }

    /// The chat open last time, else the first instance; a tap's chat wins.
    private func restore() {
        if let target = model.openChat {
            openNotification(target)
            model.openChat = nil
            return
        }
        let names = store.instances.map(\.name)
        // Chosen from the list kept on the phone, then gone from the server's: deleted meanwhile, or paused.
        if let chosen = selection, store.loaded, !names.contains(chosen.instance),
           !store.paused.contains(where: { $0.name == chosen.instance }) {
            selection = nil
        }
        guard selection == nil, !store.instances.isEmpty else { return }
        open(ChatSelection(names.contains(last) ? last : names[0]), showing: false)
    }
}

/// The sidebar beside the chat at every width that holds both. `.balanced` alone left it to the system at launch, which
/// by window shape often laid the sidebar over the chat, dimmed. With `overlays` (the documents have its room) it is laid
/// over the chat when asked for. Asked at each layout: earlier, the split view resets it.
private struct SidebarTiles: UIViewRepresentable {
    let overlays: Bool

    func makeUIView(context: Context) -> Finder { Finder() }

    func updateUIView(_ view: Finder, context: Context) {
        view.behavior = overlays ? .overlay : .tile
        view.apply()
    }

    final class Finder: UIView {
        var behavior = UISplitViewController.SplitBehavior.tile

        override func layoutSubviews() {
            super.layoutSubviews()
            apply()
        }

        func apply() {
            var next: UIResponder? = self
            while let responder = next {
                if let split = responder as? UISplitViewController {
                    if split.preferredSplitBehavior != behavior { split.preferredSplitBehavior = behavior }
                    return
                }
                next = responder.next
            }
        }
    }
}

/// The recording pill, or what stopped a recording early, over the chats, an earlier chat and Reminders: inside each
/// navigation stack, under its bar, where the chat's header stays in sight (applied over the whole layout it covered
/// the header's buttons). Meetings holds the same controls and shows neither.
private struct RecordingInset: ViewModifier {
    let recorder: IOSMeetingRecorder
    @Binding var place: SidebarPlace
    var active = true

    func body(content: Content) -> some View {
        content.safeAreaInset(edge: .top, spacing: 0) {
            if !active {
                EmptyView()
            } else if let started = recorder.started, place != .meetings {
                // Stop from wherever the app is (review 2026-11-27: Stop was only in the Meetings sidebar).
                VStack(spacing: Design.Space.s8) {
                    RecordingPill(title: recorder.interrupted ? "Recording paused" : "Recording meeting", since: started,
                                  paused: recorder.interrupted, open: { place = .meetings }, stop: { recorder.stop() })
                    if let question = recorder.question {
                        MeetingEndQuestionView(question: question, keep: { recorder.keepRecording() },
                                               stop: { recorder.stop() })
                            .padding(.horizontal, Design.Space.s12)
                            .padding(.bottom, Design.Space.s4)
                    }
                }
            } else if recorder.problemUnseen, let problem = recorder.problem, place != .meetings {
                // A recording that stopped early is said until Meetings is opened, not only inside it.
                Button { place = .meetings } label: {
                    Label(problem, systemImage: "exclamationmark.triangle.fill")
                        .font(.callout)
                        .lineLimit(2)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.vertical, Design.Space.s8)
                        .padding(.horizontal, Design.Space.s12)
                }
                .foregroundStyle(Color.warning)
                .background(.regularMaterial)
                .accessibilityHint("Opens Meetings")
            }
        }
    }
}
