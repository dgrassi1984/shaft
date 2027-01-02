import SHAFTKit
import SwiftUI
#if os(iOS)
import MarkdownUI
#endif

enum ArchiveRoute: Hashable {
    case document(String)
    case citation(String)
    /// The instance's own document, over the archive's page of it: only on a phone, where Back returns to that page.
    case file(SidebarPin)
}

/// The instance's own document as a phone's archive pushes it: `open` shows another one, `close` goes back.
typealias ArchiveFilePage = (_ pin: SidebarPin, _ open: @escaping (SidebarPin) -> Void, _ close: @escaping () -> Void) -> AnyView

/// How a page of the archive shows another one where there is no navigation stack of the archive's own: beside the list
/// (`.pane`), or over a phone's page (`.stack`). Nil in a sheet, whose stack does it.
struct ArchivePages {
    let follow: (ArchiveRoute) -> Void
    /// The page draws its title and actions itself, the window's bar being the list's.
    var bar = false
    /// Back to the page this one was opened from.
    var back: (() -> Void)? = nil
    /// Take the page away: its document was deleted for good. Nil where the system's `dismiss` does.
    var leave: (() -> Void)? = nil
}

extension EnvironmentValues {
    @Entry var archivePages: ArchivePages? = nil
}

/// A link to a page of the archive.
struct ArchivePageLink<Title: View>: View {
    let route: ArchiveRoute
    @ViewBuilder let title: () -> Title
    @Environment(\.archivePages) private var pages

    var body: some View {
        if let pages {
            Button { pages.follow(route) } label: { title().contentShape(Rectangle()) }
                .buttonStyle(.borderless)
                .foregroundStyle(Color.brand)
        } else {
            NavigationLink(value: route, label: title)
        }
    }
}

/// A document or a citation, by its route, with what opens the next one.
struct ArchivePage: View {
    let route: ArchiveRoute
    let client: APIClient
    let open: (SidebarPin) -> Void
    let changed: @MainActor () async -> Void
    var closeArchive: (() -> Void)? = nil
    var canShare: Bool? = nil
    var pass = 0
    /// Where there is one, an instance's document opens over this page and not in its place (`open`).
    var file: ArchiveFilePage? = nil
    @Environment(\.archivePages) private var pages
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        switch route {
        case .document(let id):
            ArchivedDocumentView(id: id, client: client, open: openFile, changed: changed,
                                 closeArchive: closeArchive, canShare: canShare, pass: pass)
        case .citation(let link):
            ArchiveCitationView(link: link, client: client, pass: pass)
        case .file(let pin):
            file?(pin, openFile, { dismiss() })
        }
    }

    private func openFile(_ pin: SidebarPin) {
        if file != nil, let pages { pages.follow(.file(pin)) } else { open(pin) }
    }
}

/// A phone's page: what its links open is pushed over it, as deep as they go.
struct ArchivePushes<Next: View>: ViewModifier {
    @ViewBuilder let next: (ArchiveRoute) -> Next
    @State private var pushed: ArchiveRoute?

    func body(content: Content) -> some View {
        content
            .environment(\.archivePages, ArchivePages(follow: { pushed = $0 }))
            .navigationDestination(item: $pushed, destination: next)
    }
}

struct ArchivePushedPage: View {
    let page: ArchivePage
    /// The list under it is off screen and asks no more: the page reads itself again as often as the list would.
    @State private var pass = 0

    var body: some View {
        current.modifier(ArchivePushes { route in
            ArchivePushedPage(page: ArchivePage(route: route, client: page.client, open: page.open,
                                                changed: page.changed, canShare: page.canShare, file: page.file))
        })
        .task {
            while !Task.isCancelled {
                do { try await Task.sleep(for: .seconds(30)) } catch { break }
                pass += 1
            }
        }
    }

    private var current: ArchivePage {
        var current = page
        current.pass = pass
        return current
    }
}

/// A page's title and actions: in the bar of its stack, or at its own top beside the list.
struct ArchivePageTitle<Actions: View>: ViewModifier {
    let title: String
    @ViewBuilder let actions: () -> Actions
    @Environment(\.archivePages) private var pages

