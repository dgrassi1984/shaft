import SHAFTKit
import SwiftUI
import WebKit
#if os(macOS)
import AppKit
#endif

/// The instance's artifacts in the side panel: the list, then one artifact with its comments. The panel owns the store.
/// The chat screen records which artifact is open so it can reopen when the Artifacts segment comes back.
struct ArtifactsPanel: View {
    let artifacts: ArtifactsStore
    @Environment(ChatScreenModel.self) private var screen
    @Environment(InstancesStore.self) private var store
    @State private var path: [String] = []
    @State private var deleteTarget: ArtifactDeleteTarget?
    @State private var deleting = false
    @State private var renameTarget: PageRenameTarget?

    private var canRename: Bool { artifacts.list?.canRename == true && !screen.archived }

    private var canDelete: Bool { artifacts.list?.canDelete == true && !screen.archived }

    var body: some View {
        let hasRows = artifacts.list?.artifacts.isEmpty == false
        let read = artifacts.listRead
        NavigationStack(path: $path.uxRows("artifacts") { $1.count > $0.count }) {
            List(artifacts.list?.artifacts ?? []) { entry in
                NavigationLink(value: entry.slug) {
                    ArtifactRow(entry: entry,
                                changed: artifacts.listConfirmed && store.pageMarks.isNew(screen.instance, artifact: entry),
                                pinned: store.isPinned(screen.instance, slug: entry.slug))
                }
                .listRowBackground(Color.clear)
                .listRowSeparatorTint(Color.hairline)
                .contextMenu {
                    if store.pinsSupported { PinButton(instance: screen.instance, entry: entry) }
                    if canRename { renameButton(entry) }
                    if canDelete {
                        if store.pinsSupported { Divider() }
                        Button(role: .destructive) {
                            deleteTarget = ArtifactDeleteTarget(slug: entry.slug, title: entry.title)
                        } label: { Label("Delete…", systemImage: "trash") }
                        .disabled(deleting)
                    }
                }
                #if os(iOS)
                .swipeActions(edge: .leading, allowsFullSwipe: true) {
                    if store.pinsSupported { PinButton(instance: screen.instance, entry: entry).tint(Color.brand) }
                }
                .swipeActions(edge: .trailing, allowsFullSwipe: false) {
                    if canRename { renameButton(entry).tint(Color.brand) }
                    if canDelete {
                        Button(role: .destructive) {
                            deleteTarget = ArtifactDeleteTarget(slug: entry.slug, title: entry.title)
                        } label: { Label("Delete", systemImage: "trash") }
                        .disabled(deleting)
                    }
                }
                #endif
            }
            .listStyle(.plain)
            .scrollContentBackground(.hidden)
            .background(Color.elevated)
            .overlay {
                if read.isEmpty(hasRows: hasRows) {
                    ContentUnavailableView {
                        Label("No artifacts yet.", systemImage: "chart.bar.xaxis")
                    } description: {
                        Text("Ask the instance for a dashboard or a page it keeps up to date: it shows here, and stays current as the instance updates it.")
                    }
                } else if read.isPending(hasRows: hasRows) {
                    LoadPending("Loading artifacts…")
                }
            }
            .safeAreaInset(edge: .top, spacing: 0) {
                if let failure = read.failure {
                    LoadWarnings(failure) { await artifacts.refresh() }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(Design.Space.s12)
                } else if read.isUpdating(hasRows: hasRows) {
                    LoadUpdating()
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(Design.Space.s12)
                }
            }
            .safeAreaInset(edge: .bottom, spacing: 0) {
                if path.isEmpty, let error = artifacts.error, error.message != read.failure {
                    DocumentStatus(text: error.message, color: Color.danger)
                }
            }
            .confirmArtifactDeletion($deleteTarget, instance: screen.instance, delete: confirmDelete)
            .promptPageRename($renameTarget) { target, title in
                guard canRename else { return }
                Task { _ = await artifacts.rename(target.slug, title: title, updating: store) }
            }
            .refreshable {
                UXLog.shared.record(.control, "refresh", at: UXPlace(file: #fileID, line: #line, function: #function))
                await artifacts.refresh()
            }
            .uxScreen("artifacts")
            .navigationTitle("Artifacts")
            .navigationDestination(for: String.self) { slug in
                ArtifactDetail(slug: slug, artifacts: artifacts, canDelete: canDelete, deleting: deleting,
                               confirmDelete: confirmDelete)
                    // NavigationStack reuses the destination when [A] becomes [B]. A new view starts the load, selection, and comments fresh.
                    .id(slug)
            }
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar(.hidden, for: .navigationBar)      // the segment above names it; ✕ is beside the segments
            #else
            .inspectorPage()
            #endif
        }
        .onAppear {
            if let slug = screen.openArtifactRequest ?? screen.shownArtifact { path = [slug] }
            screen.openArtifactRequest = nil
        }
        .onChange(of: screen.openArtifactRequest) {
            guard let slug = screen.openArtifactRequest else { return }
            screen.openArtifactRequest = nil
            path = [slug]
        }
        .onChange(of: path) {
            screen.shownArtifact = path.last
            if path.isEmpty {
                if let slug = artifacts.open?.slug { screen.clearDeckLooking(slug: slug) }
                artifacts.close()
            }
        }
        #if os(macOS) && DEBUG
        .onAppear { screen.devDeleteArtifact = delete }
        .onDisappear { screen.devDeleteArtifact = nil }
        #endif
    }

    private func renameButton(_ entry: ArtifactEntry) -> some View {
        PageRenameButton {
            renameTarget = PageRenameTarget(instance: artifacts.instance, slug: entry.slug, title: entry.title)
        }
    }

    private func confirmDelete(_ slug: String) {
        Task { _ = await delete(slug) }
    }

    private func delete(_ slug: String) async -> Bool {
        guard canDelete, !deleting else { return false }
        deleting = true
        defer { deleting = false }
        let deck = path.last == slug ? screen.panelDeck : nil
        guard await artifacts.delete(slug, updating: store) else { return false }
        deck?.discardDeletedArtifact()
        ThreadArtifacts.shared.forget(screen.instance, slug: slug)
        ArtifactZoom.shared.reset(.init(instance: screen.instance, slug: slug))
        if screen.openArtifactRequest == slug { screen.openArtifactRequest = nil }
        screen.clearDeckLooking(slug: slug)
        if screen.shownArtifact == slug { screen.shownArtifact = nil }
        if path.last == slug { path.removeAll() }
        return true
    }
}

struct PageRenameTarget {
    let instance: String
    let slug: String
    let path: String?
    let title: String
    var draft: String

    init(instance: String, slug: String, title: String) {
        self.instance = instance
        self.slug = slug
        self.path = nil
        self.title = title
        draft = title
    }

    init(instance: String, path: String, title: String) {
        self.instance = instance
        self.slug = ""
        self.path = path
        self.title = title
        draft = title
    }

    var changedTitle: String? {
        guard !draft.unicodeScalars.contains(where: { ($0.value < 32 && $0.value != 9) || $0.value == 127 }) else {
            return nil
        }
        let cleaned = draft.split(whereSeparator: \.isWhitespace).joined(separator: " ")
        guard cleaned != title, cleaned.unicodeScalars.count <= 120 else { return nil }
        return cleaned
    }
}

struct PageRenameButton: View {
    let action: () -> Void

    var body: some View {
        Button(action: action) { Label("Rename…", systemImage: "pencil") }
    }
}

extension View {
    func promptPageRename(_ target: Binding<PageRenameTarget?>,
                          rename: @escaping (PageRenameTarget, String) -> Void) -> some View {
        alert(target.wrappedValue?.path != nil ? "Rename document" : "Rename artifact", isPresented: Binding(
            get: { target.wrappedValue != nil }, set: { if !$0 { target.wrappedValue = nil } }
        )) {
            TextField("Title", text: Binding(
                get: { target.wrappedValue?.draft ?? "" }, set: { target.wrappedValue?.draft = $0 }
            ))
            Button("Rename") {
                if let page = target.wrappedValue, let title = page.changedTitle {
                    rename(page, title)
                }
            }
            .disabled(target.wrappedValue?.changedTitle == nil)
            Button("Cancel", role: .cancel) {}
        } message: {
            if target.wrappedValue?.path != nil {
                Text("Leave the title blank to show the file name.")
            } else {
                Text("Leave the title blank to restore the instance’s title.")
            }
        }
    }
}

private struct ArtifactDeleteTarget {
    let slug: String
    let title: String
}

private extension View {
    func confirmArtifactDeletion(_ target: Binding<ArtifactDeleteTarget?>, instance: String,
                                 delete: @escaping (String) -> Void) -> some View {
        confirmationDialog("Delete “\(target.wrappedValue?.title ?? "")”?", isPresented: Binding(
            get: { target.wrappedValue != nil }, set: { if !$0 { target.wrappedValue = nil } }
        ), titleVisibility: .visible, presenting: target.wrappedValue) { artifact in
            Button("Delete", role: .destructive) { delete(artifact.slug) }
            Button("Cancel", role: .cancel) {}
        } message: { _ in
            Text("It leaves every device and its open comments are closed. \(instance) hears of it with your next message or at its next cycle.")
        }
    }
}

/// An artifact in the list, as a document's row reads: its title, when it last changed and its size, and how many
/// problems it has (what it names but lacks, or asks of the network), which the page lists above itself.
/// Pin to Sidebar / Unpin from Sidebar for one artifact (§10.9): the sidebars of every device list it under Pinned.
struct PinButton: View {
    let instance: String
    let slug: String
    let title: String
    let version: String
    @Environment(InstancesStore.self) private var store

    init(instance: String, entry: ArtifactEntry) {
        self.init(instance: instance, slug: entry.slug, title: entry.title, version: entry.version)
    }

    init(instance: String, slug: String, title: String, version: String) {
        self.instance = instance
        self.slug = slug
        self.title = title
        self.version = version
    }

    var body: some View {
        let pinned = store.isPinned(instance, slug: slug)
        Button {
            Task { await store.setPin(instance, slug: slug, title: title, version: version, pinned: !pinned) }
        } label: {
            Label(pinned ? "Unpin from Sidebar" : "Pin to Sidebar", systemImage: pinned ? "pin.slash" : "pin")
        }
    }
}

private struct ArtifactRow: View {
    let entry: ArtifactEntry
    /// Changed since the operator last looked.
    var changed = false
    /// Pinned to the sidebar (§10.9).
    var pinned = false
    @ScaledMetric(relativeTo: .body) private var iconWidth = Design.Space.s24
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        let large = typeSize.isAccessibilitySize
        HStack(alignment: large ? .firstTextBaseline : .center, spacing: Design.Space.s12) {
            Image(systemName: entry.word != nil ? "doc.richtext" :
                  entry.kind == "deck" ? "rectangle.on.rectangle.angled" : "chart.bar.doc.horizontal")
                .foregroundStyle(Color.brand)
                .frame(width: iconWidth)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                HStack(spacing: Design.Space.s4) {
                    Text(entry.title)
                        .foregroundStyle(Color.textPrimary)
                        .lineLimit(large ? nil : 1)
                        .truncationMode(.tail)
                    if changed {
                        Circle().fill(Color.brand).frame(width: 7, height: 7)
                            .accessibilityLabel("changed since you looked")
                    }
                    if pinned {
                        Image(systemName: "pin.fill").font(.caption2).foregroundStyle(Color.textSecondary)
                            .accessibilityLabel("pinned to the sidebar")
                    }
                }
                Text(metadata)
                    .font(Design.Text.metadata)
                    .foregroundStyle(Color.textSecondary)
                if large { problemCount }
            }
            Spacer(minLength: 0)
            if !large { problemCount }
        }
        .frame(minHeight: 44)
        .alignmentGuide(.listRowSeparatorLeading) { $0[.leading] + iconWidth + Design.Space.s12 }
        .accessibilityElement(children: .combine)
    }

