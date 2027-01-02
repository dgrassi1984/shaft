import SHAFTKit
import SwiftUI
import UniformTypeIdentifiers
#if os(iOS)
import GameController
import UIKit
#elseif os(macOS)
import AppKit
#endif

/// One chat on screen: the header (name and thread, state, Talk, Documents, New thread or New chat, ⋯), the feed and
/// the composer, with the documents beside it or over it, and voice mode over it (iPhone, iPad) or in the composer's
/// place (Mac). It long-polls while it is visible, says `away` when it leaves, marks the chat seen when the end of the
/// newest item is on screen, announces a new reply, and takes files dropped on it. The chat is one conversation of the
/// instance (`chat.ref`): a thread, its From feed, its one chat on a server before threads, or an earlier chat.
struct ChatScreen: View {
    let chat: ChatStore
    /// Open an earlier chat (§5) by its id: from Archived threads, or a message's "re: «title»".
    var openArchived: (String) -> Void = { _ in }
    /// Back to the current chat from an earlier one.
    var backToCurrent: (() -> Void)?
    /// Show another conversation of the instance (a thread just started).
    var openThread: (ChatRef) -> Void = { _ in }
    @Environment(AppModel.self) private var model
    @Environment(InstancesStore.self) private var store
    @Environment(\.scenePhase) private var scenePhase
    @Environment(\.chatCovered) private var externallyCovered
    @Environment(\.chatFrontmost) private var frontmost
    @Environment(\.pageChrome) private var pageChrome
    @Environment(\.windowTitle) private var windowTitle
    @Environment(\.openApprovals) private var openApprovals
    @Environment(\.openReminders) private var openReminders
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency
    #if os(iOS)
    @Environment(\.horizontalSizeClass) private var sizeClass
    @State private var recordingBlocksTalk = false
    /// Talk asked for from a widget, for an instance without voice mode.
    @State private var talkIsOff = false
    #endif
    /// The shell that draws the documents beside the chat (an inspector outside its navigation stack). Without one,
    /// or on a phone, this screen presents them as a sheet.
    @Environment(ChatShell.self) private var shell: ChatShell?
    @State private var screen: ChatScreenModel
    private var preview: FilePreview { screen.preview }
    @State private var visible = false
    @State private var newestOnScreen = false
    @State private var seenVersion: String?
    @State private var seenTask: Task<Void, Never>?
    @State private var dropTargeted = false
    /// Rename… asks for the thread's new title.
    @State private var renaming = false
    @State private var groupActions = ThreadGroupActions()
    @State private var newTitle = ""
    @State private var columnWidth: CGFloat = 700

    init(chat: ChatStore, openArchived: @escaping (String) -> Void = { _ in }, backToCurrent: (() -> Void)? = nil,
         openThread: @escaping (ChatRef) -> Void = { _ in }) {
        self.chat = chat
        self.openArchived = openArchived
        self.backToCurrent = backToCurrent
        self.openThread = openThread
        _screen = State(initialValue: ChatScreenModel(chat: chat, openEarlier: chat.isEarlier ? nil : openArchived))
    }

    /// The composer takes the keyboard when a chat opens: always on the Mac; on an iPhone or iPad only with a hardware
    /// keyboard attached, since the on-screen one would cover the chat just opened.
    private var focusesComposerOnOpen: Bool {
        #if os(iOS)
        GCKeyboard.coalesced != nil
        #else
        true
        #endif
    }

    private var watched: Bool {
        visible && scenePhase == .active && !externallyCovered && !covered
    }
    private var covered: Bool {
        (screen.showDocuments && covers) || screen.selecting != nil || screen.rating != nil
            || screen.showEarlierChats || screen.showInstanceSettings || preview.showing || preview.error != nil
            || screen.confirmRetry != nil || screen.confirmingNewChat || screen.confirmingEnd || screen.confirmingClear
            || screen.composerCovered
            || renaming || screen.deciding != nil || groupActions.asking || (screen.showVoice && Self.voiceCovers)
    }
    /// Voice mode covers the chat on an iPhone or iPad (a full-screen cover); on the Mac it takes the composer's place
    /// and the feed stays in view.
    #if os(iOS)
    private static let voiceCovers = true
    #else
    private static let voiceCovers = false
    #endif
    /// Talk is available in an open conversation when voice mode is on for the instance.
    private var showsTalk: Bool { store.row(chat.instance)?.voiceMode == "on" }
    private var canTalk: Bool { !chat.isEarlier && !screen.archived && showsTalk }
    private var openMain: (() -> Void)? {
        guard case .thread = chat.ref, !screen.archived else { return nil }
        return { openThread(store.defaultRef(chat.instance)) }
    }
    /// The instance has threads (a server with them): New thread starts one beside the others, and ends nothing.
    private var hasThreads: Bool { store.threads(chat.instance) != nil }
    /// The artifact this thread is dedicated to, when the server names one on its thread row.
    private var threadArtifact: String? {
        guard case .thread(let id) = chat.ref,
              let slug = store.threads(chat.instance)?.threads.first(where: { $0.id == id })?.artifact,
              !slug.isEmpty else { return nil }
        return slug
    }
    /// Main uses the instance name; a thread uses its own title.
    private var threadTitle: String? {
        if chat.ref.isFrom { return nil }
        return chat.isEarlier ? nil : chat.title
    }
    /// On an iPhone's width, five header buttons left no room for the instance's name (M3, iPhone Simulator): with Talk
    /// shown, Cycles moves into ⋯.
    private var cyclesInMenu: Bool {
        #if os(iOS)
        sizeClass == .compact
        #else
        false
        #endif
    }
    private var covers: Bool { shell?.documentsCover ?? true }
    private var sheetsDocuments: Bool { shell?.sheetsDocuments ?? true }

    private var autoOpensPinnedCards: Bool {
        #if os(iOS)
        UIDevice.current.userInterfaceIdiom == .pad && sizeClass == .regular
        #else
        true
        #endif
    }

