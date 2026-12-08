import SHAFTKit
import SwiftUI
import WebKit

/// The instance's artifacts in the side panel: the list, then one artifact with its comments. The panel owns the store.
/// The chat screen records which artifact is open so it can reopen when the Artifacts segment comes back.
struct ArtifactsPanel: View {
    let artifacts: ArtifactsStore
    @Environment(ChatScreenModel.self) private var screen
    @Environment(InstancesStore.self) private var store
    @State private var path: [String] = []
    @State private var seen = ArtifactsSeen.shared

    var body: some View {
        NavigationStack(path: $path) {
            List(artifacts.list?.artifacts ?? []) { entry in
                NavigationLink(value: entry.slug) {
                    ArtifactRow(entry: entry, changed: seen.changed(screen.instance, entry),
                                pinned: store.isPinned(screen.instance, slug: entry.slug))
                }
                .listRowBackground(Color.clear)
                .listRowSeparatorTint(Color.hairline)
                .contextMenu {
                    if store.pinsSupported { PinButton(instance: screen.instance, entry: entry) }
                }
                #if os(iOS)
                .swipeActions(edge: .leading, allowsFullSwipe: true) {
                    if store.pinsSupported { PinButton(instance: screen.instance, entry: entry).tint(Color.brand) }
                }
                #endif
            }
            .listStyle(.plain)
            .scrollContentBackground(.hidden)
            .background(Color.elevated)
            .overlay {
                if let error = artifacts.error, path.isEmpty, artifacts.list == nil {
                    Text(error.message).foregroundStyle(Color.danger).padding()
                } else if artifacts.list?.artifacts.isEmpty == true {
                    ContentUnavailableView {
                        Label("No artifacts yet.", systemImage: "chart.bar.xaxis")
                    } description: {
                        Text("Ask the instance for a dashboard or a page it keeps up to date: it shows here, and stays current as the instance updates it.")
                    }
                } else if artifacts.list == nil {
                    ProgressView()
                }
            }
            .refreshable { await artifacts.refresh() }
            .navigationTitle("Artifacts")
            .navigationDestination(for: String.self) { slug in
                ArtifactDetail(slug: slug, artifacts: artifacts)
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
            if path.isEmpty { artifacts.close() }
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
    /// Changed since this device last showed it (ArtifactsSeen).
    var changed = false
    /// Pinned to the sidebar (§10.9).
    var pinned = false
    @ScaledMetric(relativeTo: .body) private var iconWidth = Design.Space.s24
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        let large = typeSize.isAccessibilitySize
        HStack(alignment: large ? .firstTextBaseline : .center, spacing: Design.Space.s12) {
            Image(systemName: "chart.bar.doc.horizontal")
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
                Text("\(Stamp.short(entry.mtime)) · \(DocsTree.size(entry.bytes))")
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

private struct ArtifactDetail: View {
    let slug: String
    let artifacts: ArtifactsStore
    @Environment(\.dismiss) private var dismiss
    #if os(macOS)
    @Environment(\.openWindow) private var openWindow
    @State private var pageWidth: CGFloat = 0
    #else
    @State private var poppedOut = false
    #endif

    @Environment(ChatScreenModel.self) private var screen
    @Environment(InstancesStore.self) private var store
    /// What is selected in the page now (its script reports it): Comment on the selection.
    @State private var selection: CommentAnchor?

    /// Pin or unpin the artifact shown (§10.9), once the server says it keeps pins.
    @ViewBuilder
    private func pinControl(_ title: String) -> some View {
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

    var body: some View {
        let title = ArtifactPageView.title(of: slug, in: artifacts)
        VStack(spacing: 0) {
            ArtifactPageView(slug: slug, artifacts: artifacts, onSelection: { selection = $0 })
            ArtifactComments(slug: slug, artifacts: artifacts, selection: selection)
        }
            .navigationTitle(title)
            #if os(macOS)
            .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { pageWidth = $0 }
            .toolbar {
                InspectorHeader(title: title, width: pageWidth, buttons: store.pinsSupported ? 2 : 1, menus: 0,
                                symbol: "chevron.left", label: "Back", action: { dismiss() }) {
                    pinControl(title)
                    Button {
                        openWindow(id: ArtifactWindowRef.windowID,
                                   value: ArtifactWindowRef(instance: artifacts.instance, slug: slug))
                    } label: { Image(systemName: "macwindow.badge.plus") }
                        .accessibilityLabel("Open in New Window")
                        .help("Open in New Window")
                }
            }
            .inspectorPage()
            #else
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .primaryAction) {
                    pinControl(title)
                }
                ToolbarItem(placement: .primaryAction) {
                    Button { poppedOut = true } label: {
                        Label("Pop Out", systemImage: "arrow.up.forward.app")
                    }
                }
            }
            .sheet(isPresented: $poppedOut) {
                ArtifactPopout(slug: slug, artifacts: artifacts)
                    .presentationSizing(.page)
                    .presentationDetents([.large])
            }
            #endif
            .task(id: slug) { await artifacts.load(slug) }
            // Shown at this version: no longer "changed" on this device (ArtifactsSeen). A new version drops the
            // selection the old one reported: its quote may not be on the page any more.
            .onChange(of: artifacts.open?.version) { selection = nil }
            .onChange(of: artifacts.open?.version, initial: true) {
                if let page = artifacts.open, page.slug == slug {
                    ArtifactsSeen.shared.mark(screen.instance, slug: slug, version: page.version)
                }
            }
    }
}

#if os(iOS)
/// The popout and its full-screen cover share the side panel's live artifact store. Download saves the page shown.
private struct ArtifactPopout: View {
    let slug: String
    let artifacts: ArtifactsStore
    @Environment(\.dismiss) private var dismiss
    @State private var fullScreen = false
    @State private var saver = DocumentSaver()

    var body: some View {
        NavigationStack {
            page.toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Done") { dismiss() }
                }
                ToolbarItem(placement: .primaryAction) {
                    ArtifactDownloadButton(slug: slug, artifacts: artifacts, saver: saver)
                }
                ToolbarItem(placement: .primaryAction) {
                    Button { fullScreen = true } label: {
                        Label("Full Screen", systemImage: "arrow.up.left.and.arrow.down.right")
                    }
                }
            }
        }
        .documentSaver(saver)
        .fullScreenCover(isPresented: $fullScreen) {
            NavigationStack {
                page.toolbar {
                    ToolbarItem(placement: .cancellationAction) {
                        Button { fullScreen = false } label: {
                            Label("Close full screen", systemImage: "arrow.down.right.and.arrow.up.left")
                        }
                    }
                }
            }
        }
    }

    private var page: some View {
        ArtifactPageView(slug: slug, artifacts: artifacts)
            .navigationTitle(ArtifactPageView.title(of: slug, in: artifacts))
            .navigationBarTitleDisplayMode(.inline)
    }
}
#endif

/// An artifact's comments, under its page: a bar with how many are open and Comment, which opens into its threads.
/// A comment is on the whole artifact (its page runs sandboxed: no selection to anchor to); it reaches the instance as
/// a document's comment does and is answered under "### cN" (doc_comments).
private struct ArtifactComments: View {
    let slug: String
    let artifacts: ArtifactsStore
    let selection: CommentAnchor?
    @Environment(ChatScreenModel.self) private var screen
    @State private var expanded = false
    @State private var composing: CommentDraft?

    var body: some View {
        let threads = artifacts.open.flatMap { $0.slug == slug ? $0.threads : nil } ?? []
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
                        Text(threads.isEmpty ? String(localized: "No comments")
                             : open == 1 ? String(localized: "1 open comment")
                             : String(localized: "\(open) open comments"))
                    }
                    .foregroundStyle(threads.isEmpty ? Color.textSecondary : Color.textPrimary)
                }
                .buttonStyle(.plain)
                .disabled(threads.isEmpty)
                .accessibilityHint(expanded ? "Hides the comments" : "Shows the comments")
                Spacer(minLength: 0)
                if !screen.archived {
                    if let selection {
                        Button("Comment on selection") { composing = CommentDraft(artifactAnchor: selection) }
                            .compactPrimary()
                            .disabled(artifacts.open?.slug != slug)
                            .accessibilityHint("Comments on “\(selection.exact.prefix(80))”")
                    } else {
                        Button("Comment") { composing = CommentDraft(artifact: ()) }
                            .compactPrimary()
                            .disabled(artifacts.open?.slug != slug)
                    }
                }
            }
            .font(.subheadline)
            .padding(.horizontal, Design.Space.s12)
            .padding(.vertical, Design.Space.s8)
            if expanded && !threads.isEmpty {
                ScrollView {
                    VStack(spacing: Design.Space.s12) {
                        ForEach(threads) { thread in
                            CommentThreadView(thread: thread, rendered: "", docs: artifacts,
                                              reply: { composing = CommentDraft(thread: thread.id) },
                                              edit: { post in composing = CommentDraft(editing: post) })
                        }
                    }
                    .padding(Design.Space.s12)
                }
                .frame(maxHeight: 320)
            }
        }
        .background(Color.elevated)
        .sheet(item: $composing) { draft in
            CommentComposer(draft: draft, docs: artifacts).environment(screen)
        }
        // A chip ("answered c7") opened this artifact for one of its threads: show them
        .onChange(of: threads.map(\.id), initial: true) { _, ids in
            if let thread = screen.openThread, ids.contains(thread) {
                expanded = true
                screen.openThread = nil
            }
        }
    }
}