    private var metadata: String {
        let details = "\(Stamp.short(entry.mtime)) · \(DocsTree.size(entry.bytes))"
        if entry.word != nil { return "\(String(localized: "Word file", table: "Deck")) · \(details)" }
        if entry.kind == "deck" { return "\(String(localized: "Slides", table: "Deck")) · \(details)" }
        return details
    }

    @ViewBuilder
    private var problemCount: some View {
        if entry.openComments > 0 {
            HStack(spacing: Design.Space.s4) {
                Image(systemName: "text.bubble")
                Text("\(entry.openComments)")
            }
            .font(Design.Text.pill)
            .foregroundStyle(Color.brand)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("\(entry.openComments) open comments")
        }
        if !entry.problems.isEmpty {
            HStack(spacing: Design.Space.s4) {
                Image(systemName: "exclamationmark.triangle")
                Text("\(entry.problems.count)")
            }
            .font(Design.Text.pill)
            .foregroundStyle(Color.warning)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(entry.problems.count == 1 ? "1 problem" : "\(entry.problems.count) problems")
        }
    }
}

/// Pin or unpin the artifact shown (§10.9), once the server says it keeps pins.
struct ArtifactPinButton: View {
    let slug: String
    let title: String
    let artifacts: ArtifactsStore
    @Environment(InstancesStore.self) private var store

    var body: some View {
        if store.pinsSupported {
            let pinned = store.isPinned(artifacts.instance, slug: slug)
            Button {
                let version = artifacts.open.flatMap { $0.slug == slug ? $0.version : nil }
                    ?? artifacts.list?.artifacts.first { $0.slug == slug }?.version ?? ""
                Task {
                    await store.setPin(artifacts.instance, slug: slug, title: title, version: version, pinned: !pinned)
                }
            } label: { Image(systemName: pinned ? "pin.fill" : "pin") }
                .accessibilityLabel(pinned ? "Unpin from Sidebar" : "Pin to Sidebar")
                .help(pinned ? "Unpin from Sidebar" : "Pin to Sidebar")
        }
    }
}

