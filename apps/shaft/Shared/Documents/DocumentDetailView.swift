import SHAFTKit
import SwiftUI

extension EnvironmentValues {
    /// Search opens a pinned page. A separate window of the same document may already be open.
    @Entry var acceptsDocumentSearchLanding = false
}

/// The conversation actions a document uses in the sidebar and in a separate window.
@MainActor
struct DocumentActions {
    let archived: Bool
    var openThread: Binding<String?> = .constant(nil)
    var revealThread: Binding<String?> = .constant(nil)
    var hasQuotes: () -> Bool = { false }
    var reply: (String) -> Void
    var openDocument: @MainActor @Sendable (String) -> Void = { _ in }

    var quoteTitle: String {
        hasQuotes() ? String(localized: "+ Quote") : String(localized: "\u{21A9}\u{FE0E} Reply")
    }
}

private struct PendingLeave {
    let action: () -> Void
    /// Why what was typed in Edit is not saved; nil: suggestions not sent.
    var unsaved: String?
}

/// The shared document page for the sidebar, window and sheet.
struct DocumentDetailView: View {
    let path: String
    let actions: DocumentActions
    var popout = false
    /// A pinned page over the main window's pane can still open in its own Mac window or in an iPhone or iPad presentation.
    var popsOut = false
    var active = true
    /// The page opens with its find bar (iPad: ⌘F in the side panel pops the document out to search it).
    var startsFind = false
    var onDelete: (() -> Void)?
    /// A tab's Open in New Window, which takes the tab along; nil opens one more window on the document.
    var popOut: (() -> Void)?
    var titled: (String) -> Void = { _ in }
    @Environment(\.pageChrome) private var pageChrome
    @Environment(\.pageGuard) private var pageGuard
    @State private var speaker = UUID()
    @Environment(\.windowTitle) private var windowTitle
    @Environment(DocumentsStore.self) private var docs
    @Environment(DocumentSaver.self) private var saver
    @Environment(InstancesStore.self) private var instances
    @Environment(\.acceptsDocumentSearchLanding) private var acceptsDocumentSearchLanding
    @Environment(\.dismiss) private var dismiss
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var preview = FilePreview()
    @State private var renameTarget: PageRenameTarget?
    @State private var renameProblem: String?
    @State private var archiveSelection: ArchiveSelection?
    @State private var archiveProblem: String?
    @State private var editing = false
    @State private var retries = 0
    @State private var selecting = false
    @State private var composing: CommentDraft?
    @State private var deleting = false
    /// The tab closing with suggestions not sent yet: what goes on once they are let go.
    @State private var leaving: PendingLeave?
    @State private var showResolved = false
    @State private var history = false
    @State private var confirmAcceptAll = false
    @State private var accepting: [SuggestionItem] = []
    /// The threads of a passage tapped in the document.
    @State private var tapped: TappedThreads?
    @State private var quoteAfterDismiss: String?
    /// The answer of a write made on this page, while it shows.
    @State private var said: String?
    @State private var rendered: (source: String, text: String)?
    @State private var placementCache: (key: CommentPlacementKey, ranges: [String: NSRange], loose: Set<String>)?
    /// The pop out's comments beside the page (`CommentsSidebar`), when its window is wide enough for both.
    @AppStorage("documents.commentsSidebar") private var sidebarChosen = true
    @State private var outerWidth: CGFloat = 0
    @State private var focusedThread: String?
    @State private var revealing: DocumentReveal?
    @State private var exporter = DocumentExporter()
    /// ⌘F in the document as the side panel draws it (the Mac's text; the pop out's editor has its own).
    @State private var find = PageFind()
    private let printer = DocumentPrinter.shared
    /// The pop out's mode (`DocumentSurface`: the document in the editor, read, edited or suggested on); the Markdown
    /// its Edit Markdown hands to the Markdown editor.
    @State private var mode = DocumentMode.view
    @State private var bridge: EditorBridge?
    @State private var markdownDraft: String?
    #if os(macOS)
    @State private var pageWidth: CGFloat = 0
    @Environment(\.openWindow) private var openWindow
    #else
    @State private var poppedOut = false
    @State private var popoutReveal: String?
    @State private var popoutFinds = false
    @State private var popoutReply: String?
    @State private var popoutDeleted = false
    @State private var popoutOpen: String?
    #endif

    /// A Mac window of its own also says whose document it is.
    private var title: String {
        let name = docs.title(of: path)
        #if os(macOS)
        return popout ? "\(name) · \(docs.instance)" : name
        #else
        return name
        #endif
    }

    private var doc: DocumentDetail? { docs.open?.path == path ? docs.open : nil }
    private var searchLanding: DocumentSearchLanding? {
        guard acceptsDocumentSearchLanding, active, pageChrome != .hidden, bridge?.loaded == true,
              let landing = instances.documentSearchLanding,
              landing.pinID == SidebarPin(instance: docs.instance, document: path).id else { return nil }
        return landing
    }

    private var seenVersion: String? {
        if let sha = doc?.sha { return sha }
        if docs.tooBigPath == path { return "too-big" }
        return nil
    }
    private var canRename: Bool { docs.list?.canRename == true && !actions.archived }
    private var canEdit: Bool { !actions.archived && doc != nil }

    private var polling: Bool {
        // Edit follows the instance's writes too: they are merged into what is being typed (DocumentAutosaver).
        active && !editing && mode != .suggest && !selecting && composing == nil && tapped == nil && !history
            && !poppedOutOnPhone && !docs.loading
    }

    private var roomy: Bool { outerWidth >= 700 }
    private var showsSidebar: Bool { popout && sidebarChosen && roomy && doc != nil }