    func body(content: Content) -> some View {
        if let pages, pages.bar {
            VStack(spacing: 0) {
                HStack(spacing: Design.Space.s12) {
                    if let back = pages.back {
                        Button(action: back) {
                            Label { Text("Back", tableName: "DocumentArchive") } icon: { Image(systemName: "chevron.backward") }
                        }
                    }
                    Text(title)
                        .font(.headline)
                        .foregroundStyle(Color.textPrimary)
                        .lineLimit(1)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .accessibilityAddTraits(.isHeader)
                    actions()
                }
                .labelStyle(.iconOnly)
                .buttonStyle(.borderless)
                .menuStyle(.borderlessButton)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.horizontal, Design.Space.s12)
                .frame(minHeight: 40)
                Divider()
                content
            }
            .background(Color.canvas)
        } else {
            content
                .navigationTitle(title)
                .toolbar { ToolbarItem(placement: .primaryAction) { actions() } }
        }
    }
}

extension View {
    func archiveDestinations(client: APIClient, open: @escaping (SidebarPin) -> Void,
                             changed: @escaping @MainActor () async -> Void,
                             closeArchive: (() -> Void)? = nil, canShare: Bool? = nil) -> some View {
        navigationDestination(for: ArchiveRoute.self) { route in
            ArchivePage(route: route, client: client, open: open, changed: changed,
                        closeArchive: closeArchive, canShare: canShare)
        }
    }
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
                        let matches = documents.filter { $0.matchesArchiveQuery(query) }
                        if read.isPending(hasRows: !matches.isEmpty) {
                            ProgressView()
                        } else if read.confirmed && matches.isEmpty {
                            Text("No matching documents.", tableName: "DocumentArchive")
                        }
                        ForEach(matches) { doc in
                            Button { save(to: doc.id) } label: {
                                VStack(alignment: .leading, spacing: Design.Space.s4) {
                                    Text(doc.title)
                                    Text(verbatim: "\(doc.instance) · \(doc.path)")
                                        .foregroundStyle(Color.textSecondary)
                                }
                            }
                        }
                    }
                    .uxSearchable(text: $query, prompt: Text("Search title or path", tableName: "DocumentArchive"))
                    .task { await load() }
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
            documents = try await client.archive().documents.filter { $0.trashed == nil && $0.id != source }
                .sorted { $0.title.localizedStandardCompare($1.title) == .orderedAscending }
            read.succeed()
        } catch { read.fail(error) }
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
                                ArchivePageLink(route: .citation(link.id)) { title(link) }
                            } else {
                                ArchivePageLink(route: .document(link.document)) { title(link) }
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
            Text(link.title ?? String(localized: "Deleted Document", table: "DocumentArchive"))
            if link.trashed { Text("In the Trash", tableName: "DocumentArchive").font(.footnote) }
            if let words = link.words {
                Text(words).font(.footnote).foregroundStyle(Color.textSecondary).lineLimit(2)
            }
        }
    }
}

private struct ArchiveCitationView: View {
    let link: String
    let client: APIClient
    /// How often the list beside it was read: each time, the page reads itself again.
    let pass: Int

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
                            ArchivePageLink(route: .document(citation.from.id)) {
                                Text("Cited in \(citation.from.title)", tableName: "DocumentArchive")
                            }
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
        .modifier(ArchivePageTitle(title: citation?.document.title ?? String(localized: "Citation", table: "DocumentArchive")) {})
        .task { await load() }
        // One slower than that is left to end: begun again each time, it never would.
        .onChange(of: pass) { if reading == 0 { Task { await load() } } }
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
                        cite(anchor, sha)
                    } else {
                        problem = true
                    }
                }, opens: { _ in }, reveal: nil, selectionActionTitle: title))
            #else
            ArchiveWebSelection(text: text, pages: pages, title: title) { anchor in
                if let anchor {
                    problem = false
                    cite(anchor, sha)
                } else {
                    problem = true
                }
            }
            .id(sha)
            #endif
            if problem {
                Text("Choose text within a paragraph, list item or table cell to cite it.", tableName: "DocumentArchive")
                    .font(.footnote)
                    .foregroundStyle(Color.warning)
            }
        }
        .onChange(of: sha) { _, _ in problem = false }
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