private struct ArtifactDetail: View {
    let slug: String
    let artifacts: ArtifactsStore
    let canDelete: Bool
    let deleting: Bool
    let confirmDelete: (String) -> Void
    @Environment(\.dismiss) private var dismiss
    #if os(macOS)
    @Environment(\.openWindow) private var openWindow
    @State private var pageWidth: CGFloat = 0
    #else
    @State private var poppedOut = false
    private var popoutOnPad: Bool { UIDevice.current.userInterfaceIdiom == .pad }
    #endif

    @Environment(ChatScreenModel.self) private var screen
    @Environment(InstancesStore.self) private var store
    /// What is selected in the page now (its script reports it): Comment on the selection.
    @State private var selection: CommentAnchor?
    @State private var deck = DeckHost(pagePlaces: PagePlaces())
    @State private var saver = DocumentSaver()
    @State private var deleteTarget: ArtifactDeleteTarget?
    @State private var renameTarget: PageRenameTarget?

    private var canRename: Bool { artifacts.list?.canRename == true && !screen.archived }
    #if os(iOS)
    @State private var presenting = false
    #endif

    private func pinControl(_ title: String) -> some View {
        ArtifactPinButton(slug: slug, title: title, artifacts: artifacts)
    }

    private func actions(_ title: String) -> some View {
        Menu {
            ArtifactBrowserButton(instance: artifacts.instance, slug: slug)
            ArtifactPrintButton(deck: deck, loaded: artifacts.open?.slug == slug)
            ArtifactDownloadMenu(slug: slug, artifacts: artifacts, deck: deck, saver: saver)
            if artifacts.zoomPage(slug) != nil { PrintTextSizePicker() }
            if let page = artifacts.zoomPage(slug) {
                Divider()
                ArtifactZoomButtons(page: page, factor: ArtifactZoom.shared.factor(page))
            }
            if canRename || canDelete { Divider() }
            if canRename {
                PageRenameButton {
                    renameTarget = PageRenameTarget(instance: artifacts.instance, slug: slug, title: title)
                }
            }
            if canDelete {
                Button(role: .destructive) {
                    deleteTarget = ArtifactDeleteTarget(slug: slug, title: title)
                } label: { Label("Delete…", systemImage: "trash") }
                .disabled(deleting)
            }
        } label: {
            Image(systemName: "ellipsis")
        }
        .menuOrder(.fixed)
        .accessibilityLabel("Artifact actions")
    }

    var body: some View {
        let title = ArtifactPageView.title(of: slug, in: artifacts)
        #if os(iOS)
        let covered = poppedOut || presenting
        #else
        let covered = false
        #endif
        VStack(spacing: 0) {
            ArtifactPageView(slug: slug, artifacts: artifacts, onSelection: { selection = $0 },
                             commentOnSelection: true, deck: deck,
                             onDeckMessage: { message in
                deck.receive(message, present: presentDeck)
                if case .view(let position, _) = message, artifacts.open?.slug == slug {
                    screen.updateDeckLooking(slug: slug, position: position)
                }
            }, readOnly: screen.archived, covered: covered)
            ArtifactComments(slug: slug, artifacts: artifacts, selection: selection, deck: deck)
        }
            .uxScreen("artifact", visible: !covered)
            .navigationTitle(title)
            .confirmDeckExit(deck)
            .artifactPrintAlert(deck)
            .documentSaver(saver)
            .confirmArtifactDeletion($deleteTarget, instance: artifacts.instance, delete: confirmDelete)
            .promptPageRename($renameTarget) { target, title in
                guard canRename else { return }
                Task { _ = await artifacts.rename(target.slug, title: title, updating: store) }
            }
            .onAppear { screen.panelDeck = deck }
            .onDisappear {
                if screen.panelDeck === deck { screen.panelDeck = nil }
                deck.finishLeaving(discard: false)
            }
            #if os(macOS)
            .menuArtifact(deck, printable: artifacts.open?.slug == slug && deck.canPrint, saver: saver,
                          zoom: artifacts.zoomPage(slug))
            .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { pageWidth = $0 }
            .toolbar {
                InspectorHeader(title: title, width: pageWidth, buttons: store.pinsSupported ? 2 : 1,
                                menus: 1,
                                symbol: "chevron.left", label: "Back", action: { deck.leave { dismiss() } }) {
                    pinControl(title)
                    Button { screen.openClickedTarget(ArtifactTarget.of(slug), using: openWindow) } label: {
                        Image(systemName: "macwindow.on.rectangle")
                    }
                        .accessibilityLabel("Open in Tab")
                        .help("Open in a tab (⌥-click: in a new window)")
                    actions(title)
                }
            }
            .inspectorPage()
            #else
            .navigationBarBackButtonHidden()
            .navigationBarTitleDisplayMode(.inline)
            .toolbar(.visible, for: .navigationBar)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button { deck.leave { dismiss() } } label: {
                        Label("Back", systemImage: "chevron.left")
                    }
                }
                ToolbarItem(placement: .primaryAction) {
                    pinControl(title)
                }
                ToolbarItem(placement: .primaryAction) {
                    Button { poppedOut = true } label: {
                        Label("Pop Out", systemImage: "arrow.up.forward.app")
                    }
                }
                ToolbarItem(placement: .primaryAction) { actions(title) }
            }
            .deckPresentation(isPresented: $presenting, slug: slug, artifacts: artifacts, editor: deck)
            .fullScreenCover(isPresented: popoutOnPad ? $poppedOut : .constant(false)) {
                ArtifactPopout(slug: slug, artifacts: artifacts, readOnly: screen.archived)
            }
            .sheet(isPresented: popoutOnPad ? .constant(false) : $poppedOut) {
                ArtifactPopout(slug: slug, artifacts: artifacts, readOnly: screen.archived)
                    .presentationSizing(.page)
                    .presentationDetents([.large])
            }
            #endif
            .task(id: slug) { await artifacts.load(slug) }
            // A new version drops the selection the old one reported: its quote may not be on the page any more.
            .onChange(of: artifacts.open?.version) { selection = nil }
            .onChange(of: artifacts.open?.kind) { _, kind in
                if kind == "page" { screen.clearDeckLooking(slug: slug) }
            }
    }

    private func presentDeck(_ on: Bool, _ notes: Bool) {
        guard on else { return }
        #if os(macOS)
        DeckPresentation.shared(instance: artifacts.instance, slug: slug, readOnly: screen.archived)
            .start(slide: deck.position?.slide, notes: notes)
        openWindow(id: ArtifactWindowRef.windowID, value: ArtifactWindowRef(instance: artifacts.instance, slug: slug, readOnly: screen.archived ? true : nil))
        deck.setMode(.edit)
        #else
        presenting = true
        #endif
    }
}