    private var uxName: UXWord {
        switch chat.ref {
        case .current, .from: "chat"
        case .thread: "thread"
        case .earlier: "archived.chat"
        }
    }

    var body: some View {
        @Bindable var screen = screen
        GeometryReader { geometry in
            VStack(spacing: 0) {
                if chat.isEarlier { archivedBanner }
                // The feed fades out before the header and the composer (its own `feedEdges`): nothing is legible
                // behind the glass.
                // One container whatever the feed's state: on the if/else itself, the switch from Loading to the feed
                // made the composer anew and dropped its keyboard.
                ZStack { content }
                    .scrollEdgeEffectHidden(true, for: .all)
                    // Above the fade, not under it: the feed's own inset sat beneath the header's fade, washed out.
                    .safeAreaInset(edge: .top, spacing: 0) {
                        VStack(spacing: 0) {
                            approvalsWaiting
                            remindersDue
                            questionsWaiting
                            #if os(iOS)
                            carHandoffStrip
                            #endif
                            if !screen.archived, !chat.isEarlier, let group = screen.contextGroup {
                                GroupContextLine(group: group) {
                                    groupActions.context = .init(instance: chat.instance, group: group.id)
                                }
                            }
                            if !chat.activeCards.isEmpty {
                                PinnedCardsBar(cards: chat.activeCards, shown: screen.cardsShown,
                                               bodyLimit: geometry.size.height * 0.4)
                            }
                        }
                    }
                    .safeAreaInset(edge: .bottom, spacing: 0) {
                        VStack(spacing: 0) {
                            connectionNotice
                            if let said = chat.actionError?.message ?? chat.said {
                                StatusLine(text: said, isError: chat.actionError != nil) { chat.dismissStatus() }
                                    .padding(.vertical, 2)
                                    .task(id: said) {
                                        guard chat.actionError == nil else { return }
                                        try? await Task.sleep(for: .seconds(5))
                                        if chat.said == said { chat.dismissStatus() }
                                    }
                            } else if let id = screen.justClosedCard, !screen.archived {
                                CardClosedStatus { Task { await screen.reopenPinnedCard(id) } }
                            }
                            if screen.showVoice && !Self.voiceCovers {
                                VoiceScreen(client: store.client, chat: chat,
                                            style: .panel) {
                                    screen.showVoice = false
                                }
                            } else if !screen.archived {
                                ComposerView(maxHeight: max(80, geometry.size.height / 3))
                            }
                        }
                        .feedFloor()
                    }
            }
        }
        .uxScreen(uxName, visible: !externallyCovered)
        .background(Color.canvas.ignoresSafeArea())
        .toolbar { if pageChrome == .window { header } }     // behind another tab the window's toolbar is that tab's
        #if os(macOS)
        .safeAreaInset(edge: .top, spacing: 0) {
            if pageChrome == .bar { PageBar(title: threadTitle ?? chat.instance) { headerButtons } }
        }
        #endif
        #if os(iOS)
        .navigationBarTitleDisplayMode(.inline)
        #else
        .toolbarBackgroundVisibility(.hidden, for: .windowToolbar)     // no lighter band and line at the fade's foot
        #endif
        .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { columnWidth = $0 }
        .navigationTitle(windowTitle ?? chat.instance)
        // Over the chat on a phone (a sheet); beside it where there is room, drawn by the shell (ChatShell): an
        // inspector inside the navigation stack took the chat's toolbar away.
        .sheet(isPresented: Binding(get: { screen.showDocuments && sheetsDocuments }, set: { screen.showDocuments = $0 })) {
            SidePanel(store: store, instance: chat.instance, cid: chat.ref.cid)
                .environment(screen)
                .environment(preview)
                .environment(store)
                .environment(model)
        }
        .sheet(isPresented: $screen.showInstanceSettings) {
            InstanceSettingsView(store: store.settings(chat.instance), services: store.services)
                .staysThroughQuit()
        }
        #if os(macOS) && DEBUG
        .onChange(of: screen.devContext) { _, target in groupActions.context = target }
        #endif
        .sheet(item: $screen.deciding) { deciding in
            DecisionSheet(title: deciding.kind == .question ? "Save as Open Question" : "Confirm a Decision",
                          instance: screen.instance, group: deciding.group.name,
                          text: deciding.text, kind: deciding.kind) { text, _ in
                let context = GroupContextStore(client: store.client, instance: chat.instance, group: deciding.group.id)
                let saved = if deciding.kind == .question { await context.addQuestion(text, cid: deciding.cid) }
                            else { await context.addDecision(text, cid: deciding.cid) }
                await store.refreshThreads(chat.instance)
                return saved ? nil : context.error
            }
        }
        .sheet(item: $screen.selecting) { selecting in SelectTextSheet(selecting: selecting) }
        .sheet(item: $screen.rating) { target in RatingSheet(target: target, instance: screen.instance) }
        .sheet(isPresented: $screen.showEarlierChats) {
            EarlierChatsSheet(instance: chat.instance, open: openArchived, reopen: openThread)
        }
        #if os(iOS)
        .alert(IOSAudioUse.meetingInProgress, isPresented: $recordingBlocksTalk) {
            Button("OK", role: .cancel) {}
        }
        .fullScreenCover(isPresented: $screen.showVoice) {
            VoiceScreen(client: store.client, chat: chat, style: .fullScreen) {
                screen.showVoice = false
                follow()        // this screen may be gone already: its onChange would not run, and the feed would go on
            }
        }
        #endif
        .filePreview(preview, wordClient: store.client)
        #if os(iOS)
        .fullScreenCover(item: Binding(get: { preview.pdf }, set: { preview.pdf = $0 })) { pdf in
            PDFMarkScreen(pdf: pdf, client: store.client, instance: chat.instance, cid: chat.ref.draftKey,
                          request: pdf.request) { file, mid, response in
                chat.recordMarkedAnswer(file: file, mid: mid, response: response)
            }
            .uxScreen("file.pdf")
        }
        #endif
        .attachmentZips(preview.zipper)
        .alert(screen.confirmRetry?.confirm ?? "", isPresented: Binding(
            get: { screen.confirmRetry != nil }, set: { if !$0 { screen.confirmRetry = nil } })) {
            Button("Send it again") {
                if let retry = screen.confirmRetry { Task { await chat.retryReply(retry) } }
                screen.confirmRetry = nil
            }
            Button("Cancel", role: .cancel) { screen.confirmRetry = nil }
        }
        .threadGroupPrompts(groupActions)
        .alert("Rename the thread", isPresented: $renaming) {
            TextField("Title", text: $newTitle)
            Button("Rename") {
                let title = newTitle
                Task { await chat.rename(title) }
            }
            .disabled(newTitle.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            Button("Cancel", role: .cancel) {}
        }
        // Behind another tab it takes nothing: a file dropped on that tab's page is not for this chat.
        .onDrop(of: pageChrome == .hidden ? [] : [.item], isTargeted: $dropTargeted) { providers in
            guard !screen.archived else { return false }
            UXLog.shared.record(.control, "drop", at: UXPlace(file: #fileID, line: #line, function: #function),
                                ["kind": .word("attachment")])
            #if os(macOS)
            let files = ComposerNSTextView.dropAttachments(on: NSPasteboard(name: .drag), offered: providers)
            #else
            let files = providers
            #endif
            Task { _ = await ItemImport.attach(files, to: chat) }
            return true
        }
        .overlay {
            if dropTargeted {
                RoundedRectangle(cornerRadius: Design.Radius.chip, style: .continuous)
                    .strokeBorder(Color.brand, lineWidth: 3)
                    .padding(4)
                    .allowsHitTesting(false)
                    .accessibilityHidden(true)
            }
        }
        .environment(screen)
        .environment(preview)
        .onChange(of: chat.activeCards, initial: true) {
            screen.updatePinnedCards(autoOpen: autoOpensPinnedCards)
        }
        .onChange(of: screen.cardChat) {
            screen.justClosedCard = nil
            screen.updatePinnedCards(autoOpen: autoOpensPinnedCards)
        }
        // A question opened from Waiting for you: once this chat's feed has loaded, it scrolls to it.
        .task(id: model.openQuestion) {
            guard let focus = model.openQuestion, focus.chat.instance == chat.instance,
                  (focus.chat.ref ?? .from).isSameConversation(as: chat.ref) else { return }
            for _ in 0..<50 where chat.feed == nil {
                do { try await Task.sleep(for: .milliseconds(200)) } catch { return }
            }
            guard model.openQuestion == focus else { return }
            model.openQuestion = nil
            screen.jumpToQuestion = focus.key
        }
        #if os(iOS)
        // Write, Dictate or Talk from a widget or Control Center.
        .task(id: startable) { await startFromWidget() }
        .alert("Voice mode is off for \(chat.instance)", isPresented: $talkIsOff) {
            Button("OK") {}
        } message: {
            Text("Turn it on in the instance's settings to talk with it.")
        }
        #endif
        // A document linked in an Unread reply: once this chat is on screen, it opens in the side panel. Not before
        // onAppear has run: it carries the side panel over from the chat shown before, which would undo the opening.
        .task(id: model.openDocument) {
            guard let focus = model.openDocument, focus.chat.instance == chat.instance,
                  (focus.chat.ref ?? .from).isSameConversation(as: chat.ref) else { return }
            await Task.yield()
            for _ in 0..<40 where !visible {
                do { try await Task.sleep(for: .milliseconds(50)) } catch { return }
            }
            guard visible, model.openDocument == focus else { return }
            model.openDocument = nil
            screen.openLinked(focus.path)
        }
        .task(id: screen.justClosedCard) {
            guard let id = screen.justClosedCard else { return }
            do { try await Task.sleep(for: .seconds(6)) } catch { return }
            if screen.justClosedCard == id { screen.justClosedCard = nil }
        }
        .onAppear {
            TransitionClock.mark("shown")
            visible = true
            if focusesComposerOnOpen && !chat.isEarlier && !screen.archived {
                screen.focusComposerOnOpen = true
            }
            screen.documentsCover = covers
            screen.leaveEnded = openMain
            screen.openConversation = chat.isEarlier ? nil : openThread
            screen.openReopened = openThread
            screen.threadStore = store
            // Documents and Cycles stay open across chats. Artifacts reopen from this chat's saved selection.
            if let shell, shell.screen !== screen {
                let open = shell.screen?.showDocuments ?? false
                let panel = shell.screen?.sidePanel ?? .documents
                shell.screen = screen
                screen.sidePanel = panel
                if open { screen.showDocuments = panel != .artifacts }
            }
            if !screen.archived,
               let slug = ThreadArtifacts.shared.slug(chat.instance, chat.ref) ?? threadArtifact {
                // Beside another page there is no room for the panel: opening it would end the split view.
                if covers || shell?.sharesWindow == true || pageChrome == .bar {
                    screen.shownArtifact = slug
                } else {
                    screen.openArtifact(slug)
                }
            }
            follow()
        }
        .onChange(of: screen.shownArtifact) { _, slug in
            guard visible, !screen.archived else { return }
            ThreadArtifacts.shared.remember(chat.instance, chat.ref, slug: slug)
        }
        .onDisappear {
            screen.leaveEnded = nil
            screen.openConversation = nil
            screen.openReopened = nil
            screen.threadStore = nil
            screen.stopReadAloud()
            visible = false
            follow()
        }
        #if os(macOS)
        // Talking goes on only with the chat in sight: behind another tab, what is said would go to a chat nobody sees.
        .onChange(of: pageChrome) { _, chrome in if chrome == .hidden { screen.showVoice = false } }
        #endif
        .onChange(of: screen.showVoice) { _, shown in
            if shown { screen.stopReadAloudForVoice() }
            follow()
        }
        .onChange(of: scenePhase) { follow() }
        .onChange(of: watched) { follow() }
        .onChange(of: covers) { _, covers in
            screen.documentsCover = covers
            follow()
        }
        .onChange(of: chat.confirmed) { _, confirmed in
            if confirmed { markSeen() }
        }
        .onChange(of: chat.feed) { old, new in
            guard let new else { return }
            if chat.confirmed, visible, !FeedRows.arrivals(from: old, to: new).isEmpty {
                Announce.say(String(localized: "\(chat.instance) replied"))
            }
            markSeen()
        }
    }

    #if os(iOS)
    /// What a widget's or a control's button asked for, once this chat is in sight: at a cold start that takes the
    /// list, the chat and its composer. A value of the body, which is made again as each arrives: a loop waiting for
    /// them read the scene phase it had started with and never saw the app come to the front (2026-12-19).
    private var startable: ChatStartRequest? {
        guard let request = model.startChat, !chat.isEarlier,
              request.instance == chat.instance, chat.ref == request.chat ?? store.defaultRef(chat.instance),
              screen.showVoice || (watched && chat.feed != nil),
              request.start != .talk || store.row(chat.instance) != nil else { return nil }
        return request
    }

    private func startFromWidget() async {
        guard let request = startable else { return }
        // A sheet or an alert that closes for this is off the screen only after its animation; a cover asked for
        // during it is dropped.
        do { try await Task.sleep(for: .milliseconds(400)) } catch { return }
        guard model.startChat == request else { return }
        model.startChat = nil
        // Voice mode already open keeps the microphone and the screen.
        guard !screen.showVoice, request.stands() else { return }
        switch request.start {
        case .write: screen.focusComposerOnOpen = true
        case .dictate:
            // The request toggles: a dictation under way stays on.
            if FieldDictation.of(chat).phase == .idle { screen.dictateRequest += 1 }
        case .talk: talk()
        }
    }

    private func talk() {
        guard showsTalk else {
            talkIsOff = true
            return
        }
        guard canTalk else { return }
        if IOSAudioUse.shared.owner == .meeting {
            recordingBlocksTalk = true
        } else {
            screen.showVoice = true
        }
    }
    #endif

    // MARK: Parts

    @ViewBuilder
    private var content: some View {
        if let feed = chat.feed {
            FeedView(feed: feed, rows: FeedRows.rows(feed, unsent: chat.unsent), openThread: openThread,
                     receiptWatching: watched && frontmost) { visible in
                newestOnScreen = visible
                if !visible { stopMarkingSeen() }
                markSeen()
            }
            .onAppear { TransitionClock.mark("loaded") }
        } else if case .stopped(let error) = chat.connection {
            MarkMessage("Could not open the chat", message: Text(error.message)) {
                Button("Try again") { chat.start() }.buttonStyle(ProminentAction())
            }
            .frame(maxHeight: .infinity)
        } else {
            ProgressView("Loading the chat…").frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }

    @ViewBuilder
    private var approvalsWaiting: some View {
        if let openApprovals, let pending = store.approvals?.byInstance[chat.instance], pending > 0 {
            Button(action: openApprovals) {
                HStack {
                    Label(pending == 1 ? "1 action is waiting for your approval"
                                       : "\(pending) actions are waiting for your approval", systemImage: "checkmark.seal")
                        .foregroundStyle(Color.danger)
                    Spacer()
                    Text("Review").foregroundStyle(Color.brand)
                }
                .font(Design.Text.pill)
                .padding(.vertical, Design.Space.s8)
                .quietHitArea()
            }
            .buttonStyle(.plain)
            .stripColumn()
            .background(Color.canvas)
            .accessibilityHint("Opens Approvals")
        }
    }

    /// "A reminder is due": where no sidebar shows Reminders (the phone), until the due ones are dealt with.
    @ViewBuilder
    private var remindersDue: some View {
        if let openReminders, let due = store.reminders?.due, due > 0 {
            Button(action: openReminders) {
                Label(due == 1 ? "A reminder is due" : "\(due) reminders are due", systemImage: "bell.badge.fill")
                    .font(Design.Text.pill)
                    .foregroundStyle(Color.danger)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.vertical, Design.Space.s8)
                    .quietHitArea()
            }
            .buttonStyle(.plain)
            .stripColumn()
            .background(Color.canvas)
            .accessibilityHint("Opens Reminders")
        }
    }

    /// "N questions waiting": the open questions of this feed; a tap goes to the oldest.
    @ViewBuilder
    private var questionsWaiting: some View {
        let questions = chat.feed.map(FeedRows.waitingQuestions) ?? []
        if let oldest = questions.first {
            Button {
                screen.jumpToQuestion = oldest.key
            } label: {
                Text("\(questions.count) \(questions.count == 1 ? "question" : "questions") waiting")
                    .font(Design.Text.pill)
                    .foregroundStyle(Color.brand)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.vertical, Design.Space.s8)
                    .quietHitArea()
            }
            .buttonStyle(.plain)
            .stripColumn()
            .background(Color.canvas)
            .accessibilityHint("Scrolls to the oldest unanswered question")
        }
    }

    #if os(iOS)
    @ViewBuilder
    private var carHandoffStrip: some View {
        let requests = ReadAloudRequests.shared
        if UIDevice.current.userInterfaceIdiom == .phone, let handoff = requests.carHandoff {
            TimelineView(.explicit([handoff.time, handoff.settledAt, handoff.expiresAt])) { _ in
                if let offer = requests.carHandoffOffer(for: screen, now: .now) {
                    let id = screen.readAloudID(offer.key)
                    let playing = requests.isActive(id)
                    let label: LocalizedStringKey = playing ? "Stop" :
                        (offer.isRest ? "Read the rest aloud" : "Read the answer aloud")
                    HStack(spacing: Design.Space.s8) {
                        Button {
                            requests.toggle(id: id, source: offer.source, screen: screen, client: store.client)
                        } label: {
                            Label(label, systemImage: playing ? "stop.fill" : "play")
                                .font(Design.Text.pill)
                                .foregroundStyle(Color.brand)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .padding(.vertical, Design.Space.s8)
                                .quietHitArea()
                        }
                        Button {
                            requests.carHandoff?.dismiss()
                        } label: {
                            QuietIcon(symbol: "xmark")
                        }
                        .accessibilityLabel("Dismiss read-aloud offer")
                    }
                    .buttonStyle(.plain)
                    .stripColumn()
                    .background(Color.canvas)
                }
            }
        }
    }
    #endif

    @ViewBuilder
    private var connectionNotice: some View {
        switch chat.connection {
        case .retrying(let error, let retryAt):
            TimelineView(.periodic(from: .now, by: 1)) { context in
                let seconds = max(0, Int(retryAt.timeIntervalSince(context.date)))
                Label(offlineNote(seconds: seconds, error: error), systemImage: "wifi.exclamationmark")
                    .font(.footnote)
                    .foregroundStyle(Color.warning)
                    .lineLimit(2)
                    .padding(.horizontal, Design.Space.gutter)
                    .padding(.vertical, Design.Space.s4)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            .accessibilityAddTraits(.updatesFrequently)
        case .stopped(let error) where chat.feed != nil:
            HStack {
                Label(error.message, systemImage: "exclamationmark.triangle")
                    .font(.footnote)
                    .foregroundStyle(Color.danger)
                Spacer()
                Button("Try again") { chat.start() }.font(.footnote).frame(minHeight: 44)
            }
            .padding(.horizontal, Design.Space.gutter)
        default:
            EmptyView()
        }
    }

    /// "Offline" is what a network failure's message would say again; anything else keeps its reason.
    private func offlineNote(seconds: Int, error: APIError) -> String {
        guard seconds > 0 else { return String(localized: "Offline — retrying…") }
        if case .transport = error { return String(localized: "Offline — retrying in \(seconds) s") }
        return String(localized: "Offline — retrying in \(seconds) s (\(error.message))")
    }

    private var archivedBanner: some View {
        HStack {
            VStack(alignment: .leading, spacing: 2) {
                if let ended = chat.content?.chat?.ended {
                    Text("Archived \(Stamp.full(ended))").font(.footnote.weight(.semibold)).foregroundStyle(Color.textPrimary)
                } else {
                    Text("Archived").font(.footnote.weight(.semibold)).foregroundStyle(Color.textPrimary)
                }
                if let item = chat.content?.items.compactMap({ item -> EndedItem? in
                    if case .ended(let ended) = item { return ended }
                    return nil
                }).last {
                    if item.why == "meeting" { Text("on its own, after its meeting").font(Design.Text.metadata) }
                    if item.why == "reminder" { Text("on its own, after its reminder").font(Design.Text.metadata) }
                }
                if chat.content?.canReopen == true {
                    Text("You can read it here. Reopen it to go on writing.")
                        .font(Design.Text.metadata).foregroundStyle(Color.textSecondary)
                }
            }
            Spacer()
            if chat.content?.canReopen == true {
                Button("Reopen") {
                    Task { await screen.reopenConfirmed() }
                }
                .buttonStyle(.borderedProminent).controlSize(.small)
            }
            if let backToCurrent {
                Button("Back to the current chat", action: backToCurrent).font(.footnote).controlSize(.small).frame(minHeight: 44)
            }
        }
        .padding(.horizontal, Design.Space.gutter)
        .padding(.vertical, Design.Space.s4)
        .background(Color.elevated)
    }

    #if os(iOS)
    /// Reserve the controls' full width before proposing space to the two title lines.
    private var compactTitleLimit: CGFloat? {
        guard sizeClass == .compact else { return nil }
        let controls: CGFloat = showsTalk ? 4 : 3
        let leading: CGFloat = chat.isEarlier || shell?.sheetsDocuments == false ? 44 : 0
        return max(0, columnWidth - controls * 44 - 64 - leading)
    }
    #endif

    @ToolbarContentBuilder
    private var header: some ToolbarContent {
        ToolbarItem(placement: .principal) {
            ChatTitle(instance: chat.instance, thread: threadTitle, archived: screen.archived, openMain: openMain)
                .environment(screen)
                #if os(iOS)
                .frame(maxWidth: compactTitleLimit)
                #else
                // Talk, when shown, is a button more at the right (Meetings is the sidebar's row, not the header's).
                .titleWidth(limit: MacChrome.titleLimit(column: columnWidth, sidebar: shell?.sidebarWidth ?? 0,
                                                        earlier: chat.isEarlier, extraButtons: showsTalk ? 1 : 0))
                #endif
        }
        .sharedBackgroundVisibility(.hidden)     // its own capsule: the toolbar's drew a short name as a circle
        if reduceTransparency {
            // The system's fallback for its glass is pure white or black: the group draws its own solid `elevated`.
            ToolbarItem(placement: .primaryAction) {
                HStack(spacing: 0) { headerButtons }
                    .frame(height: Design.Header.height)
                    .glassSurface(in: Capsule())
            }
            .sharedBackgroundVisibility(.hidden)
        } else {
            ToolbarItemGroup(placement: .primaryAction) { headerButtons }
        }
    }

    @ViewBuilder
    private var headerButtons: some View {
        if showsTalk {
            Button {
                #if os(iOS)
                talk()
                #else
                screen.showVoice = true
                #endif
            } label: { Image(systemName: "waveform") }
                .disabled(!canTalk)
                .accessibilityLabel("Talk")
                .accessibilityHint("Talk with \(chat.instance) by voice")
                .help("Talk with \(chat.instance) by voice")
        }
        Button { screen.togglePanel(.documents) } label: { Image(systemName: "doc.text") }
            .accessibilityLabel("Documents")
            .help("Documents")
        if !cyclesInMenu {
            Button { screen.togglePanel(.cycles) } label: { Image(systemName: "clock.arrow.circlepath") }
                .accessibilityLabel("Cycles")
                .help("Cycles")
        }
        if hasThreads {
            // A thread more, beside this one: it ends nothing, so nothing to confirm.
            Button { newThread() } label: { NewThreadIcon(starting: store.creatingThread.contains(chat.instance)) }
                .disabled(screen.archived || chat.isEarlier || store.creatingThread.contains(chat.instance))
                .accessibilityLabel("New thread with \(chat.instance)")
                .accessibilityHint("Starts another conversation with \(chat.instance); this one stays open")
                .help("New thread with \(chat.instance)")
        } else {
            let newChatLabel = store.threadsState(chat.instance) == .unsupported ? "New chat" : "New thread with \(chat.instance)"
            Button { screen.confirmingNewChat = true } label: { Image(systemName: "square.and.pencil") }
                .disabled(!chat.confirmed || chat.isEarlier || store.threadsState(chat.instance) == .unknown || chat.content?.canClear != true)
                .accessibilityLabel(newChatLabel)
                .help(newChatLabel)
                .confirmationDialog("Start a new chat with \(chat.instance)?",
                                    isPresented: Bindable(screen).confirmingNewChat, titleVisibility: .visible) {
                    Button("New chat") { Task { await chat.clear() } }
                } message: {
                    Text("An open conversation is archived first. This one stays in Archived threads.")
                }
        }
        Menu {
            if !screen.archived {
                Button { screen.showInstanceSettings = true } label: {
                    Label("Settings for \(chat.instance)", systemImage: "gearshape")
                }
            }
            if cyclesInMenu {
                Button { screen.togglePanel(.cycles) } label: { Label("Cycles", systemImage: "clock.arrow.circlepath") }
            }
            if case .thread = chat.ref, !screen.archived {
                Button {
                    newTitle = chat.title ?? ""
                    renaming = true
                } label: {
                    Label("Rename thread…", systemImage: "pencil")
                }
            }
            if case .thread(let id) = chat.ref, !screen.archived {
                MoveToGroupMenu(instance: chat.instance, thread: id, actions: groupActions)
            }
            Button { screen.showEarlierChats = true } label: { Label("Archived threads…", systemImage: "tray.full") }
            if !screen.archived && !chat.closedCards.isEmpty {
                Menu("Closed cards") {
                    ForEach(chat.closedCards) { card in
                        Button(card.title) { Task { await screen.reopenPinnedCard(card.id) } }
                    }
                }
            }
            if chat.confirmed, chat.content?.canStop == true {
                Button(role: .destructive) { Task { await chat.stopReply() } } label: {
                    Label("Stop the reply", systemImage: "stop")
                }
            }
            if chat.confirmed, hasThreads, chat.content?.canClear == true, !screen.archived, !chat.isEarlier {
                Button { screen.confirmingClear = true } label: {
                    Label("Clear conversation…", systemImage: "eraser")
                }
            }
            if chat.confirmed, chat.content?.canEnd == true {
                Button { screen.askToEnd() } label: {
                    Label("Archive thread", systemImage: "archivebox")
                }
            }
        } label: {
            Image(systemName: "ellipsis")
        }
        .accessibilityLabel("More")
        .help("More")
        .confirmationDialog("Archive this thread?",
                            isPresented: Bindable(screen).confirmingEnd, titleVisibility: .visible) {
            Button("Archive") { Task { await screen.endConfirmed() } }
        } message: {
            hasThreads ? Text("It leaves the sidebar and stays in Archived threads, where you can read it or reopen it. Nothing is deleted. \(chat.instance) writes up what matters in its journal.")
                       : Text("It writes up its journal. Your next message starts a new conversation.")
        }
        .confirmationDialog("Clear the conversation with \(chat.instance)?",
                            isPresented: Bindable(screen).confirmingClear, titleVisibility: .visible) {
            Button("Clear", role: .destructive) { Task { await chat.clear() } }
        } message: {
            Text("\(chat.instance) starts fresh: it no longer reads what was said so far, and writes up its journal. Nothing is deleted: earlier messages stay under Show earlier messages.")
        }
    }

    /// New thread: shown as soon as the server made it (the thread list is read again behind it).
    private func newThread() {
        Task {
            await store.newThread(chat.instance) { openThread($0) }
        }
    }

    /// What `AppModel.visibleChat` says while this chat is on screen: its instance and thread.
    private var target: ChatTarget { ChatTarget(instance: chat.instance, cid: chat.ref.seenID) }

    // MARK: Lifecycle

    /// The long-poll runs while the chat is visible (§4); leaving says `away` (§7.6).

    private func follow() {
        chat.setWatching(watched)
        if !chat.isEarlier {
            if watched { model.chatShown(target) } else { model.chatHidden(target) }
        }
        if (visible || screen.showVoice) && scenePhase == .active {
            chat.start()
            if watched { markSeen() } else { stopMarkingSeen() }
        } else {
            stopMarkingSeen()
            let wasPolling = chat.isPolling
            chat.stop()
            if !chat.isEarlier {
                model.chatHidden(target)
                if wasPolling { Task { await chat.away() } }
            }
        }
    }

    /// Cancelled, this version is free to be sent again at once: the task itself only notices later, and the end of the
    /// newest item may be back on screen before it does.
    private func stopMarkingSeen() {
        seenTask?.cancel()
        seenTask = nil
        seenVersion = nil
    }

    /// The newest item's end is on screen and the chat watched (its window shows it, on the Mac even beside another app's
    /// window in front): mark the version shown seen (§7.5).
    /// Retry failures with the current feed version until seen succeeds or the task is cancelled.
    private func markSeen() {
        guard chat.confirmed, !chat.isEarlier, watched, newestOnScreen, let version = chat.feed?.version,
              version != seenVersion else { return }
        seenVersion = version
        seenTask?.cancel()
        seenTask = Task {
            guard watched, newestOnScreen else {
                if seenVersion == version { seenVersion = nil }
                return
            }
            if !(await chat.markSeenUntilDone()) && seenVersion == version { seenVersion = nil }
        }
    }
}

/// Two header lines in one capsule. On a phone both open the switcher, and what waits on the operator is a button of
/// its own at the capsule's end: as the second line, 22 pt under the title, it took most taps meant for the title
/// (16 of 20 came straight back, 2026-12-30). Elsewhere the second line opens Work, or a thread's Main.
struct ChatTitle: View {
    let instance: String
    /// The thread title; nil for Main or a server before threads.
    var thread: String? = nil
    let archived: Bool
    var openMain: (() -> Void)? = nil
    @Environment(InstancesStore.self) private var store
    @Environment(ChatScreenModel.self) private var screen
    @State private var showNote = false
    @State private var showPendingNotes = false
    @Environment(\.openConversationSwitcher) private var switchConversations
    @Environment(\.openWork) private var openWork

    var body: some View {
        let row = store.row(instance)
        Group {
            if let switchConversations {
                phoneTitle(row, open: switchConversations)
            } else {
                VStack(spacing: 0) {
                    Button { if row != nil { showNote = true } } label: {
                        name.frame(maxWidth: .infinity).contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityHint("Shows instance details")
                    if let row, !archived { status(row) }
                }
                .padding(.horizontal, Design.Header.titleInset)
            }
        }
        .dynamicTypeSize(...DynamicTypeSize.xLarge)
        .frame(minHeight: Design.Header.height)
        .glassSurface(in: Capsule())
        .popover(isPresented: $showNote) {
            if let row {
                ChatTitleDetails(instance: instance, row: row, archived: screen.archived) {
                    showNote = false
                    screen.showInstanceSettings = true
                }
                .uxScreen("chat.title.details")
                .presentationCompactAdaptation(.popover)
            }
        }
    }

    private var name: some View {
        Text(thread ?? instance)
            .foregroundStyle(Color.textPrimary)
            .font(.headline)
            .lineLimit(1)
            .truncationMode(.tail)
    }

    /// One target the capsule's full height for the switcher, and beside it one for each thing that leads elsewhere.
    /// The notes for the next cycle are the instance's: their button is in Main, whose title is short. In a thread it
    /// left room for eleven letters of the title.
    private func phoneTitle(_ row: InstanceRow?, open: @escaping () -> Void) -> some View {
        let waiting = archived || openWork == nil ? 0 : store.waiting?.byInstance[instance] ?? 0
        let notes = row == nil || archived || openMain != nil ? 0 : store.pendingNotes[instance]?.count ?? 0
        return HStack(spacing: 0) {
            Button(action: open) {
                VStack(spacing: 0) {
                    name.minimumScaleFactor(0.85)
                    if let row, !archived {
                        Text(ConversationLabels.header(instance: instance, state: row.state, replying: row.replying,
                                                       inThread: openMain != nil, working: row.brief?.now))
                            .font(Design.Text.metadata)
                            .foregroundStyle(Color.textSecondary)
                            .lineLimit(1)
                            .truncationMode(row.brief?.now == nil ? .middle : .tail)
                    }
                }
                .padding(.leading, Design.Header.titleInset)
                .padding(.trailing, waiting + notes > 0 ? Design.Space.s4 : Design.Header.titleInset)
                .frame(maxWidth: .infinity, minHeight: Design.Header.height)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityHint("Choose a conversation")
            if notes > 0 {
                pendingNotesButton
                    .font(Design.Text.metadata)
                    .foregroundStyle(Color.textSecondary)
                    .padding(.trailing, waiting > 0 ? 0 : Design.Header.titleInset)
            }
            if waiting > 0, let openWork {
                Button { openWork(instance) } label: {
                    Text(waiting > 99 ? "99+" : "\(waiting)")
                        .font(Design.Text.metadata.weight(.semibold))
                        .monospacedDigit()
                        .foregroundStyle(Color.brand)
                        .padding(.horizontal, Design.Space.s4)
                        .frame(minWidth: 24, minHeight: 24)
                        .background(Color.brand.opacity(0.14), in: Capsule())
                        .padding(.trailing, Design.Space.s8)
                        .frame(minWidth: 40, minHeight: Design.Header.height, alignment: .trailing)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .fixedSize()
                .accessibilityLabel("\(ConversationLabels.waiting(waiting)). Open Work")
            }
        }
    }

    @ViewBuilder
    private func status(_ row: InstanceRow) -> some View {
        let label = ConversationLabels.header(instance: instance, state: row.state, replying: row.replying,
                                              inThread: openMain != nil, working: row.brief?.now)
        let waiting = store.waiting?.byInstance[instance] ?? 0
        HStack(spacing: Design.Space.s4) {
            if waiting > 0, let openWork {
                // It waits on the operator for something: the state leads to Work.
                let text = "\(label) · \(ConversationLabels.waiting(waiting))"
                Button { openWork(instance) } label: {
                    Text(text).lineLimit(1).truncationMode(.middle)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("\(text). Open Work")
                .help("Show what \(instance) is waiting on you for")
            } else if let openMain {
                Button(action: openMain) {
                    // A goal is cut at its end; without one the state stays in view.
                    Text(label).lineLimit(1).truncationMode(row.brief?.now == nil ? .middle : .tail)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("\(label). Open Main")
                .help("Open Main with \(instance)")
            } else {
                Text(label).lineLimit(1)
            }
            if (store.pendingNotes[instance]?.count ?? 0) > 0 {
                pendingNotesButton
            }
        }
        .font(Design.Text.metadata)
        .foregroundStyle(Color.textSecondary)
    }

    private var pendingNotesButton: some View {
        let count = store.pendingNotes[instance]?.count ?? 0
        return Button { showPendingNotes = true } label: {
            Label("\(count)", systemImage: "moon").labelStyle(.titleAndIcon).lineLimit(1)
        }
        .buttonStyle(.plain)
        .fixedSize()
        .accessibilityLabel("\(count) notes for next cycle")
        .popover(isPresented: $showPendingNotes) {
            PendingNotesView(instance: instance)
                .uxScreen("chat.pending.notes")
                .padding(Design.Space.s16)
                .frame(idealWidth: 320)
                .presentationCompactAdaptation(.popover)
        }
    }
}

/// The state's icon: working, asleep, paused by you, in conversation, replying.
enum StateIcon {
    static func symbol(_ state: String, replying: Bool) -> String {
        if replying { return "ellipsis.bubble" }
        if state.hasPrefix("in a cycle") || state.contains("running") { return "gearshape.2" }
        if state.hasPrefix("sleeping") { return "moon.zzz" }
        if state.contains("paused") { return "pause.circle" }
        if state.hasPrefix("in conversation") || state.hasPrefix("in a conversation") { return "bubble.left.and.bubble.right" }
        return "circle"
    }
}

/// What the title's popover says, top to bottom: what the instance is doing and what a message does now; what it works
/// on, or its last cycle and next step, a sentence each; its model
/// and today's cloud spend; the notes waiting for its next cycle, only when there are some; its settings.
struct ChatTitleDetails: View {
    let instance: String
    let row: InstanceRow
    let archived: Bool
    let openSettings: () -> Void
    @Environment(InstancesStore.self) private var store

    var body: some View {
        let notes = store.pendingNotes[instance] ?? []
        VStack(alignment: .leading, spacing: Design.Space.s12) {
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                Label(row.replying ? "\(instance) is replying" : "\(instance) is \(row.state)",
                      systemImage: StateIcon.symbol(row.state, replying: row.replying))
                    .font(.headline)
                    .foregroundStyle(Color.textPrimary)
                if let lines = row.brief?.lines, !lines.isEmpty {
                    VStack(alignment: .leading, spacing: Design.Space.s8) {
                        ForEach(lines, id: \.label) { line in
                            VStack(alignment: .leading, spacing: 2) {
                                Text(line.label).font(.caption).foregroundStyle(Color.textSecondary)
                                Text(line.text)
                                    .font(.subheadline)
                                    .foregroundStyle(Color.textPrimary)
                                    .lineLimit(4)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                        }
                    }
                    .padding(.top, Design.Space.s4)
                }
                if let note = row.busyNote, !row.replying {
                    Text(note)
                        .font(.footnote)
                        .foregroundStyle(Color.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)   // a popover would cut it to one line
                }
            }
            if hasFacts {
                Divider()
                Grid(alignment: .leading, horizontalSpacing: Design.Space.s12, verticalSpacing: Design.Space.s4) {
                    if !row.model.isEmpty {
                        GridRow {
                            Text("Model").foregroundStyle(Color.textSecondary)
                            Text(row.model).foregroundStyle(Color.textPrimary).textSelection(.enabled)
                        }
                    }
                    if row.usdToday > 0 {
                        GridRow {
                            Text("Spent today").foregroundStyle(Color.textSecondary)
                            Text(verbatim: String(format: "$%.2f", row.usdToday))   // $0.42 as the web writes it, in any locale
                                .foregroundStyle(Color.textPrimary).monospacedDigit()
                        }
                    }
                }
                .font(.subheadline)
            }
            if !notes.isEmpty || store.notesRead[instance]?.failure != nil || store.noteActionError[instance] != nil {
                Divider()
                PendingNotesView(instance: instance)
            }
            if !archived {
                Divider()
                Button(action: openSettings) {
                    Label("Settings for \(instance)", systemImage: "gearshape")
                }
                .foregroundStyle(Color.brand)
            }
        }
        .padding(Design.Space.s16)
        .frame(width: 300, alignment: .leading)
        .task { await store.refreshNotes(instance) }
    }

    private var hasFacts: Bool { !row.model.isEmpty || row.usdToday > 0 }
}

/// Pending notes come from the instance-wide endpoint, including notes outside the feed window. They are given to the
/// instance when its next cycle starts, so one can still be taken back until then.
private struct PendingNotesView: View {
    let instance: String
    @Environment(InstancesStore.self) private var store

    var body: some View {
        // Short lists take their own height; a long one scrolls inside the popover.
        ViewThatFits(in: .vertical) {
            list
            ScrollView { list }
        }
        .frame(maxHeight: 400)
        .task { await store.refreshNotes(instance) }
    }

    private var list: some View {
        VStack(alignment: .leading, spacing: Design.Space.s12) {
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                Text("Notes for its next cycle").font(.headline)
                Text("\(instance) reads these when its next cycle starts. Until then you can cancel one.")
                    .font(.footnote)
                    .foregroundStyle(Color.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            let notes = store.pendingNotes[instance] ?? []
            let read = store.notesRead[instance] ?? ReadState()
            LoadWarnings(read.failure) { await store.refreshNotes(instance) }
            if let error = store.noteActionError[instance] { Text(error.message).foregroundStyle(Color.warning) }
            if read.isPending(hasRows: !notes.isEmpty) {
                LoadPending("Loading notes…")
            } else if read.isEmpty(hasRows: !notes.isEmpty) {
                Text("No notes waiting.").foregroundStyle(Color.textSecondary)
            }
            ForEach(notes) { note in
                VStack(alignment: .leading, spacing: Design.Space.s4) {
                    Text(note.title ?? instance).font(.caption.weight(.semibold)).foregroundStyle(Color.textSecondary)
                    Text(note.text ?? "").font(.subheadline).fixedSize(horizontal: false, vertical: true)
                    if note.cancellable == true {
                        Button("Cancel note") { Task { await store.cancelNote(instance, note: note) } }
                            .buttonStyle(.borderless)
                            .font(.caption)
                            .foregroundStyle(Color.brand)
                    } else {
                        Text("It may already have been read; it cannot be cancelled.")
                            .font(.caption).foregroundStyle(Color.textSecondary)
                    }
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// The New thread button's face: the pencil, or a small spinner in its place while the server starts the thread (a tap
/// shows at once that it was taken; the thread opens when the server has made it).
struct NewThreadIcon: View {
    let starting: Bool

    var body: some View {
        Image(systemName: "square.and.pencil")
            .opacity(starting ? 0 : 1)
            .overlay { if starting { ProgressView().controlSize(.small) } }
            .accessibilityValue(starting ? Text("Starting") : Text(""))
    }
}

extension View {
    /// A strip over the feed (approvals, reminders, questions): on iOS in the feed's own column, its words where the
    /// messages' start; on a wide iPad they sat at the window's edges (2026-12-15).
    func stripColumn() -> some View {
        #if os(iOS)
        readingColumn()
        #else
        padding(.horizontal, Design.Space.gutter)
        #endif
    }
}