/// One artifact's page: what is wrong with it or out of date, then the page in its sandboxed web view
/// (ArtifactWebView), with every link it follows confirmed first. The panel, the iPhone/iPad full-screen cover and the
/// Mac's full-screen window (ArtifactWindow) all show it this way; the caller loads `slug` into `artifacts`.
struct ArtifactPageView: View {
    let slug: String
    let artifacts: ArtifactsStore
    /// Told what is selected in the page (nil: nothing), for a comment on it; nil where comments are not offered.
    var onSelection: ((CommentAnchor?) -> Void)? = nil
    @State private var rules: WKContentRuleList?
    @State private var rulesFailed = false
    @State private var link: URL?
    @Environment(\.openURL) private var openURL

    static func title(of slug: String, in artifacts: ArtifactsStore) -> String {
        artifacts.open.flatMap { $0.slug == slug ? $0.title : nil }
            ?? artifacts.list?.artifacts.first { $0.slug == slug }?.title ?? slug
    }

    var body: some View {
        let page = artifacts.open.flatMap { $0.slug == slug ? $0 : nil }
        VStack(spacing: 0) {
            if let error = artifacts.error {
                VStack(spacing: Design.Space.s8) {
                    Text(error.message).foregroundStyle(Color.danger)
                    Button("Try again") { Task { await artifacts.load(slug) } }
                }
                .padding()
            }
            if let stale = artifacts.stale {
                Label(stale, systemImage: "exclamationmark.triangle")
                    .font(.footnote)
                    .foregroundStyle(Color.warning)
                    .padding(Design.Space.s12)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            if let page, !page.problems.isEmpty {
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
                ArtifactWebView(page: page, rules: rules, openLink: { link = $0 }, onSelection: onSelection)
            } else if artifacts.error == nil {
                ProgressView()
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Color.elevated)
        .confirmationDialog("Open this link in the browser?", isPresented: Binding(
            get: { link != nil }, set: { if !$0 { link = nil } }), titleVisibility: .visible, presenting: link) { url in
            Button("Open \(url.host() ?? "link")") { openURL(url) }
            Button("Cancel", role: .cancel) {}
        } message: { url in
            Text(url.absoluteString)
        }
        .task {
            rules = try? await ArtifactWebView.compileRules()
            rulesFailed = rules == nil
        }
    }
}