#if os(iOS)
/// The popout and its full-screen cover share the side panel's live artifact store. Download saves the page shown.
/// `embedded`: the same page where the chat shows (a pinned row, PinnedPage), in the detail's own stack: no stack or
/// Done of its own, and Pin in its bar.
struct ArtifactPopout: View {
    let slug: String
    let artifacts: ArtifactsStore
    let readOnly: Bool
    var embedded = false
    @Environment(\.dismiss) private var dismiss
    @Environment(InstancesStore.self) private var store
    @State private var renameTarget: PageRenameTarget?

    private var canRename: Bool { artifacts.list?.canRename == true && !readOnly }
    @State private var fullScreen = false
    @State private var presenting = false
    @State private var deck = DeckHost(pagePlaces: PagePlaces())
    @State private var fullScreenPage = DeckHost()
    @State private var saver = DocumentSaver()

    private var uxName: UXWord { embedded ? "artifact" : "artifact.popout" }

    var body: some View {
        Group {
            if embedded { content } else { NavigationStack { content } }
        }
        .uxScreen(uxName, visible: !fullScreen && !presenting)
        .confirmDeckExit(deck)
        .artifactPrintAlert(deck)
        .documentSaver(saver)
        .deckPresentation(isPresented: $presenting, slug: slug, artifacts: artifacts, editor: deck)
        .fullScreenCover(isPresented: $fullScreen) {
            NavigationStack {
                page(fullScreenPage, comments: false, covered: false).toolbar {
                    ToolbarItem(placement: .cancellationAction) {
                        Button { fullScreen = false } label: {
                            Label("Close full screen", systemImage: "arrow.down.right.and.arrow.up.left")
                        }
                    }
                    ToolbarItem(placement: .primaryAction) {
                        ArtifactPrintButton(deck: fullScreenPage, loaded: artifacts.open?.slug == slug)
                    }
                }
                .uxScreen("artifact.fullscreen")
                .artifactPrintAlert(fullScreenPage)
            }
        }
    }

    private var content: some View {
            page(deck, comments: true, covered: fullScreen || presenting).toolbar {
                if !embedded {
                    ToolbarItem(placement: .cancellationAction) {
                        Button("Done") { deck.leave { dismiss() } }
                    }
                } else {
                    ToolbarItem(placement: .primaryAction) {
                        ArtifactPinButton(slug: slug, title: ArtifactPageView.title(of: slug, in: artifacts),
                                          artifacts: artifacts)
                    }
                }
                ToolbarItem(placement: .primaryAction) {
                    Menu {
                        ArtifactBrowserButton(instance: artifacts.instance, slug: slug)
                        ArtifactPrintButton(deck: deck, loaded: artifacts.open?.slug == slug)
                        ArtifactDownloadMenu(slug: slug, artifacts: artifacts, deck: deck, saver: saver)
                        if artifacts.zoomPage(slug) != nil { PrintTextSizePicker() }
                        if canRename {
                            PageRenameButton {
                                renameTarget = PageRenameTarget(instance: artifacts.instance, slug: slug,
                                                                title: ArtifactPageView.title(of: slug, in: artifacts))
                            }
                        }
                        if let page = artifacts.zoomPage(slug) {
                            Divider()
                            ArtifactZoomButtons(page: page, factor: ArtifactZoom.shared.factor(page))
                        }
                    } label: {
                        Label("Artifact actions", systemImage: "ellipsis")
                    }
                }
                ToolbarItem(placement: .primaryAction) {
                    Button {
                        if artifacts.open?.kind == "deck" { presenting = true } else { fullScreen = true }
                    } label: {
                        Label("Full Screen", systemImage: "arrow.up.left.and.arrow.down.right")
                    }
                }
            }
            .promptPageRename($renameTarget) { target, title in
                guard canRename else { return }
                Task { _ = await artifacts.rename(target.slug, title: title, updating: store) }
            }
    }

    /// The page, and in the pop out (`comments`) its comment bar: a deck's objects or 💬 Comment on a page's selection.
    private func page(_ deck: DeckHost, comments: Bool, covered: Bool) -> some View {
        VStack(spacing: 0) {
            ArtifactPageView(slug: slug, artifacts: artifacts, commentOnSelection: comments, deck: deck, onDeckMessage: {
                deck.receive($0, present: { on, _ in presenting = on })
            }, readOnly: readOnly, covered: covered, beforeOpeningPageChat: {
                fullScreen = false
                if !embedded { dismiss() }
            })
            if comments || artifacts.open?.kind == "deck" {
                ArtifactComments(slug: slug, artifacts: artifacts, selection: nil, deck: deck, readOnly: readOnly)
            }
        }
            .navigationTitle(ArtifactPageView.title(of: slug, in: artifacts))
            .navigationBarTitleDisplayMode(.inline)
    }
}
#endif

/// The artifact's comment bar and threads, including navigation between slide objects and their threads.
struct ArtifactComments: View {
    let slug: String
    let artifacts: ArtifactsStore
    let selection: CommentAnchor?
    var deck: DeckHost? = nil
    /// An archived chat's artifact, or a window opened read only: its comments are read, never added to.
    var readOnly = false
    /// The thread a tab was opened for; the side panel's is the chat's own (`ChatScreenModel.openThread`).
    var openThread: Binding<String?>? = nil
    @Environment(ChatScreenModel.self) private var screen: ChatScreenModel?
    @State private var expanded = false
    @State private var preview = FilePreview()
    @State private var composing: CommentDraft?
    @State private var scrollTo: String?