    #if os(iOS)
    /// Moves zoom into the menu once a narrow width is measured, keeping the toolbar stable on wide pages.
    private var usesZoomMenu: Bool { outerWidth > 0 && !roomy }
    #endif

    /// A passage clicked in the page: its card in the sidebar when it shows, else its threads in a sheet.
    private func opened(_ ids: [String]) {
        if showsSidebar, let first = ids.first { focusedThread = first } else { tapped = TappedThreads(ids: ids) }
    }

    private func reveal(_ thread: String) {
        focusedThread = thread
        if let target = doc?.threads.first(where: { $0.id == thread }) {
            revealing = DocumentReveal(thread: target, count: (revealing?.count ?? 0) + 1)
        }
        bridge?.reveal(thread)
    }

    private var poppedOutOnPhone: Bool {
        #if os(iOS)
        poppedOut
        #else
        false
        #endif
    }

    #if os(iOS)
    private var popoutOnPad: Bool { UIDevice.current.userInterfaceIdiom == .pad }

    private var popoutPage: some View {
        DocumentPopout(path: path, docs: docs, archived: actions.archived, startsFind: popoutFinds,
                       revealThread: $popoutReveal,
                       hasQuotes: actions.hasQuotes, reply: { popoutReply = $0 }, deleted: {
            docs.close()
            popoutDeleted = true
        }, openDocument: { popoutOpen = $0 })
    }

    private func popoutDismissed() {
        popoutFinds = false
        popoutReveal = nil
        if let open = popoutOpen {
            popoutOpen = nil
            actions.openDocument(open)
        }
        if let text = popoutReply {
            popoutReply = nil
            actions.reply(text)
        }
        if popoutDeleted {
            popoutDeleted = false
            if popsOut, let onDelete { onDelete() } else { dismiss() }
        }
    }
    #endif

    /// A new comment on `anchor`, dictating at once when the selection's 🎙 asked for it.
    private func compose(on anchor: CommentAnchor, dictate: Bool) {
        var draft = CommentDraft(anchor: anchor)
        draft.dictates = dictate
        composing = draft
    }

    /// A new comment on the whole document, dictating at once when 🎙 asked for it.
    private func composeWhole(dictate: Bool) {
        var draft = CommentDraft(anchor: nil)
        draft.dictates = dictate
        composing = draft
    }

    /// A reply in `thread`, dictating at once when 🎙 asked for it.
    private func composeReply(to thread: String, dictate: Bool) {
        var draft = CommentDraft(thread: thread)
        draft.dictates = dictate
        composing = draft
    }

    /// The pop out's page: the editor in its mode.
    private func surface(_ doc: DocumentDetail, bridge: EditorBridge) -> some View {
        DocumentSurface(path: path, doc: doc, mode: $mode, archived: actions.archived, bridge: bridge,
                        editMarkdown: { text in
                            markdownDraft = text
                            mode = .view
                            editing = true
                        },
                        comment: { compose(on: $0, dictate: $1) },
                        opened: opened, openDocument: actions.openDocument)
    }

    private var uxName: UXWord {
        popsOut || !popout ? "document" : "document.popout"
    }

