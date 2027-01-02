import SHAFTKit
import SwiftUI
#if os(iOS)
import MarkdownUI
#endif

enum ArchiveRoute: Hashable {
    case topic(String), folder(String), other, all, working, trash, sections
    case document(String), citation(String), file(SidebarPin)
}

typealias ArchiveFilePage = (_ pin: SidebarPin, _ open: @escaping (SidebarPin) -> Void, _ close: @escaping () -> Void) -> AnyView

struct ArchivePages {
    let follow: (ArchiveRoute) -> Void
    let back: (() -> Void)?
    let backTitle: String
    let close: (() -> Void)?
    let search: () -> Void
}

extension EnvironmentValues {
    @Entry var archivePages: ArchivePages? = nil
    @Entry var archiveVisible = true
}

struct ArchiveVisibility: ViewModifier {
    let visible: Bool

    func body(content: Content) -> some View {
        content
            .opacity(visible ? 1 : 0)
            .allowsHitTesting(visible)
            .accessibilityHidden(!visible)
            .disabled(!visible)
            .environment(\.archiveVisible, visible)
    }
}

struct ArchivePageLink<Title: View>: View {
    let route: ArchiveRoute
    @ViewBuilder let title: () -> Title
    @Environment(\.archivePages) private var pages

    var body: some View {
        Button { pages?.follow(route) } label: { title().contentShape(Rectangle()) }
            .buttonStyle(.plain)
    }
}

struct ArchivePageTitle<Actions: View>: ViewModifier {
    /// The Mac's home page has nothing to go back to: a bar above it would hold only the menu.
    var shown = true
    @ViewBuilder let actions: () -> Actions
    @Environment(\.archivePages) private var pages
    @Environment(\.archiveVisible) private var visible
    @Environment(\.pageChrome) private var chrome

    func body(content: Content) -> some View {
        #if os(macOS)
        content.safeAreaInset(edge: .top, spacing: 0) {
            if shown { HStack(spacing: Design.Space.s12) {
                if visible && chrome != .hidden {
                    if let back = pages?.back {
                        Button(action: back) {
                            Label(pages?.backTitle ?? "", systemImage: "chevron.backward")
                                .lineLimit(1)
                                .foregroundStyle(Color.brand)
                        }
                        .keyboardShortcut(.leftArrow, modifiers: .command)
                        .accessibilityLabel(Text("Back", tableName: "DocumentArchive"))
                    } else if let close = pages?.close {
                        Button(action: close) { Text("Done", tableName: "DocumentArchive") }
                    }
                }
                Spacer()
                if visible && chrome != .hidden { actions() }
            }
            .buttonStyle(.borderless)
            .padding(.horizontal, Design.Space.gutter)
            .frame(height: Design.Header.height)
            .background(Color.canvas) }
        }
        #else
        content.toolbar {
            if visible {
                ToolbarItemGroup(placement: .primaryAction) { actions() }
            }
        }
        #endif
    }
}

func archiveMenu<Items: View>(@ViewBuilder _ items: () -> Items) -> some View {
    Menu(content: items) {
        Label { Text("Archive actions", tableName: "DocumentArchive") } icon: { Image(systemName: "ellipsis") }
            .labelStyle(.iconOnly)
    }
    .menuIndicator(.hidden)
    #if os(macOS)
    .menuStyle(.borderlessButton)
    #endif
    .accessibilityLabel(Text("Archive actions", tableName: "DocumentArchive"))
}

enum ArchiveLinkRequest: Identifiable {
    case document
    case citation(anchor: CommentAnchor, sha: String)

    var id: String {
        switch self {
        case .document: "document"
        case .citation: "citation"
        }
    }

    var title: String {
        switch self {
        case .document: String(localized: "Link to Document…", table: "DocumentArchive")
        case .citation: String(localized: "Cite in Another Document…", table: "DocumentArchive")
        }
    }
}

struct ArchiveLinkPicker: View {
    let client: APIClient
    let source: String
    let request: ArchiveLinkRequest
    let changed: @MainActor () async -> Void
    let stale: @MainActor () async -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var kind: ArchiveLinkKind?
    @State private var documents: [ArchivedDocument] = []
    @State private var matches: [ArchivedDocument] = []
    @State private var read = ReadState()
    @State private var query = ""
    @State private var saving = false
    @State private var problem: String?

    private var choosingDocument: Bool {
        if case .citation = request { return true }
        return kind != nil
    }