    var body: some View {
        let page = artifacts.open.flatMap { $0.slug == slug ? $0 : nil }
        let threads = page?.threads ?? []
        let pending = page != nil ? artifacts.outbox.newThreads(target: slug, threads: threads) : []
        let hasComments = !threads.isEmpty || !pending.isEmpty
        let open = threads.filter { $0.state == "open" }.count
        VStack(spacing: 0) {
            Divider().overlay(Color.hairline)
            HStack(spacing: Design.Space.s12) {
                Button {
                    expanded.toggle()
                } label: {
                    HStack(spacing: Design.Space.s4) {
                        Image(systemName: expanded ? "chevron.down" : "chevron.up").font(.caption)
                        Image(systemName: "text.bubble")
                        if page == nil && artifacts.error == nil && artifacts.stale == nil {
                            Text("Loading comments…")
                        } else if !hasComments && page != nil && artifacts.stale == nil {
                            Text("No comments")
                        } else if threads.isEmpty {
                            Text("Comments")
                        } else {
                            Text(open == 1 ? String(localized: "1 open comment") : String(localized: "\(open) open comments"))
                        }
                    }
                    .foregroundStyle(hasComments ? Color.textPrimary : Color.textSecondary)
                }
                .buttonStyle(.plain)
                .disabled(!hasComments)
                .accessibilityHint(expanded ? "Hides the comments" : "Shows the comments")
                Spacer(minLength: 0)
                if screen?.archived != true && !readOnly {
                    if let selection {
                        HStack(spacing: Design.Space.s4) {
                            Button("Comment on selection") { composing = CommentDraft(artifactAnchor: selection) }
                                .compactPrimary()
                                .disabled(artifacts.open?.slug != slug)
                                .accessibilityHint("Comments on “\(selection.exact.prefix(80))”")
                            Button {
                                var draft = CommentDraft(artifactAnchor: selection)
                                draft.dictates = true
                                composing = draft
                            } label: {
                                Image(systemName: "mic")
                            }
                            .compactPrimary()
                            .disabled(artifacts.open?.slug != slug)
                            .accessibilityLabel("Dictate a comment")
                            .accessibilityHint("Comments on “\(selection.exact.prefix(80))”")
                            .help("Comment on the selection by dictating")
                        }
                    } else if deck?.position == nil {      // a deck comments on its slide from its own bar
                        HStack(spacing: Design.Space.s4) {
                            Button("Comment") { composing = CommentDraft(artifact: ()) }
                                .compactPrimary()
                                .disabled(artifacts.open?.slug != slug)
                            Button {
                                var draft = CommentDraft(artifact: ())
                                draft.dictates = true
                                composing = draft
                            } label: {
                                Image(systemName: "mic")
                            }
                            .compactPrimary()
                            .disabled(artifacts.open?.slug != slug)
                            .accessibilityLabel("Dictate a comment")
                            .help("Comment by dictating")
                        }
                    }
                }
            }
            .font(.subheadline)
            .padding(.horizontal, Design.Space.s12)
            .padding(.vertical, Design.Space.s8)
            if expanded && hasComments {
                ScrollViewReader { reader in
                    ScrollView {
                        VStack(spacing: Design.Space.s12) {
                            ForEach(pending) { OutgoingCommentView(item: $0, outbox: artifacts.outbox) }
                            ForEach(threads) { thread in
                                CommentThreadView(thread: thread, docs: artifacts,
                                                  reply: { composing = CommentDraft(thread: thread.id) },
                                                  dictateReply: {
                                                      var draft = CommentDraft(thread: thread.id)
                                                      draft.dictates = true
                                                      composing = draft
                                                  },
                                                  edit: { post in composing = CommentDraft(editing: post) },
                                                  quoteHeading: thread.anchor.flatMap(quoteHeading),
                                                  showAnchor: page.flatMap { jumpAction(thread, on: $0) })
                                    .id(thread.id)
                            }
                        }
                        .padding(Design.Space.s12)
                    }
                    .onChange(of: scrollTo, initial: true) {
                        if let scrollTo {
                            reader.scrollTo(scrollTo, anchor: .top)
                            self.scrollTo = nil
                        }
                    }
                }
                .uxScreen("comments")
                .frame(maxHeight: 320)
            }
        }
        .background(Color.elevated)
        .environment(preview)
        .filePreview(preview)
        .sheet(item: $composing) { draft in
            CommentComposer(draft: draft, docs: artifacts, target: slug)
        }
        .onChange(of: pending.map(\.pid)) { old, new in
            if new.contains(where: { !old.contains($0) }) { expanded = true }
        }
        .onChange(of: expanded) { _, shown in
            if shown { deck?.pagePlaces?.commentsExpanded() }
        }
        .onChange(of: deck?.comment) {
            guard let deck, let anchor = deck.comment else { return }
            let dictates = deck.commentDictates
            deck.commentDictates = false
            deck.comment = nil
            guard screen?.archived != true, !readOnly else { return }
            var draft = CommentDraft(artifactAnchor: anchor)
            draft.dictates = dictates
            draft.quoteHeading = quoteHeading(anchor)
            composing = draft
        }
        .onChange(of: deck?.thread) {
            if let id = deck?.thread, threads.contains(where: { $0.id == id }) {
                expanded = true
                scrollTo = id
            }
            deck?.thread = nil
        }
        // A chip ("answered c7") opened this artifact for one of its threads.
        .onChange(of: ThreadFocus(ids: threads.map(\.id), thread: openThread?.wrappedValue), initial: true) { _, now in
            if let thread = now.thread ?? screen?.openThread, now.ids.contains(thread) {
                expanded = true
                scrollTo = thread
                if let anchor = threads.first(where: { $0.id == thread })?.anchor {        // and the page on what it is about
                    if let slide = anchor.slide {
                        deck?.jump = DeckJump(slide: slide, el: anchor.el)
                    } else if let page, page.kind == "page", anchor.isPageText {
                        deck?.pagePlaces?.reveal(thread, slug: page.slug, version: page.version)
                    }
                }
                if now.thread != nil { openThread?.wrappedValue = nil } else { screen?.openThread = nil }
            }
        }
    }

    private struct ThreadFocus: Equatable {
        let ids: [String]
        let thread: String?
    }

    private func quoteHeading(_ anchor: CommentAnchor) -> String? {
        guard let slide = anchor.slide else { return nil }
        let position = deck?.position.flatMap { $0.slide == slide ? $0 : nil }
        let index = artifacts.deckState?.order.firstIndex(of: slide).map { $0 + 1 } ?? position?.index
        let slideLabel = index.map { String(localized: "Slide \($0)", table: "Deck") }
            ?? String(localized: "Slide \(slide)", table: "Deck")
        let label = slide.split(whereSeparator: { $0 == "-" || $0 == "_" }).joined(separator: " ")
        let slideTitle = label.prefix(1).uppercased() + label.dropFirst()
        let title = position.flatMap { $0.slideTitle.isEmpty ? nil : $0.slideTitle } ?? slideTitle
        let kind: String? = switch anchor.kind {
        case "slide": String(localized: "slide", table: "Deck")
        case "text": String(localized: "text", table: "Deck")
        case "image": String(localized: "image", table: "Deck")
        case "table": String(localized: "table", table: "Deck")
        case "chart": String(localized: "chart", table: "Deck")
        case "drawing": String(localized: "drawing", table: "Deck")
        case "group": String(localized: "group", table: "Deck")
        default: nil
        }
        return [slideLabel, title, kind].compactMap { $0 }.joined(separator: " · ")
    }

    private func jumpAction(_ thread: CommentThread, on page: ArtifactPage) -> (() -> Void)? {
        guard let anchor = thread.anchor, let deck else { return nil }
        if page.kind == "page", anchor.isPageText {
            guard thread.state == "open", case .found = thread.place, let places = deck.pagePlaces else { return nil }
            let slug = page.slug, version = page.version
            return { places.reveal(thread.id, slug: slug, version: version) }
        }
        guard let slide = anchor.slide else { return nil }
        return { deck.jump = DeckJump(slide: slide, el: anchor.el) }
    }
}