    var body: some View {
        let page = doc
        let placementKey = page.flatMap { doc in
            rendered.flatMap { $0.source == doc.text ? CommentPlacementKey(doc: doc, rendered: $0.text) : nil }
        }
        let placement = placementCache.flatMap { $0.key == placementKey ? $0 : nil }
        let locations = placement?.ranges
        HStack(spacing: 0) {
        if popout, let doc = page, let bridge {
            surface(doc, bridge: bridge)
        } else {
        ScrollViewReader { proxy in
            ScrollView {
                VStack(alignment: .leading, spacing: Design.Space.turn) {
                    if let doc = page {
                        if let overwritten = doc.overwritten, !actions.archived {
                            OverwrittenNotice(path: path, overwritten: overwritten, sha: doc.sha)
                        }
                        suggestionSummary(doc, proxy: proxy)
                        DocumentMarkdown(doc: doc, actions: actions,
                                         comment: actions.archived ? nil : { compose(on: $0, dictate: $1) },
                                         opens: opened, reveal: revealing, instance: docs.instance, find: find)
                            .frame(maxWidth: .infinity, alignment: .leading)
                        if !showsSidebar { threads(doc, locations: locations) }
                    } else if let error = docs.error {
                        ContentUnavailableView {
                            Label(error.code == "too_big" ? "Too big to show" : "Could not open it",
                                  systemImage: "doc.questionmark")
                        } description: {
                            Text(error.message)
                        } actions: {
                            if error.code == "too_big" {
                                Button("Download…") { saver.download(path, from: docs) }
                            } else {
                                Button("Try again") { retries += 1 }
                            }
                        }
                        .frame(maxWidth: .infinity)
                    } else {
                        ProgressView().frame(maxWidth: .infinity).padding(.top, Design.Space.s24)
                    }
                }
                .readingColumn()
                .padding(.vertical, Design.Space.s16)
            }
            .readingTextSize()
            .modifier(DocumentZoomed(on: popout))
            #if os(macOS)
            .pageFind(doc == nil ? nil : find)
            #else
            .background {
                // The side panel draws the document as SwiftUI text, which cannot mark matches: ⌘F searches it
                // in the pop out's editor instead, with its find bar open.
                if doc != nil {
                    Button("") {
                        popoutFinds = true
                        poppedOut = true
                    }
                    .keyboardShortcut("f")
                    .opacity(0)
                    .accessibilityHidden(true)
                }
            }
            #endif
            #if os(macOS)
            .background(Color.canvas.ignoresSafeArea())          // under the toolbar too: no seam at its foot
            #else
            .background(Color.canvas)
            #endif
            .onChange(of: actions.openThread.wrappedValue) { _, thread in
                guard !popout, let thread, doc != nil else { return }
                revealResolved(thread)
                withAnimation(reduceMotion ? nil : Design.Motion.spring) { proxy.scrollTo(thread, anchor: .top) }
                actions.openThread.wrappedValue = nil
            }
            .task(id: doc?.sha) {
                if !popout, let thread = actions.openThread.wrappedValue, doc != nil {
                    revealResolved(thread)
                    try? await Task.sleep(for: .milliseconds(200))
                    guard !Task.isCancelled, actions.openThread.wrappedValue == thread else { return }
                    proxy.scrollTo(thread, anchor: .top)
                    actions.openThread.wrappedValue = nil
                }
            }
        }
        }
            if showsSidebar, let doc = page {
                Rectangle().fill(Color.hairline).frame(width: 1).ignoresSafeArea()
                CommentsSidebar(doc: doc, locations: locations, order: placementCache?.ranges ?? [:],
                                archived: actions.archived, focused: $focusedThread,
                                reveal: reveal,
                                reply: { composeReply(to: $0, dictate: false) },
                                dictateReply: { composeReply(to: $0, dictate: true) },
                                edit: { composing = CommentDraft(editing: $0) },
                                commentWhole: { composeWhole(dictate: false) },
                                dictateWhole: { composeWhole(dictate: true) })
                    .frame(width: min(340, outerWidth * 0.36))
                    .transition(.move(edge: .trailing))
            }
        }
        .environment(preview)
        .environment(\.openCommentDocument, actions.openDocument)
        .filePreview(preview)
        .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { outerWidth = $0 }
        .uxScreen(uxName, visible: active && !poppedOutOnPhone)
        .navigationTitle(windowTitle ?? title)
        #if os(iOS)
        .navigationBarTitleDisplayMode(.inline)
        #endif
        #if os(macOS)
        .modifier(DocumentToolbar(popout: popout, title: docs.title(of: path), page: { toolbarActions },
                                  toolbar: { toolbar }))
        .onAppear {
            pageGuard?.speaks(for: speaker)
            pageGuard?.leave = leave
            pageGuard?.holds = { mode != .view || editing || composing != nil || bridge?.holdsTyping?() == true }
            pageGuard?.settle = settle
            pageGuard?.writing = { writing }
            pageGuard?.name = docs.title(of: path)
            pageGuard?.reopen = { bridge?.reopenEdit?() }
        }
        .onDisappear {
            pageGuard?.left(speaker)
        }
        .confirmationDialog(leaving?.unsaved == nil ? "Drop your suggestions on \(path)?"
                                                    : "Close \(path) before your last changes are saved?",
                            isPresented: Binding(get: { leaving != nil }, set: { if !$0 { leaving = nil } }),
                            titleVisibility: .visible) {
            Button(leaving?.unsaved == nil ? "Discard suggestions" : "Close anyway", role: .destructive) {
                let next = leaving
                leaving = nil
                if next?.unsaved == nil { bridge?.discard() }
                next?.action()
            }
        } message: {
            if let why = leaving?.unsaved { Text(why) }
        }
        .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { pageWidth = $0 }
        .inspectorPage()
        #else
        .toolbar { toolbar }
        #endif
        .onChange(of: searchLanding, initial: true) { _, landing in
            guard let landing, let bridge, landing == instances.documentSearchLanding,
                  let passage = instances.takeDocumentSearchLanding(for: landing.pinID) else { return }
            bridge.find.open(at: passage)
        }
        .onDisappear {      // left before it loaded: the passage is not for the next time it is opened
            guard acceptsDocumentSearchLanding else { return }
            _ = instances.takeDocumentSearchLanding(for: SidebarPin(instance: docs.instance, document: path).id)
        }
        // A tab opened for a comment's thread, also one whose page already shows.
        .onChange(of: ThreadAsked(open: actions.openThread.wrappedValue, reveal: actions.revealThread.wrappedValue,
                                  ready: bridge?.loaded == true), initial: true) { _, request in
            guard popout, request.ready else { return }
            if let thread = request.open {
                actions.openThread.wrappedValue = nil
                if showsSidebar { reveal(thread) } else { tapped = TappedThreads(ids: [thread]) }
            }
            if let thread = request.reveal {
                actions.revealThread.wrappedValue = nil
                reveal(thread)
            }
        }
        .promptPageRename($renameTarget) { target, title in
            guard canRename, let path = target.path else { return }
            Task {
                if !(await docs.rename(path, title: title, updating: instances)) {
                    renameProblem = docs.error?.message
                    if doc == nil { await docs.load(path) }
                }
            }
        }
        .alert("Could not rename document", isPresented: Binding(
            get: { renameProblem != nil }, set: { if !$0 { renameProblem = nil } }
        )) {
            Button("OK", role: .cancel) {}
        } message: { Text(renameProblem ?? "") }
        .onChange(of: docs.knownTitle(of: path), initial: true) { _, title in
            if let title { titled(title) }
        }
        .task(id: path) {
            instances.trackDocumentTitles(in: docs)
            if doc == nil { await docs.load(path) }
            if docs.list == nil { await docs.refreshList() }
            #if DEBUG
            // A dev run opens a pop out straight into editing in place: a script cannot press the pencil.
            if popout, ProcessInfo.processInfo.environment["SHAFT_DEV_DOC_EDIT"] == "1", canEdit { mode = .edit }
            if popout, ProcessInfo.processInfo.environment["SHAFT_DEV_DOC_EDIT"] == "suggest", canEdit { mode = .suggest }
            #endif
        }
        .task(id: polling) {
            guard polling else { return }
            while !Task.isCancelled {
                do { try await Task.sleep(for: .seconds(3)) } catch { return }
                if popout && docs.list == nil { await docs.refreshList() }
                await docs.followDocument(path)
            }
        }
        // Try again: a task of this page, so it ends with it and never lands on the next document shown.
        .task(id: retries) { if retries > 0 { await docs.load(path) } }
        .onChange(of: doc != nil, initial: true) { _, here in
            guard popout, here, bridge == nil, let doc else { return }
            let made = EditorBridge(markdown: doc.text, zoom: DocumentZoom.stepped(
                UserDefaults.standard.object(forKey: DocumentZoom.storageKey) as? Double ?? 1), mode: mode)
            bridge = made
            if startsFind {
                Task {
                    for _ in 0..<100 where !made.loaded { try? await Task.sleep(for: .milliseconds(50)) }
                    made.find.open()
                }
            }
        }
        .onChange(of: doc?.text, initial: true) { _, text in
            rendered = text.map { ($0, RenderedText.plain(AgentMarkdown.documentBody($0))) }
        }
        .task(id: placementKey) {
            guard let placementKey, let page, placementCache?.key != placementKey else { return }
            let threads = page.threads
            let rendered = placementKey.rendered
            let (ranges, loose) = await Task.detached(priority: .userInitiated) {
                threads.reduce(into: ([String: NSRange](), Set<String>())) { result, thread in
                    let match = Anchoring.locate(thread, in: rendered)
                    result.0[thread.id] = match?.range
                    if match?.loose == true { result.1.insert(thread.id) }
                }
            }.value
            if !Task.isCancelled { placementCache = (placementKey, ranges, loose) }
        }
        .refreshable {
            UXLog.shared.record(.control, "refresh", at: UXPlace(file: #fileID, line: #line, function: #function))
            await docs.load(path)
        }
        #if os(iOS)
        .fullScreenCover(isPresented: popoutOnPad ? $poppedOut : .constant(false), onDismiss: popoutDismissed) {
            popoutPage
        }
        .sheet(isPresented: popoutOnPad ? .constant(false) : $poppedOut, onDismiss: popoutDismissed) {
            popoutPage
                .presentationSizing(.page)
                .presentationDetents([.large])
        }
        #endif
        .sheet(isPresented: $editing) {
            if let doc {
                DocumentEditor(path: path, text: markdownDraft ?? doc.text, sha: doc.sha, docs: docs)
                    .environment(docs)
            }
        }
        .sheet(isPresented: $selecting) {
            if doc != nil {
                DocumentSelectSheet(text: rendered?.text ?? "", actions: actions) { compose(on: $0, dictate: $1) }
            }
        }
        .sheet(item: $composing) { draft in
            CommentComposer(draft: draft, docs: docs, target: path)
        }
        .sheet(item: $tapped, onDismiss: {
            if let thread = quoteAfterDismiss {
                quoteAfterDismiss = nil
                showQuote(thread)
            }
        }) { tapped in
            CommentThreadsSheet(ids: tapped.ids, threads: page?.threads ?? [], locations: locations,
                                archived: actions.archived, showQuote: {
                quoteAfterDismiss = $0
                self.tapped = nil
            })
                .environment(docs)
                .environment(\.openCommentDocument, actions.openDocument)
        }
        .sheet(isPresented: $history) { DocumentHistory(path: path, docs: docs) }
        .archiveDocumentSheet(selection: $archiveSelection, problem: $archiveProblem, docs: docs,
                              client: instances.client, open: actions.openDocument)
        .confirmationDialog("Accept all applicable suggestions?", isPresented: $confirmAcceptAll, titleVisibility: .visible) {
            Button("Accept all") {
                let items = accepting
                Task { await docs.decideSuggestions(path: path, items: items, action: .accept) }
            }
        }
        .confirmationDialog("Delete \(path)?", isPresented: $deleting, titleVisibility: .visible) {
            Button("Delete", role: .destructive) {
                guard let doc else { return }
                Task {
                    if await docs.delete(path: path, sha: doc.sha) {
                        if let onDelete { onDelete() } else { dismiss() }
                    }
                }
            }
        } message: {
            Text("\(docs.instance) hears of it with your next message. Earlier versions stay in its git history.")
        }
        .safeAreaBar(edge: .bottom) {
            if let error = docs.error, doc != nil {
                DocumentStatus(text: error.message, color: Color.danger)
            } else if let said {
                DocumentStatus(text: said, color: Color.textSecondary)
            }
        }
        .documentExporter(exporter, docs: docs, saver: saver)
        #if os(macOS)
        .menuDocumentPrint(printAction)
        #endif
        .onChange(of: docs.said) { _, new in said = new }
        .task(id: said) {
            // A write's answer shows for a moment: left up it hid the page, and any failure after it.
            guard said != nil else { return }
            try? await Task.sleep(for: .seconds(6))
            if !Task.isCancelled { said = nil }
        }
        .environment(\.looseCommentPlaces, placement?.loose ?? [])
        .marksPageRead(instance: docs.instance, page: .document(path: path), version: seenVersion,
                       covered: !active || history || poppedOutOnPhone)
    }

    /// A resolved thread sits in its fold: opening it from the chat opens the fold too.
    private func revealResolved(_ thread: String) {
        if doc?.threads.contains(where: { $0.id == thread && $0.state != "open" }) == true { showResolved = true }
    }

    @ToolbarContentBuilder
    private var toolbar: some ToolbarContent {
        #if os(macOS)
        InspectorHeader(title: docs.title(of: path), width: pageWidth,
                            buttons: 1 + (canEdit ? 1 : 0) + (showsHistory ? 1 : 0),
                            menus: 1, symbol: "chevron.left", label: "Back", action: { dismiss() }, filePath: path) { toolbarActions }
        #else
        ToolbarItemGroup(placement: .primaryAction) { toolbarActions }
        #endif
    }

    @ViewBuilder
    private var toolbarActions: some View {
        if popout && doc != nil {
            #if os(iOS)
            if !usesZoomMenu { DocumentZoomControls() }
            #else
            DocumentZoomControls()
            #endif
            if roomy {
                Toggle(isOn: $sidebarChosen) {
                    Label(sidebarChosen ? "Hide Comments" : "Show Comments", systemImage: "sidebar.right")
                }
                .toggleStyle(.button)
                .keyboardShortcut("c", modifiers: [.command, .option])
                .help(sidebarChosen ? "Hide Comments (⌥⌘C)" : "Show Comments (⌥⌘C)")
            }
        }
        if popout && canEdit {
            // Viewing / Editing / Suggesting, as a word processor's mode menu.
            Picker(selection: $mode) {
                ForEach(DocumentMode.allCases) { mode in
                    Label(mode.title, systemImage: mode.symbol).tag(mode)
                }
            } label: {
                Label(mode.title, systemImage: mode.symbol)
            }
            .pickerStyle(.menu)
            .labelStyle(.titleAndIcon)
            .labelsVisibility(pageChrome == .bar ? .hidden : .automatic)     // a bar draws the label beside the choice
            .fixedSize()
            .help("Mode: view, edit in place or suggest edits")
            // Edit saves as it goes; only suggestions not sent yet hold the mode.
            .disabled(mode == .suggest && bridge?.dirty == true)
        } else if canEdit {
            Button {
                markdownDraft = nil
                editing = true
            } label: { Image(systemName: "pencil") }
                .keyboardShortcut("e", modifiers: .command)
                .accessibilityLabel("Edit")
                .help("Edit (⌘E)")
        }
        if showsHistory {
            Button { history = true } label: { Label("History", systemImage: "clock.arrow.circlepath") }
                .labelStyle(.iconOnly)
                .help("History")
        }
        if !popout || popsOut {
            #if os(macOS)
            if popout {
                Button {
                    if let popOut { popOut() } else { follow(.window) }
                } label: { Image(systemName: "macwindow.badge.plus") }
                    .accessibilityLabel("Open in New Window")
                    .help("Open in New Window")
            } else {
                // The side panel's: the same document with the window's room, as its links open.
                Button { follow(LinkWindows.click) } label: { Image(systemName: "macwindow.on.rectangle") }
                    .accessibilityLabel("Open in Tab")
                    .help("Open in a tab (⌥-click: in a new window)")
            }
            #else
            Button { poppedOut = true } label: { Label("Pop Out", systemImage: "arrow.up.forward.app") }
            #endif
        }
        Menu {
            if canRename {
                PageRenameButton {
                    renameTarget = PageRenameTarget(instance: docs.instance, path: path, title: docs.title(of: path))
                }
            }
            if let doc {
                Button { selecting = true } label: { Label("Select text", systemImage: "selection.pin.in.out") }
                // As the web's copy button: the document's Markdown as it is on disk
                Button { Clipboard.copy(doc.text) } label: { Label("Copy Markdown", systemImage: "doc.on.doc") }
                if !actions.archived {
                    Button { composeWhole(dictate: false) } label: {
                        Label("Comment on the whole document", systemImage: "text.bubble")
                    }
                    Button { composeWhole(dictate: true) } label: {
                        Label("Dictate a comment on the whole document", systemImage: "mic")
                    }
                }
            }
            DocumentArchiveButton(path: path, docs: docs, selection: $archiveSelection, problem: $archiveProblem)
            if !actions.archived && doc != nil && instances.docPinsSupported {
                DocPinButton(instance: docs.instance, path: path)
            }
            if doc != nil {
                Button(action: printDocument) { Label("Print…", systemImage: "printer") }
                    .disabled(printer.busy)
                PrintTextSizePicker()
            }
            Button { saver.download(path, from: docs) } label: { Label("Download…", systemImage: "arrow.down.doc") }
            if doc != nil {
                Button { exporter.word(path, docs: docs, saver: saver) } label: {
                    Label("Download as Word…", systemImage: "doc.richtext")
                }
                Button { exporter.google(path, docs: docs, saver: saver) } label: {
                    Label("Export to Google Docs…", systemImage: "square.and.arrow.up")
                }
                .disabled(exporter.busy != nil)
            }
            #if os(iOS)
            if popout && doc != nil && usesZoomMenu {
                Divider()
                DocumentZoomMenuItems()
            }
            #endif
            if !actions.archived && doc != nil {
                Divider()
                Button(role: .destructive) { deleting = true } label: { Label("Delete…", systemImage: "trash") }
            }
        } label: {
            Image(systemName: "ellipsis")
        }
        .accessibilityLabel("Document actions")
    }

    #if os(macOS)
    private func follow(_ click: LinkClick) {
        LinkWindows.follow(path, instance: docs.instance, cid: docs.cid, archived: actions.archived, click: click,
                           using: openWindow)
    }

    /// Asked by the page's tab before it goes: text typed in Edit is saved, suggestions not sent yet are asked about.
    private func leave(_ action: @escaping () -> Void) {
        // A comment or the Markdown being written in a sheet: the sheet is answered first.
        if let writing {
            let alert = NSAlert()
            alert.messageText = String(localized: "\(docs.title(of: path)) can't close yet")
            alert.informativeText = writing
            alert.runModal()
            return
        }
        Task {
            // What Edit left behind is on its way in, not suggestions, until the page opens in Suggest.
            if mode == .suggest, bridge?.holdsTyping?() != true, await bridge?.holdsSuggestions() == true {
                leaving = PendingLeave(action: action)
            } else if let why = await bridge?.finishSaving?() {
                leaving = PendingLeave(action: action, unsaved: why)
            } else {
                action()
                bridge?.reopenEdit?()                           // still here: the quit it was asked for did not go on
            }
        }
    }

    /// What is being written in a sheet over the page: a comment is saved nowhere, the Markdown up to a moment ago.
    private var writing: String? {
        if composing != nil { return String(localized: "You are writing a comment. Send it or cancel it first.") }
        if editing { return String(localized: "Its Markdown is open for editing. Press Done first, so that all of it is saved.") }
        return nil
    }

    /// Before a quit: saves what was typed, and says what would be lost.
    private func settle() async -> String? {
        await QuitReview.settle(writing: writing) {
            if mode == .suggest, bridge?.holdsTyping?() != true {
                return await bridge?.holdsSuggestions() == true ? String(localized: "Your suggestions are not sent.") : nil
            }
            return await bridge?.finishSaving?()
        }
    }
    #endif

    private var showsHistory: Bool { doc?.history == true && !actions.archived }

    /// What ⌘P prints in this window: this document, once loaded, while its page is the one in use.
    private var printAction: (() -> Void)? {
        guard doc != nil, active, pageChrome != .hidden else { return nil }
        return printDocument
    }

    /// Print…: the document as it reads, without its comments, through the system's print panel.
    private func printDocument() {
        guard let doc, !printer.busy else { return }
        let title = ((path as NSString).lastPathComponent as NSString).deletingPathExtension
        Task {
            do { try await printer.print(markdown: AgentMarkdown.documentBody(doc.text), title: title) }
            catch { saver.problem = error.localizedDescription }
        }
    }

    @ViewBuilder
    private func suggestionSummary(_ doc: DocumentDetail, proxy: ScrollViewProxy) -> some View {
        let open = doc.threads.flatMap(\.posts).flatMap { post in
            post.suggestions.filter { $0.state == "open" }.map { (SuggestionItem(pid: post.pid, n: $0.n), $0.applies) }
        }
        if let first = open.first {
            let applicable = open.filter { $0.1 }.map { $0.0 }
            ViewThatFits(in: .horizontal) {
                HStack { suggestionActions(open.count, first: first.0, applicable: applicable, proxy: proxy) }
                VStack(alignment: .leading) {
                    suggestionActions(open.count, first: first.0, applicable: applicable, proxy: proxy)
                }
            }
            .padding(Design.Space.s8)
            .frame(maxWidth: .infinity, alignment: .leading)
            .elevatedBlock()
        }
    }

    @ViewBuilder
    private func suggestionActions(_ count: Int, first: SuggestionItem, applicable: [SuggestionItem],
                                   proxy: ScrollViewProxy) -> some View {
        Text(count == 1 ? "1 suggestion" : "\(count) suggestions").font(.subheadline)
            .foregroundStyle(Color.textPrimary)
        Button("Go to first") {
            if !showResolved, let thread = doc?.threads.first(where: { $0.posts.contains { $0.pid == first.pid } }),
               thread.state != "open" {
                showResolved = true
                // Give the disclosure time to lay out the newly visible card.
                Task { @MainActor in
                    try await Task.sleep(for: .milliseconds(200))
                    scrollToSuggestion(first, proxy: proxy)
                }
            } else {
                scrollToSuggestion(first, proxy: proxy)
            }
        }
        .buttonStyle(.bordered).controlSize(.small)
        .accessibilityLabel("Go to first suggestion")
        if !actions.archived && applicable.count >= 2 {
            Button("Accept all") {
                accepting = applicable
                confirmAcceptAll = true
            }
            .buttonStyle(.bordered).controlSize(.small)
            .disabled(docs.loading)
        }
    }

    private func scrollToSuggestion(_ item: SuggestionItem, proxy: ScrollViewProxy) {
        withAnimation(reduceMotion ? nil : Design.Motion.spring) { proxy.scrollTo(item, anchor: .top) }
    }

    private func showQuote(_ thread: String) {
        #if os(iOS)
        if !popout {
            popoutReveal = thread
            poppedOut = true
            return
        }
        #endif
        reveal(thread)
    }

    @ViewBuilder
    private func threads(_ doc: DocumentDetail, locations: [String: NSRange]?) -> some View {
        let open = doc.threads.filter { $0.state == "open" }
        let resolved = doc.threads.filter { $0.state != "open" }
        let pending = docs.outbox.newThreads(target: doc.path, threads: doc.threads)
        if !open.isEmpty || !resolved.isEmpty || !pending.isEmpty {
            VStack(alignment: .leading, spacing: Design.Space.s12) {
                Rectangle().fill(Color.hairline).frame(height: 1)
                Text("Comments")
                    .font(Design.Text.heading(2))
                    .foregroundStyle(Color.textPrimary)
                    .accessibilityAddTraits(.isHeader)
                ForEach(pending) { OutgoingCommentView(item: $0, outbox: docs.outbox) }
                ForEach(open) { thread in
                    let located = locations.map { $0[thread.id] != nil }
                    let show: (() -> Void)? = located == true ? { showQuote(thread.id) } : nil
                    CommentThreadView(thread: thread, located: located, docs: docs,
                                      reply: { composeReply(to: thread.id, dictate: false) },
                                      dictateReply: { composeReply(to: thread.id, dictate: true) },
                                      edit: { post in composing = CommentDraft(editing: post) },
                                      showAnchor: show, documentArchived: actions.archived)
                        .id(thread.id)
                }
                if !resolved.isEmpty {
                    DisclosureGroup(isExpanded: $showResolved.uxDisclosure()) {
                        VStack(spacing: Design.Space.s12) {
                            ForEach(resolved) { thread in
                                let located = locations.map { $0[thread.id] != nil }
                                CommentThreadView(thread: thread, located: located, docs: docs,
                                                  reply: { composeReply(to: thread.id, dictate: false) },
                                                  dictateReply: { composeReply(to: thread.id, dictate: true) },
                                                  edit: { post in composing = CommentDraft(editing: post) },
                                                  documentArchived: actions.archived)
                                    .id(thread.id)
                            }
                        }
                        .padding(.top, Design.Space.s8)
                    } label: {
                        Text("Resolved (\(resolved.count))").font(.subheadline).foregroundStyle(Color.textSecondary)
                    }
                    .tint(Color.textSecondary)
                    .frame(minHeight: 44)
                }
            }
        }
    }
}

/// "Lines you wrote were dropped by a later write of <n>" with the diff and Restore yours (§10.2 `overwritten`).
struct OverwrittenNotice: View {
    let path: String
    let overwritten: Overwritten
    let sha: String
    @Environment(DocumentsStore.self) private var docs
    @State private var open = false
    @State private var confirmRestore = false

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            HStack(alignment: .firstTextBaseline, spacing: Design.Space.s8) {
                Text(overwritten.lines == 1
                     ? "1 line you saved at \(Stamp.short(overwritten.ts)) was dropped by a later write."
                     : "\(overwritten.lines) lines you saved at \(Stamp.short(overwritten.ts)) were dropped by a later write.")
                    .foregroundStyle(Color.textPrimary)
            }
            HStack(spacing: Design.Space.s12) {
                Button("Restore yours") { confirmRestore = true }
                    .compactPrimary()
                // The later version is the one to keep: the notice goes, and the chat forgets the save it compared.
                Button("Ignore") { Task { _ = await docs.ignoreOverwritten(path: path) } }
                    .buttonStyle(.bordered).controlSize(.small)
                    .help("Keep the current version and hide this")
            }
            // As the web asks: putting it back replaces the current version, whose later changes are only in the diff.
            .confirmationDialog("Put your version back?", isPresented: $confirmRestore, titleVisibility: .visible) {
                Button("Restore yours", role: .destructive) {
                    Task { _ = await docs.save(path: path, text: overwritten.text, sha: sha) }
                }
                Button("Cancel", role: .cancel) {}
            } message: {
                Text("It replaces the current one: its changes since are lost (they are in the diff below).")
            }
            DisclosureGroup(isExpanded: $open.uxDisclosure()) {
                DocumentDiff(text: overwritten.diff).padding(.top, Design.Space.s8)
            } label: {
                Text("What changed").font(.footnote).foregroundStyle(Color.textSecondary)
            }
            .tint(Color.textSecondary)
            .frame(minHeight: 44)
        }
        .padding(.leading, Design.Space.s12)
        .overlay(alignment: .leading) { AccentBar(color: .warning) }
        .accessibilityElement(children: .contain)
    }
}