    var body: some View {
        NavigationStack {
            Group {
                if choosingDocument {
                    List {
                        LoadWarnings(read.failure, retry: load)
                        if read.isPending(hasRows: !matches.isEmpty) {
                            ProgressView()
                        } else if read.confirmed && matches.isEmpty {
                            Text("No matching documents.", tableName: "DocumentArchive")
                        }
                        ForEach(matches) { doc in
                            Button { save(to: doc.id) } label: {
                                VStack(alignment: .leading, spacing: Design.Space.s4) {
                                    Text(doc.shownTitle)
                                    Text("from \(doc.instance)", tableName: "DocumentArchive")
                                        .foregroundStyle(Color.textSecondary)
                                }
                            }
                        }
                    }
                    .uxSearchable(text: $query, prompt: Text("Search title or path", tableName: "DocumentArchive"))
                    .task { await load() }
                    .onChange(of: query) { updateMatches() }
                } else {
                    List {
                        Button { kind = .related } label: { Text("Related", tableName: "DocumentArchive") }
                        Button { kind = .revises } label: { Text("Revises", tableName: "DocumentArchive") }
                    }
                }
            }
            .disabled(saving)
            .navigationTitle(request.title)
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button { dismiss() } label: { Text("Cancel", tableName: "DocumentArchive") }.disabled(saving)
                }
            }
            .alert(Text("Couldn’t create the link", tableName: "DocumentArchive"),
                   isPresented: Binding(get: { problem != nil }, set: { if !$0 { problem = nil } })) {
                Button(role: .cancel) {} label: { Text("OK", tableName: "DocumentArchive") }
            } message: { Text(problem ?? "") }
        }
        .sheetFrame(minWidth: 480, minHeight: 420)
        .interactiveDismissDisabled(saving)
    }

    private func load() async {
        do {
            let archive = try await client.archive()
            documents = ArchiveBrowser.linkCandidates(archive.documents, excluding: source)
            updateMatches()
            read.succeed()
        } catch { read.fail(error) }
    }

    private func updateMatches() {
        matches = ArchiveBrowser.matchingLinks(documents, query: query)
    }

    private func save(to document: String) {
        guard !saving else { return }
        saving = true
        Task {
            defer { saving = false }
            do {
                switch request {
                case .document:
                    guard let kind else { return }
                    _ = try await client.linkArchiveDoc(source, to: document, kind: kind)
                case .citation(let anchor, let sha):
                    _ = try await client.citeArchiveDoc(document, to: source, sha: sha, anchor: anchor)
                }
                await changed()
                dismiss()
            } catch APIError.server(409, let refusal) where refusal.code == "changed" {
                await stale()
                dismiss()
            } catch {
                problem = APIError.from(error)?.message
            }
        }
    }
}

struct ArchiveLinksBlock: View {
    let links: [ArchiveLink]
    let titles: [String: String]
    let remove: (String) -> Void

    private enum Group: CaseIterable {
        case cites, citedIn, related, revises, revisedBy

        var title: String {
            switch self {
            case .cites: String(localized: "Cites", table: "DocumentArchive")
            case .citedIn: String(localized: "Cited in", table: "DocumentArchive")
            case .related: String(localized: "Related", table: "DocumentArchive")
            case .revises: String(localized: "Revises", table: "DocumentArchive")
            case .revisedBy: String(localized: "Revised by", table: "DocumentArchive")
            }
        }

        func includes(_ link: ArchiveLink) -> Bool {
            switch (self, link.kind, link.way) {
            case (.cites, "cites", "out"), (.citedIn, "cites", "in"),
                 (.related, "related", "out"), (.related, "related", "in"),
                 (.revises, "revises", "out"), (.revisedBy, "revises", "in"): true
            default: false
            }
        }
    }

    var body: some View {
        ForEach(Group.allCases, id: \.self) { group in
            let members = links.filter(group.includes)
            if !members.isEmpty {
                VStack(alignment: .leading, spacing: Design.Space.s8) {
                    Text(group.title).font(.headline)
                    ForEach(members) { link in
                        HStack(alignment: .top) {
                            if link.deleted {
                                title(link).foregroundStyle(Color.textSecondary)
                            } else if link.kind == "cites" {
                                ArchivePageLink(route: .citation(link.id)) { title(link) }.foregroundStyle(Color.brand)
                            } else {
                                ArchivePageLink(route: .document(link.document)) { title(link) }.foregroundStyle(Color.brand)
                            }
                            Spacer(minLength: Design.Space.s8)
                            Button { remove(link.id) } label: { Image(systemName: "minus.circle") }
                                .buttonStyle(.borderless)
                                .accessibilityLabel(Text("Remove link", tableName: "DocumentArchive"))
                        }
                    }
                }
            }
        }
    }