extension ArtifactsStore {
    /// What the zoom commands act on: the open page, never a deck.
    func zoomPage(_ slug: String) -> ArtifactZoom.Page? {
        open?.slug == slug && open?.kind != "deck" ? .init(instance: instance, slug: slug) : nil
    }
}

/// One artifact's page: what is wrong with it or out of date, then the page in its sandboxed web view
/// (ArtifactWebView), with every link it follows confirmed first. The panel, the iPhone/iPad full-screen cover and the
/// Mac's full-screen window (ArtifactWindow) all show it this way; the caller loads `slug` into `artifacts`.
struct ArtifactPageView: View {
    let slug: String
    let artifacts: ArtifactsStore
    /// Told what is selected in the page (nil: nothing), for a comment on it; nil where comments are not offered. The
    /// bar's Comment on selection stays beside the floating one: it still reaches a selection scrolled out of sight.
    var onSelection: ((CommentAnchor?) -> Void)? = nil
    /// 💬 Comment floats under a selection in an HTML page; a tap hands its anchor to `deck.comment`, which the
    /// artifact's comment bar (ArtifactComments) beside this page opens the composer for.
    var commentOnSelection = false
    var deck: DeckHost? = nil
    var deckJump: DeckJump? = nil
    var onDeckMessage: ((DeckMessage) -> Void)? = nil
    var presenting = false
    var readOnly = false
    var covered = false
    var beforeOpeningPageChat: (() -> Void)? = nil
    @Environment(InstancesStore.self) private var instances: InstancesStore?
    @Environment(\.pageCovered) private var pageCovered
    @Environment(\.pageChrome) private var pageChrome
    #if os(iOS)
    @Environment(AppModel.self) private var appModel: AppModel?
    #endif
    @State private var pageDraft: PageMessageDraft?
    @State private var pendingPageChange: PageChange?
    @State private var pageChange: PageChange?
    @State private var sentPageMessage: PageMessageResponse?

    private struct PageChange {
        let editedText: String?
        var wordsMissing = false
    }
    @State private var versionsSupported = false
    @State private var googleSupported = false
    @State private var showingHistory = false
    @State private var deckSaver = DocumentSaver()
    @State private var googleBusy = false
    @State private var googleAccounts: [DeckGoogleAccount] = []
    @State private var googleFile: DeckExport?
    @State private var googleURL: URL?
    @State private var rules: WKContentRuleList?
    @State private var rulesFailed = false
    @State private var link: URL?
    @State private var selected: PageSelection?
    @State private var find = PageFind()
    private var style = ReadingStyle()
    #if os(iOS)
    @Environment(\.dynamicTypeSize) private var typeSize
    #endif
    @Environment(\.openURL) private var openURL
    @Environment(\.scenePhase) private var scenePhase

    static func title(of slug: String, in artifacts: ArtifactsStore) -> String {
        artifacts.open.flatMap { $0.slug == slug ? $0.title : nil }
            ?? artifacts.list?.artifacts.first { $0.slug == slug }?.title ?? slug
    }

    /// Whether 💬 Comment floats under a selection here: an HTML page (a deck comments on its own objects), shown to
    /// work on, not presented or read only.
    private var floatsComment: Bool {
        commentOnSelection && !readOnly && !presenting && deck != nil
    }

    private func placeContext(for page: ArtifactPage) -> (bridge: any ArtifactPagePlaces, store: ArtifactsStore)? {
        guard page.kind == "page", commentOnSelection, !presenting, !covered,
              let bridge = deck?.pagePlaces else { return nil }
        return (bridge, artifacts)
    }

    /// The page reports a selection a quarter second after it settles, so a quick tap waits briefly for it.
    private func commentOnSelected(dictate: Bool) {
        Task { @MainActor in
            for _ in 0..<10 where selected == nil { try? await Task.sleep(for: .milliseconds(60)) }
            if let deck, let anchor = selected?.anchor {
                deck.commentDictates = dictate
                deck.comment = anchor
            }
        }
    }

    /// The page's selection reports, when anyone takes them (a web view registers its handler only then).
    private var selectionHandler: ((PageSelection?) -> Void)? {
        guard onSelection != nil || floatsComment else { return nil }
        return { selection in
            selected = selection
            onSelection?(selection?.anchor)
        }
    }

    private var uxName: UXWord {
        #if os(macOS)
        if deck?.mode == .presenter { return "deck.notes" }
        #endif
        return "deck"
    }

    private var allowsProposals: Bool { !readOnly && !presenting }
    private var visibleForProposals: Bool { !covered && !pageCovered && pageChrome != .hidden }

    private func offerPageMessage(_ proposal: ArtifactProposal, page: ArtifactPage) {
        guard allowsProposals, visibleForProposals, pageDraft == nil,
              artifacts.open?.slug == page.slug, artifacts.open?.version == page.version else {
            proposal.finish(sent: false)
            return
        }
        let draft = PageMessageDraft(proposal: proposal, page: page)
        proposal.onInvalidated = { [weak draft] in
            if let draft { closePageMessage(draft, changed: true) }
        }
        pageDraft = draft
    }

    private func readPageRevision(_ draft: PageMessageDraft) async {
        draft.stateError = nil
        for write in draft.proposal.writes { await write.value }
        guard !Task.isCancelled, draft.proposal.isPending else { return }
        do {
            let state = try await artifacts.artifactState(slug: draft.slug)
            guard !Task.isCancelled, draft.proposal.isPending else { return }
            guard let rev = state.rev else {
                draft.stateError = String(localized: "Update SHAFT on the Mac that runs it to send a message from a page.", table: "PageMessage")
                return
            }
            draft.rev = rev
        } catch {
            if !Task.isCancelled { draft.stateError = APIError.from(error)?.message }
            return
        }
        // Another device or the instance can change what the page keeps while he reads.
        while (try? await Task.sleep(for: .seconds(4))) != nil, draft.proposal.isPending {
            guard !draft.sending, let now = try? await artifacts.artifactState(slug: draft.slug).rev else { continue }
            if now != draft.rev, !draft.sending {
                closePageMessage(draft, changed: true)
                return
            }
        }
    }

    private func closePageMessage(_ draft: PageMessageDraft, changed: Bool = false) {
        guard pageDraft === draft, !draft.sending else { return }
        if changed, draft.closing { return }
        draft.finishing = false
        draft.dictation.putBackHeld()
        draft.proposal.finish(sent: false)
        guard changed, draft.dictation.hasPendingAudio else {
            if changed { pendingPageChange = PageChange(editedText: draft.edited ? draft.text : nil) }
            pageDraft = nil
            return
        }
        // He is dictating: what he said last goes into the text he can copy.
        draft.dictation.hold(Bindable(draft).text)
        draft.closing = true
        Task {
            let finished = await draft.dictation.finishForSend(timeout: .seconds(4))
            guard pageDraft === draft else { return }           // closed by him meanwhile
            draft.dictation.dismissProblem()                    // the alert below says it
            pendingPageChange = PageChange(editedText: draft.edited ? draft.text : nil,
                                           wordsMissing: !finished || !draft.dictation.wroteWords)
            pageDraft = nil
        }
    }