/// Editing a document's Markdown, with no Save step: what is typed is saved a moment after the typing stops, merged into
/// whatever the instance wrote meanwhile (`DocumentAutosaver`); its changes come into the text while nothing is typed.
struct DocumentEditor: View {
    let path: String
    @State private var text: String
    @State private var autosaver: DocumentAutosaver
    private let docs: DocumentsStore
    @Environment(\.dismiss) private var dismiss
    @State private var closing = false
    @State private var editor = EditorText()

    /// `text` is what the server holds, as of `sha` (Edit Markdown from the pop out saves its own text first).
    init(path: String, text: String, sha: String, docs: DocumentsStore) {
        self.path = path
        self.docs = docs
        _text = State(initialValue: text)
        _autosaver = State(initialValue: DocumentAutosaver(text: text, sha: sha) { text, base, id in
            try await docs.autosave(path: path, text: text, base: base, id: id)
        })
    }

    var body: some View {
        NavigationStack {
            TextEditor(text: $text)
                .reached(by: editor)
                .font(Design.Text.code)
                .lineSpacing(Design.Text.lineSpacing)
                .foregroundStyle(Color.textPrimary)
                .scrollContentBackground(.hidden)
                .frame(maxWidth: Design.measure)
                .padding(.horizontal, Design.Space.s12)
                .frame(maxWidth: .infinity)
                .background(Color.canvas)
                .accessibilityLabel("Markdown of \(path)")
                .uxScreen("document.editor")
                .navigationTitle(docs.title(of: path))
                #if os(iOS)
                .navigationBarTitleDisplayMode(.inline)
                #endif
                .toolbar {
                    ToolbarItem(placement: .confirmationAction) {
                        Button("Done") { close() }
                            .keyboardShortcut(.cancelAction)
                            .disabled(closing)
                    }
                }
                .safeAreaBar(edge: .bottom) { AutosaveStatus(autosaver: autosaver) }
                .onChange(of: text) { autosaver.typing(text) }
                .task(id: text) {
                    // A moment after the typing stops.
                    do { try await Task.sleep(for: .milliseconds(700)) } catch { return }
                    autosaver.edited(text)
                }
                .onChange(of: docs.open) { _, open in
                    guard let open, open.path == path else { return }
                    Task { await autosaver.remote(text: open.text, sha: open.sha) }
                }
                .task(id: path) {
                    // The pop out may be closed: the sheet follows the instance's writes on its own.
                    while !Task.isCancelled {
                        do { try await Task.sleep(for: .seconds(3)) } catch { return }
                        await docs.followDocument(path)
                        await autosaver.catchUp()       // refused while a letter was being composed
                    }
                }
                .onDisappear { Task { [autosaver, text] in autosaver.edited(text); await autosaver.flush() } }
        }
        .sheetFrame()
        .staysThroughQuit()
        .onAppear { wire() }
    }