    private func title(_ link: ArchiveLink) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            Text(titles[link.document] ?? link.shownTitle ?? link.title ?? String(localized: "Deleted Document", table: "DocumentArchive"))
            if link.trashed { Text("In the Trash", tableName: "DocumentArchive").font(.footnote) }
            if let words = link.words {
                Text(words).font(.footnote).foregroundStyle(Color.textSecondary).lineLimit(2)
            }
        }
    }
}

struct ArchiveCitationView: View {
    let link: String
    let client: APIClient
    let pass: Int
    let titles: [String: String]
    @Environment(\.archiveVisible) private var visible

    @State private var citation: ArchiveCitation?
    @State private var pages: [String] = []
    @State private var markedPage: Int?
    @State private var read = ReadState()
    @State private var generation = 0
    @State private var reading = 0

    var body: some View {
        VStack(spacing: 0) {
            LoadWarnings(read.failure, retry: load)
                .padding(.horizontal, Design.Space.gutter)
            if let citation {
                ScrollViewReader { proxy in
                    ScrollView {
                        VStack(alignment: .leading, spacing: Design.Space.s12) {
                            Text(titles[citation.document.id] ?? citation.document.shownTitle ?? citation.document.title)
                                .archiveHeading()
                            Text(citation.version.at, format: .dateTime.day().month().year().hour().minute())
                            Text("Written by \(citation.version.by)", tableName: "DocumentArchive")
                            if markedPage == nil {
                                Text(citation.anchor.exact)
                                    .padding(Design.Space.s4)
                                    .background(Color.passage)
                            }
                            location(citation.now)
                            ArchivePageLink(route: .document(citation.document.id)) {
                                Text("Open Current Document", tableName: "DocumentArchive")
                            }
                            .foregroundStyle(Color.brand)
                            ArchivePageLink(route: .document(citation.from.id)) {
                                let title = titles[citation.from.id] ?? citation.from.shownTitle ?? citation.from.title
                                Text("Cited in \(title)", tableName: "DocumentArchive")
                            }
                            .foregroundStyle(Color.brand)
                            Divider()
                            citedText(citation)
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .readingColumn()
                        .padding(.vertical, Design.Space.s12)
                    }
                    .readingTextSize()
                    #if os(iOS)
                    .task(id: markedPage) {
                        if let markedPage {
                            await Task.yield()
                            if !Task.isCancelled { proxy.scrollTo(markedPage, anchor: .top) }
                        }
                    }
                    #endif
                }
            } else if read.isPending(hasRows: false) {
                ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        .background(Color.canvas)
        .modifier(ArchivePageTitle {})
        .task { await load() }
        // One slower than that is left to end: begun again each time, it never would.
        .onChange(of: pass) { if visible, reading == 0 { Task { await load() } } }
        .onChange(of: visible) { if visible, reading == 0 { Task { await load() } } }
    }

    @ViewBuilder
    private func location(_ now: ArchiveCitation.Location) -> some View {
        switch now.how {
        case "same": Text("It still says this.", tableName: "DocumentArchive")
        case "rewritten" where now.exact != nil:
            Text("It now says: \(now.exact ?? "")", tableName: "DocumentArchive")
        case "removed": Text("These words are no longer in the document.", tableName: "DocumentArchive")
        case "near": Text("The passage or the text around it changed. Its place is only approximate.", tableName: "DocumentArchive")
        default: Text("It is not known where this passage is today.", tableName: "DocumentArchive")
        }
    }

    @ViewBuilder
    private func citedText(_ citation: ArchiveCitation) -> some View {
        #if os(macOS)
        if let source = pages.first {
            MessageTextView(source: source, markdown: true, document: MessageDocument(
                actions: DocumentActions(archived: true, reply: { _ in }), comment: nil, opens: { _ in },
                reveal: nil, citation: citation.anchor))
        }
        #else
        LazyVStack(alignment: .leading, spacing: Design.Text.paragraphSpacing) {
            ForEach(pages.indices, id: \.self) { index in
                MarkdownText(source: pages[index], theme: .document, prepared: true)
                    .id(index)
            }
        }
        .environment(\.openURL, OpenURLAction { url in
            CommentHighlight.threads(in: url) == nil ? .systemAction : .handled
        })
        .textSelection(.enabled)
        #endif
    }

    /// Retry and the page's own reading may overlap: only the one begun last counts.
    private func load() async {
        generation += 1
        reading += 1
        defer { reading -= 1 }
        let request = generation
        do {
            let result = try await client.archiveCitation(link)
            let rendered = await Task.detached(priority: .userInitiated) {
                let text = TableColumns.aligned(AgentMarkdown.normalized(AgentMarkdown.documentBody(result.text)))
                let marked = CommentHighlight.marked(text, citation: result.anchor)
                #if os(macOS)
                let pages = [marked]
                #else
                let pages = DocumentChanges.pages(marked, length: 700)
                #endif
                let index = pages.firstIndex { $0.contains("](\(CommentHighlight.scheme):citation)") }
                return (pages, index)
            }.value
            guard request == generation, !Task.isCancelled else { return }
            if pages != rendered.0 { pages = rendered.0 }
            if markedPage != rendered.1 { markedPage = rendered.1 }
            if citation != result { citation = result }
            read.succeed()
        } catch {
            guard request == generation, !Task.isCancelled else { return }
            if APIError.from(error)?.status == 404 { citation = nil }
            read.fail(error)
        }
    }
}

struct ArchiveSelectionPage: View {
    let text: String
    /// The words of the heading left out of `text`: a citation is of the whole document.
    let heading: String
    let sha: String
    let pages: [String]
    let cite: (CommentAnchor, String) -> Void

    @State private var problem = false

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            #if os(macOS)
            MessageTextView(source: AgentMarkdown.documentBody(text), markdown: true, document: MessageDocument(
                actions: DocumentActions(archived: true, reply: { _ in }),
                comment: { shown, range, _ in
                    let rendered = RenderedText.plain(AgentMarkdown.documentBody(text))
                    if let anchor = DocumentSelection.anchor(selecting: range, in: shown, rendered: rendered) {
                        problem = false
                        cite(Anchoring.anchor(anchor, under: heading, placed: true), sha)
                    } else {
                        problem = true
                    }
                }, opens: { _ in }, reveal: nil, selectionActionTitle: title))
            #else
            ArchiveWebSelection(text: text, pages: pages, title: title) { anchor in
                if let anchor {
                    problem = false
                    cite(Anchoring.anchor(anchor, under: heading, placed: false), sha)
                } else {
                    problem = true
                }
            }
            .id("\(sha) \(heading)")     // the editor reads its text once
            #endif
            if problem {
                Text("Choose text within a paragraph, list item or table cell to cite it.", tableName: "DocumentArchive")
                    .font(.footnote)
                    .foregroundStyle(Color.warning)
            }
        }
        .onChange(of: sha) { _, _ in problem = false }
        .onChange(of: heading) { _, _ in problem = false }
    }

    private var title: String { String(localized: "Cite in Another Document…", table: "DocumentArchive") }
}

#if os(iOS)
private struct ArchiveWebSelection: View {
    let text: String
    let pages: [String]
    let title: String
    let cite: (CommentAnchor?) -> Void