    private func pageDidChange() {
        sentPageMessage = nil
        if let pageDraft { closePageMessage(pageDraft, changed: true) }
    }

    private func sendPageMessage(_ text: String, from draft: PageMessageDraft) {
        guard draft.proposal.isPending, let rev = draft.rev, draft.ready, !draft.sending else { return }
        guard artifacts.open?.slug == draft.slug, artifacts.open?.version == draft.version else {
            closePageMessage(draft, changed: true)
            return
        }
        draft.sending = true
        draft.sendError = nil
        let edited = draft.edited
        Task {
            do {
                let sent = try await artifacts.sendPageMessage(slug: draft.slug, version: draft.version, rev: rev,
                                                               text: text, edited: edited, mid: draft.id)
                draft.proposal.finish(sent: true)
                pageDraft = nil
                sentPageMessage = sent
            } catch {
                draft.sending = false
                let failure = APIError.from(error)
                if draft.proposal.closedWhileSending || failure?.status == 409 && failure?.code == "stale" {
                    draft.proposal.finish(sent: false)
                    closePageMessage(draft, changed: true)
                } else {
                    draft.sendError = failure?.message
                }
            }
        }
    }

    private func pageChatOpener(_ cid: String) -> (() -> Void)? {
        let instance = artifacts.instance
        #if os(macOS)
        guard let main = LinkWindows.main else { return nil }
        return {
            Task {
                await instances?.refreshThreads(instance)
                main.openInTab(ChatSelection(instance, .thread(cid)))
                main.bringForward()
            }
        }
        #else
        guard let appModel else { return nil }
        return {
            Task {
                await instances?.refreshThreads(instance)
                beforeOpeningPageChat?()
                appModel.openChat = ChatTarget(instance: instance, cid: cid)
            }
        }
        #endif
    }

    var body: some View {
        let page = artifacts.open.flatMap { $0.slug == slug ? $0 : nil }
        VStack(spacing: 0) {
            if !presenting, let error = artifacts.error {
                VStack(spacing: Design.Space.s8) {
                    Text(error.message).foregroundStyle(Color.danger)
                    Button("Try again") { Task { await artifacts.load(slug) } }
                }
                .padding()
            }
            if !presenting, let stale = artifacts.stale {
                LoadWarnings(stale) { await artifacts.load(slug) }
                    .padding(Design.Space.s12)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            if !presenting, let page, !page.problems.isEmpty {
                VStack(alignment: .leading, spacing: Design.Space.s4) {
                    ForEach(Array(page.problems.enumerated()), id: \.offset) { _, problem in
                        Label(problem, systemImage: "exclamationmark.triangle")
                    }
                }
                .font(.footnote)
                .foregroundStyle(Color.warning)
                .padding(Design.Space.s12)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Color.warning.opacity(0.12))
            }
            if rulesFailed {
                Text("This artifact could not be opened: the filter that keeps it off the network could not be set up. Close it and open it again.")
                    .foregroundStyle(Color.danger)
                    .padding()
            } else if let page, let rules {
                ArtifactWebView(page: page, rules: rules, openLink: { link = $0 }, onSelection: selectionHandler,
                                stateStore: { [artifacts, slug = page.slug] request in
                                    if request.op == "get" {
                                        return try await artifacts.artifactState(slug: slug).json
                                    }
                                    guard let key = request.key else { throw APIError.badLink("Missing state key.") }
                                    return try await artifacts.setArtifactState(slug: slug, op: request.op, key: key,
                                                                                json: request.op == "set" ? request.json : nil).json
                                },
                                onProposal: allowsProposals ? { offerPageMessage($0, page: page) } : nil,
                                acceptsProposals: visibleForProposals,
                                onComment: floatsComment ? { commentOnSelected(dictate: false) } : nil,
                                onDictateComment: floatsComment ? { commentOnSelected(dictate: true) } : nil,
                                zoom: zoom,
                                deckHost: deck,
                                deckState: artifacts.deckState, deckHTMLVersion: artifacts.deckHTMLVersion,
                                deckMode: deck?.mode ?? .edit, deckModeRevision: deck?.modeRevision,
                                deckJump: presenting ? deckJump : deck?.jump, onDeckMessage: handleDeckMessage,
                                deckCapabilities: DeckCapabilities(edit: canEdit, history: canEdit,
                                                                  google: googleSupported && !presenting),
                                saveDeckEdit: { try await artifacts.editDeck(slug: slug, edit: $0) },
                                deckFile: saveDeckFile, deckFailure: { deckSaver.problem = $0 },
                                fetchDeckImage: { try await artifacts.deckImage(slug: slug, path: $0) },
                                onDownload: { deckSaver.save($0, name: $1) },
                                find: presenting ? nil : find,
                                places: placeContext(for: page))
                    .id("\(artifacts.instance)\n\(page.slug)\n\(page.kind)\n\(allowsProposals)")
                    .pageFind(presenting ? nil : find)
                    // Another artifact, or a new version of this one, is another page: its find starts closed.
                    .onChange(of: page.slug) { find.close() }
                    .onChange(of: page.version) { find.close() }
                    .onChange(of: presenting) { find.close() }
                    .selectionCommentButton(at: floatsComment ? selected?.end : nil,
                                            action: { commentOnSelected(dictate: false) },
                                            dictate: { commentOnSelected(dictate: true) })
                    // A new version is a new page: the old selection's quote may not be on it any more.
                    .onChange(of: page.version) { selected = nil }
            } else if artifacts.error == nil {
                ProgressView()
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(presenting ? Color.black : Color.elevated)
        #if os(macOS)
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.willResignActiveNotification)) { _ in
            flushInBackground()
        }
        #else
        .onChange(of: scenePhase) { _, phase in
            if phase == .background { flushInBackground() }
        }
        #endif
        .confirmationDialog("Open this link in the browser?", isPresented: Binding(
            get: { link != nil }, set: { if !$0 { link = nil } }), titleVisibility: .visible, presenting: link) { url in
            Button("Open \(url.host() ?? "link")") { openURL(url) }
            Button("Cancel", role: .cancel) {}
        } message: { url in
            Text(url.absoluteString)
        }
        .uxScreen(uxName, visible: presenting)
        .documentSaver(deckSaver)
        .overlay(alignment: .bottom) {
            if let sentPageMessage {
                HStack(spacing: Design.Space.s12) {
                    Text("Sent. \(artifacts.instance) answers in “\(sentPageMessage.title)”.", tableName: "PageMessage")
                    if let open = pageChatOpener(sentPageMessage.chat) { Button("Open", action: open) }
                }
                .font(.footnote)
                .padding(Design.Space.s12)
                .background(.regularMaterial, in: .rect(cornerRadius: Design.Radius.card))
                .padding(Design.Space.s8)
                .task(id: sentPageMessage) {
                    do { try await Task.sleep(for: .seconds(5)) }
                    catch { return }
                    self.sentPageMessage = nil
                }
            }
            if googleBusy {
                ProgressView {
                    Text("Exporting to Google Slides…", tableName: "Deck")
                }
                .padding()
                .background(.regularMaterial, in: .rect(cornerRadius: Design.Radius.card))
                .padding()
            }
        }
        .onChange(of: artifacts.open?.slug) { pageDidChange() }
        .onChange(of: page?.version) { pageDidChange() }
        .onChange(of: visibleForProposals && allowsProposals) { _, visible in
            if !visible, let pageDraft { closePageMessage(pageDraft) }
        }
        .onDisappear {
            if let pageDraft { closePageMessage(pageDraft) }
        }
        .sheet(item: $pageDraft, onDismiss: {
            pageChange = pendingPageChange
            pendingPageChange = nil
        }) { draft in
            PageMessageSheet(draft: draft, instance: artifacts.instance, readState: { await readPageRevision(draft) },
                             cancel: { closePageMessage(draft) }, send: { sendPageMessage($0, from: draft) })
                .onDisappear { draft.proposal.close() }
        }
        .alert(String(localized: "The page changed, so its message was not sent. Press its button again.", table: "PageMessage"),
               isPresented: Binding(get: { pageChange != nil }, set: { if !$0 { pageChange = nil } }),
               presenting: pageChange) { change in
            if let text = change.editedText {
                Button(String(localized: "Copy My Text", table: "PageMessage")) { Clipboard.copy(text) }
            }
            Button("Done", role: .cancel) {}
        } message: { change in
            if change.wordsMissing { Text("The last words you dictated may be missing.", tableName: "PageMessage") }
        }
        .sheet(isPresented: $showingHistory) {
            if let page, let rules {
                DeckHistory(page: page, rules: rules, artifacts: artifacts, initialSlide: deck?.position?.slide,
                            writable: canEdit)
            }
        }
        .confirmationDialog(Text("Choose a Google account", tableName: "Deck"), isPresented: Binding(
            get: { googleFile != nil }, set: { if !$0 { googleFile = nil } }), titleVisibility: .visible,
                            presenting: googleFile) { file in
            ForEach(googleAccounts) { account in
                Button(account.email.isEmpty ? account.alias : "\(account.email) (\(account.alias))") {
                    googleFile = nil
                    exportToGoogle(file, account: account)
                }
            }
        } message: { _ in
            EmptyView()
        }
        .alert(Text("Presentation created", tableName: "Deck"), isPresented: Binding(
            get: { googleURL != nil }, set: { if !$0 { googleURL = nil } }), presenting: googleURL) { url in
            Button(String(localized: "Open in browser", table: "Deck")) { openURL(url) }
            Button(String(localized: "Done", table: "Deck"), role: .cancel) {}
        } message: { url in
            Text(url.absoluteString)
        }
        .task(id: page?.kind == "deck" && !readOnly && !presenting) {
            guard page?.kind == "deck", !readOnly, !presenting, !versionsSupported else { return }
            versionsSupported = await supportsHistory()
        }
        .task(id: page?.kind == "deck" && !presenting) {
            guard page?.kind == "deck", !presenting, !googleSupported else { return }
            googleSupported = await supportsGoogle()
        }
        .task {
            rules = try? await ArtifactWebView.compileRules()
            rulesFailed = rules == nil
        }
        .marksPageRead(instance: artifacts.instance, page: .artifact(slug: slug), version: page?.version,
                       covered: covered || showingHistory)
    }