    private func wire() {
        autosaver.apply = { merged, read in
            guard text == read, editor.replace(read, with: merged) else { return false }
            text = merged
            return true
        }
        autosaver.current = { text }
    }

    private func close() {
        closing = true
        Task {
            autosaver.edited(text)
            await autosaver.flush()
            dismiss()
        }
    }
}

/// Select text in a document: ↩ Reply quotes it into the composer (from notes/docs/<path>) and closes the documents
/// so the composer shows; 💬 Comment opens a comment on the selection.
struct DocumentSelectSheet: View {
    let text: String
    let actions: DocumentActions
    var comment: (CommentAnchor, Bool) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var selection = NSRange(location: 0, length: 0)

    var body: some View {
        NavigationStack {
            SelectableTextView(text: text, selection: $selection,
                               quoteTitle: actions.quoteTitle,
                               onQuote: quote.map { reply in { selected, _ in reply(selected) } },
                               dictatesQuote: false, onComment: commentOnRange)
                .background(Color.canvas)
                .uxScreen("select.text")
                #if os(iOS)
                .navigationTitle("Select text")
                .navigationBarTitleDisplayMode(.inline)
                #else
                .sheetTitle("Select text")
                #endif
                #if os(iOS)
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) { Button("Done") { dismiss() } }
                    if !actions.archived {
                        ToolbarItemGroup(placement: .primaryAction) {
                            commentButton
                            dictateCommentButton
                            replyButton
                        }
                    }
                }
                #else
                .safeAreaInset(edge: .bottom, spacing: 0) {
                    SheetFooter {
                        Button("Done") { dismiss() }.keyboardShortcut(.cancelAction)
                        if !actions.archived {
                            commentButton
                            dictateCommentButton
                            replyButton.compactPrimary().keyboardShortcut(.defaultAction)
                        }
                    }
                }
                #endif
        }
        .sheetFrame()
    }

    private var quote: ((String) -> Void)? {
        guard !actions.archived else { return nil }
        return { selected in reply(selected) }
    }

    private var commentOnRange: ((String, NSRange, Bool) -> Void)? {
        guard !actions.archived else { return nil }
        return { _, range, dictate in commentOn(range, dictate: dictate) }
    }

    private var commentButton: some View {
        Button { commentOn(selection, dictate: false) } label: { Image(systemName: "text.bubble") }
            .disabled(selection.length == 0)
            .accessibilityLabel("Comment on the selection")
    }

    private var dictateCommentButton: some View {
        Button { commentOn(selection, dictate: true) } label: { Image(systemName: "mic") }
            .disabled(selection.length == 0)
            .accessibilityLabel("Dictate a comment on the selection")
            .help("Comment on the selection by dictating")
    }

    private var replyButton: some View {
        Button("\u{21A9}\u{FE0E} Reply") { reply((text as NSString).substring(with: selection)) }
            .disabled(selection.length == 0)
    }

    private func reply(_ selected: String) {
        dismiss()
        actions.reply(selected)
    }

    private func commentOn(_ range: NSRange, dictate: Bool) {
        guard let anchor = Anchoring.anchor(in: text, range: range) else { return }
        dismiss()
        comment(anchor, dictate)
    }
}