    @Environment(\.openURL) private var openURL
    @Environment(\.documentZoom) private var zoom
    @State private var bridge: EditorBridge
    @State private var height: CGFloat = 1
    @State private var width: CGFloat = 0

    private struct Measure: Equatable {
        let loaded: Bool
        let width: CGFloat
        let zoom: CGFloat
    }

    init(text: String, pages: [String], title: String, cite: @escaping (CommentAnchor?) -> Void) {
        self.text = text
        self.pages = pages
        self.title = title
        self.cite = cite
        _bridge = State(initialValue: EditorBridge(markdown: text, zoom: 1, mode: .view))
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if bridge.failure == nil {
                DocumentRichEditorView(bridge: bridge, comment: citeSelection, selectionActionTitle: title, embedsInPage: true)
                    .frame(height: height)
                    .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { width = $0 }
                    .task(id: Measure(loaded: bridge.loaded, width: width, zoom: zoom)) {
                        guard bridge.loaded, width > 0 else { return }
                        bridge.setZoom(Double(zoom))
                        if let measured = await bridge.documentHeight(), measured > 0, !Task.isCancelled {
                            height = measured
                        }
                    }
                    .onAppear {
                        bridge.onLink = { [openURL] href in
                            if let url = URL(string: href) { openURL(url) }
                        }
                    }
            }
            if height == 1 || bridge.failure != nil {
                DocumentVersionView(pages: pages, marked: false).textSelection(.enabled)
            }
        }
    }

    private func citeSelection() {
        guard let selection = bridge.selection else { return }
        let rendered = RenderedText.plain(AgentMarkdown.documentBody(text))
        let anchor = CommentAnchor(exact: selection.exact, prefix: selection.prefix, suffix: selection.suffix, start: 0)
        // The editor does not say where the selection starts: the server takes it only when the words around it tell
        cite(Anchoring.locate(anchor, in: rendered) == nil ? nil : anchor)
    }
}
#endif