    /// The text size of messages and documents, times the page's own zoom.
    private var zoom: CGFloat {
        #if os(iOS)
        let reading = style.size.readingScale(inherited: typeSize)
        #else
        let reading = style.size.scale
        #endif
        return ArtifactZoom.pageZoom(reading: reading,
                                     factor: ArtifactZoom.shared.factor(.init(instance: artifacts.instance, slug: slug)))
    }

    private var canEdit: Bool { versionsSupported && !readOnly && !presenting }

    private func flushInBackground() {
        guard let bridge = deck?.bridge else { return }
        #if os(iOS)
        let background = BackgroundTask(name: "Save deck")
        #endif
        Task {
            _ = await bridge.flushEdits()
            #if os(iOS)
            background.end()
            #endif
        }
    }

    private func supportsHistory() async -> Bool {
        do {
            _ = try await artifacts.deckVersions(slug: slug)
            return true
        } catch { return false }
    }

    private func supportsGoogle() async -> Bool {
        do {
            _ = try await artifacts.deckGoogleAccounts()
            return true
        } catch { return false }
    }

    private func handleDeckMessage(_ message: DeckMessage) {
        if case .history = message, canEdit { showingHistory = true }
        onDeckMessage?(message)
    }

    private func saveDeckFile(_ file: DeckExport) {
        if !file.google {
            deckSaver.save(file.data, name: file.name)
            return
        }
        guard !googleBusy, googleFile == nil else { return }
        googleBusy = true
        Task {
            defer { googleBusy = false }
            do {
                googleAccounts = try await artifacts.deckGoogleAccounts()
                switch googleAccounts.count {
                case 0:
                    deckSaver.problem = String(localized: "Connect a Google account in Access to export.", table: "Deck")
                case 1:
                    try await upload(file, account: googleAccounts[0])
                default:
                    googleFile = file
                }
            } catch {
                reportGoogle(error)
            }
        }
    }

    private func exportToGoogle(_ file: DeckExport, account: DeckGoogleAccount) {
        googleBusy = true
        Task {
            defer { googleBusy = false }
            do { try await upload(file, account: account) }
            catch { reportGoogle(error) }
        }
    }

    private func upload(_ file: DeckExport, account: DeckGoogleAccount) async throws {
        if !account.ready, !account.why.isEmpty {
            deckSaver.show(account.why, fix: account.fix)
            return
        }
        let title = artifacts.deckState?.title ?? (file.name as NSString).deletingPathExtension
        let url = try await artifacts.exportDeckToGoogle(slug: slug, account: account.alias, title: title, data: file.data)
        if url.scheme == "https", url.host() == "docs.google.com" {
            googleURL = url
        } else {
            deckSaver.problem = String(localized: "Google Slides returned an invalid link.", table: "Deck")
        }
    }

    private func reportGoogle(_ error: any Error) {
        if case .server(_, let refusal)? = error as? APIError { deckSaver.show(refusal.message, fix: refusal.fix) }
        else { deckSaver.problem = APIError.from(error)?.message }
    }

}