/// The threads a tap on a commented passage opens.
struct TappedThreads: Identifiable {
    let ids: [String]
    var id: String { ids.joined(separator: ",") }
}

extension View {
    /// The document's column (spec §5): at most the reading width (Settings → Appearance) wide and centred, with the screen's gutter, or the
    /// phone's in the narrow inspector, where a wider one would take a sixth of the text.
    func readingColumn() -> some View {
        modifier(ReadingColumn())
    }

    /// A thread's or a notice's one primary action: a small accent button with text that keeps its contrast.
    func compactPrimary() -> some View {
        buttonStyle(CompactAccentButton())
    }
}

private struct ReadingColumn: ViewModifier {
    @State private var width: CGFloat = 0
    @Environment(\.documentZoom) private var zoom
    private var style = ReadingStyle()

    func body(content: Content) -> some View {
        content
            .frame(maxWidth: style.measure * zoom, alignment: .leading)     // a zoomed page keeps its words to a line
            .padding(.horizontal, width > 0 && width < 400 ? Design.Space.s16 : Design.Space.gutter)
            .frame(maxWidth: .infinity)
            .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { width = $0 }
    }
}

private struct ThreadAsked: Equatable {
    let open: String?
    let reveal: String?
    let ready: Bool
}

private struct CommentPlacementKey: Equatable {
    struct Thread: Equatable {
        let id: String
        let anchor: CommentAnchor?
        let place: CommentThread.Placement
        let state: String
    }

    let sha: String
    let rendered: String
    let threads: [Thread]

    init(doc: DocumentDetail, rendered: String) {
        sha = doc.sha
        self.rendered = rendered
        threads = doc.threads.map { Thread(id: $0.id, anchor: $0.anchor, place: $0.place, state: $0.state) }
    }
}

#if os(macOS)
/// The page's actions: a pop out's or a tab's where `pageChrome` says, the side panel's in the inspector's header.
private struct DocumentToolbar<Page: View, Header: ToolbarContent>: ViewModifier {
    let popout: Bool
    let title: String
    @ViewBuilder let page: () -> Page
    @ToolbarContentBuilder let toolbar: () -> Header

    func body(content: Content) -> some View {
        if popout { content.pageActions(title: title, page) } else { content.toolbar(content: toolbar) }
    }
}
#endif
