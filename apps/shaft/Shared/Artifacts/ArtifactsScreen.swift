import SHAFTKit
import SwiftUI
#if os(iOS)
import UIKit
#endif

/// The sidebar's Artifacts row: every artifact and document across instances, one click away.
struct ArtifactsRow: View {
    let open: () -> Void

    var body: some View {
        Button(action: open) {
            Label("Artifacts", systemImage: "square.on.square")
                .frame(maxWidth: .infinity, alignment: .leading)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}

/// Artifacts: every artifact (pages and slide decks) and Markdown document across every instance, newest first.
/// Opened from the sidebar's Artifacts row.
struct ArtifactsScreen: View {
    let client: APIClient
    let open: (SidebarPin) -> Void
    @Environment(InstancesStore.self) private var instances
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize
    @Environment(\.pageChrome) private var pageChrome
    #if os(macOS)
    @Environment(\.windowTitle) private var windowTitle
    #endif
    @State private var library: ArtifactsLibraryStore
    @State private var documentSearch: DocumentSearchStore
    @State private var filter: ArtifactsLibraryFilter = .all
    @State private var selectedInstance: String?
    @State private var query = ""
    @State private var archiveSupported: Bool?
    @State private var archivePresentation: ArchivePresentation?
    @State private var documentToOpen: SidebarPin?

    init(client: APIClient, open: @escaping (SidebarPin) -> Void) {
        self.client = client
        self.open = open
        _library = State(initialValue: ArtifactsLibraryStore(client: client))
        _documentSearch = State(initialValue: DocumentSearchStore(client: client))
    }

    private struct RefreshKey: Hashable {
        let library: ObjectIdentifier
        let loaded: Bool
        let instances: [String]
    }

    private struct ArchivePresentation: Identifiable {
        let documentID: String?
        var id: String? { documentID }
    }

    private var instanceNames: [String] { instances.instances.map(\.name) }

    private var activeInstance: String? {
        guard instanceNames.count > 1, let selectedInstance, instanceNames.contains(selectedInstance) else { return nil }
        return selectedInstance
    }

    private var scopedNames: [String] { activeInstance.map { [$0] } ?? instanceNames }
    private var trimmedQuery: String { query.trimmingCharacters(in: .whitespacesAndNewlines) }
    private var searchesText: Bool { filter != .artifacts && pageChrome != .hidden }
    private var textQuery: String { searchesText ? trimmedQuery : "" }
    /// The field asks the text search itself: SwiftUI drops an `onChange` that comes twice in one frame, and the last
    /// letter typed fast was never searched ("Searching…" for good).
    private var searchField: Binding<String> {
        Binding(get: { query }, set: { text in
            query = text
            documentSearch.update(searchesText ? text : "", instance: activeInstance)
        })
    }

    private var textState: DocumentSearchStore.State {
        guard textQuery.count >= 2 else { return .idle }
        if documentSearch.state == .unsupported { return .unsupported }
        return documentSearch.query == textQuery && documentSearch.instance == activeInstance ? documentSearch.state : .searching
    }

    private var inventoryRead: ReadState {
        var read = ReadState()
        if instances.listConfirmed { read.succeed() }
        if let error = instances.error { read.fail(error) }
        return read
    }

    private func warningMessages(inventory: ReadState) -> [String: String] {
        var failures = library.failures(instances: scopedNames, filter: filter)
        failures[""] = inventory.failure
        return failures
    }

    var body: some View {
        let names = Set(instanceNames)
        let allItems = library.items.filter { names.contains($0.instance) }
        let items = ArtifactsLibrary.filtered(allItems, filter: filter, instance: activeInstance, query: query)
        let pinnedIDs = Set(instances.pins.map(\.id))
        let inventory = inventoryRead
        let read = ReadState.all([inventory, library.state(instances: scopedNames, filter: filter)])
        let failures = warningMessages(inventory: inventory)
        VStack(spacing: 0) {
            if !allItems.isEmpty || filter != .all || activeInstance != nil || pageChrome == .bar {
                filterBar
                Divider()
            }
            if !failures.isEmpty {
                LoadWarnings(failures: failures, showInstance: activeInstance == nil, retry: refresh)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(Design.Space.gutter)
            }
            content(items: items, pinnedIDs: pinnedIDs, read: read, libraryEmpty: allItems.isEmpty
                        && ReadState.all([inventory, library.state(instances: instanceNames, filter: .all)]).confirmed)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .uxScreen("artifacts")
        .background(Color.canvas)
        #if os(macOS)
        .navigationTitle(windowTitle ?? String(localized: "Artifacts"))
        .pageActions(title: String(localized: "Artifacts")) {
            if archiveSupported == true { archiveButton }
            refreshButton
        }
        .modifier(ToolbarSearch(active: pageChrome == .window, query: searchField))
        #else
        .navigationTitle("Artifacts")
        .navigationBarTitleDisplayMode(.inline)
        .uxSearchable(text: searchField, prompt: Text("Search artifacts and documents"))
        .toolbar {
            if archiveSupported == true {
                ToolbarItem(placement: .primaryAction) { archiveButton }
            }
            if !failures.isEmpty {
                ToolbarItem(placement: .primaryAction) { refreshButton }
            }
        }
        #endif
        .sheet(item: $archivePresentation, onDismiss: {
            if let pin = documentToOpen {
                documentToOpen = nil
                open(pin)
            } else {
                Task { await documentSearch.refresh() }      // one put in the trash or deleted there leaves the results
            }
        }) { presentation in
            DocumentArchiveScreen(client: client, initialDocumentID: presentation.documentID, open: { pin in
                if presentation.documentID != nil {
                    instances.documentSearchReturn = .init(query: query, instance: activeInstance, filter: filter)
                }
                documentToOpen = pin
                archivePresentation = nil
            }, unavailable: { archiveSupported = false })
        }
        .onChange(of: ObjectIdentifier(client)) {
            library = ArtifactsLibraryStore(client: client)
            documentSearch = DocumentSearchStore(client: client)
            documentSearch.update(textQuery, instance: activeInstance)
            archiveSupported = nil
            archivePresentation = nil
        }
        .task(id: pageChrome == .hidden ? nil : ObjectIdentifier(client)) {
            guard pageChrome != .hidden else { return }
            while archiveSupported == nil, !Task.isCancelled {
                await probeArchive()
                if archiveSupported != nil { break }
                do { try await Task.sleep(for: .seconds(30)) } catch { break }
            }
        }
        .onAppear {
            if query.isEmpty, pageChrome != .hidden, let last = instances.takeDocumentSearchReturn() {
                query = last.query
                selectedInstance = last.instance
                filter = last.filter
            }
            documentSearch.update(textQuery, instance: activeInstance)
        }
        .onChange(of: [searchesText ? "text" : nil, activeInstance]) { documentSearch.update(textQuery, instance: activeInstance) }
        .onDisappear { documentSearch.update("") }
        .onChange(of: instanceNames) { _, names in
            library.retainInstances(names)
            if let selectedInstance, names.count <= 1 || !names.contains(selectedInstance) {
                self.selectedInstance = nil
            }
        }
        // Kept behind another tab, it waits; shown again, it asks at once.
        .task(id: pageChrome == .hidden
              ? nil
              : RefreshKey(library: ObjectIdentifier(library), loaded: instances.loaded, instances: instanceNames)) {
            guard pageChrome != .hidden else { return }
            let names = instanceNames
            guard instances.loaded || !names.isEmpty else { return }
            while !Task.isCancelled {
                await library.refresh(instances: names)
                await documentSearch.refresh()
                do { try await Task.sleep(for: .seconds(30)) } catch { break }
            }
        }
    }

    private var archiveButton: some View {
        Button { archivePresentation = ArchivePresentation(documentID: nil) } label: {
            Label { Text("Archive", tableName: "DocumentArchive") } icon: { Image(systemName: "archivebox") }
        }
    }

    private func probeArchive() async {
        do {
            _ = try await client.archive()
            if !Task.isCancelled { archiveSupported = true }
        } catch {
            guard !Task.isCancelled, let error = APIError.from(error) else { return }
            if error.status == 404 {
                archiveSupported = false
            } else if error.code == "archive_unavailable" {
                archiveSupported = true
            }
        }
    }

    private var refreshButton: some View {
        Button {
            Task { await refresh() }
        } label: {
            Label("Refresh", systemImage: "arrow.clockwise")
        }
    }

    private func refresh() async {
        if !inventoryRead.confirmed { await instances.refresh() }
        await library.refresh(instances: instanceNames)
        await documentSearch.refresh()
    }

    private var filterBar: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            ViewThatFits(in: .horizontal) {
                HStack(spacing: Design.Space.s8) {
                    kindPicker
                    Spacer(minLength: 0)
                    if instanceNames.count > 1 { instanceMenu }
                }
                VStack(alignment: .leading, spacing: Design.Space.s8) {
                    kindPicker
                    if instanceNames.count > 1 { instanceMenu }
                }
            }
            #if os(macOS)
            if pageChrome == .bar {
                TextField("Search artifacts and documents", text: searchField)
                    .textFieldStyle(.roundedBorder)
                    .controlSize(.small)
            }
            #endif
        }
        .padding(.horizontal, Design.Space.gutter)
        .padding(.vertical, Design.Space.s12)
    }

    private var kindPicker: some View {
        Picker("Filter", selection: $filter) {
            ForEach(ArtifactsLibraryFilter.allCases, id: \.self) { kind in
                Text(kind.title).tag(kind)
            }
        }
        .pickerStyle(.segmented)
        .labelsHidden()
        #if os(macOS)
        .fixedSize()
        #endif
    }

    private var instanceMenu: some View {
        Menu {
            Button {
                selectedInstance = nil
            } label: {
                if activeInstance == nil {
                    Label("All Instances", systemImage: "checkmark")
                } else {
                    Text("All Instances")
                }
            }
            Divider()
            ForEach(instanceNames, id: \.self) { name in
                Button {
                    selectedInstance = name
                } label: {
                    if activeInstance == name {
                        Label(name, systemImage: "checkmark")
                    } else {
                        Text(name)
                    }
                }
            }
        } label: {
            #if os(macOS)
            Text(activeInstance ?? String(localized: "All Instances"))
                .lineLimit(1)
            #else
            HStack(spacing: Design.Space.s4) {
                Text(activeInstance ?? String(localized: "All Instances"))
                    .lineLimit(1)
                Image(systemName: "chevron.up.chevron.down")
                    .font(.caption2)
            }
            #endif
        }
        .accessibilityLabel("Instance filter")
        .accessibilityValue(activeInstance ?? String(localized: "All Instances"))
    }

    private var columns: [GridItem] {
        let spacing = Design.Space.s12
        if dynamicTypeSize.isAccessibilitySize {
            return [GridItem(.flexible(), spacing: spacing, alignment: .top)]
        }
        #if os(iOS)
        if UIDevice.current.userInterfaceIdiom == .phone {
            return Array(repeating: GridItem(.flexible(), spacing: spacing, alignment: .top), count: 2)
        }
        #endif
        return [GridItem(.adaptive(minimum: 230), spacing: spacing, alignment: .top)]
    }

    @ViewBuilder
    private func content(items: [ArtifactsLibraryItem], pinnedIDs: Set<String>, read: ReadState, libraryEmpty: Bool) -> some View {
        let text = textState
        let showText = text != .idle && text != .unsupported
        if !showText && read.isPending(hasRows: !items.isEmpty) {
            LoadPending("Loading artifacts…")
        } else if !showText && read.isEmpty(hasRows: !items.isEmpty) {
            if libraryEmpty {
                emptyState(title: "No artifacts yet", message: "Pages, decks and documents from your instances show here.")
            } else {
                emptyState(title: "No matches", message: "Try a different filter or search.")
            }
        } else if items.isEmpty && !showText {
            Spacer(minLength: 0)
        } else {
            let showInstance = instanceNames.count > 1
            ScrollView {
                if read.isPending(hasRows: !items.isEmpty) {
                    LoadPending("Loading artifacts…")
                } else if read.isUpdating(hasRows: !items.isEmpty) {
                    LoadUpdating()
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                LazyVGrid(columns: columns, alignment: .leading, spacing: Design.Space.s20) {
                    ForEach(items) { item in
                        let pinned = pinnedIDs.contains(item.id)
                        let changed = instances.pageMarks.isNew(id: item.id, version: item.pin.version, changed: item.changed)
                        let canPin = item.isArtifact ? instances.pinsSupported : instances.docPinsSupported
                        Button { open(item.pin) } label: {
                            LibraryCard(item: item, client: client, showInstance: showInstance, changed: changed, pinned: pinned)
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel(rowAccessibilityLabel(item, changed: changed, pinned: pinned))
                        .accessibilityAction(named: pinned ? "Unpin from Sidebar" : "Pin to Sidebar") {
                            if canPin || pinned { Task { await instances.setPin(item.pin, pinned: !pinned) } }
                        }
                        .contextMenu {
                            Button("Open") { open(item.pin) }
                            if canPin || pinned { pinButton(item, pinned: pinned) }
                        }
                    }
                }
                if showText {
                    textResults(text, titlesEmpty: read.isEmpty(hasRows: !items.isEmpty))
                        .padding(.top, items.isEmpty ? 0 : Design.Space.s20)
                }
            }
            .contentMargins(.horizontal, Design.Space.gutter)
            .contentMargins(.vertical, Design.Space.s12)
            .background(Color.canvas)
            .refreshable {
                UXLog.shared.record(.control, "refresh", at: UXPlace(file: #fileID, line: #line, function: #function))
                await refresh()
            }
        }
    }

    @ViewBuilder
    private func textResults(_ state: DocumentSearchStore.State, titlesEmpty: Bool) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s12) {
            switch state {
            case .idle, .unsupported: EmptyView()
            case .searching:
                Text("Searching…", tableName: "DocumentSearch")
                    .font(.footnote)
                    .foregroundStyle(Color.textSecondary)
                if let previous = documentSearch.previous {
                    ForEach(previous.results) { searchHit($0) }
                        .opacity(0.5)
                        .disabled(true)
                        .accessibilityHidden(true)
                }
            case .tooLong:
                Text("Search for a shorter text: 200 characters at most.", tableName: "DocumentSearch")
                    .font(.footnote)
                    .foregroundStyle(Color.textSecondary)
            case .failed:
                Text("Search failed", tableName: "DocumentSearch")
                    .font(.footnote)
                    .foregroundStyle(Color.warning)
                Button {
                    documentSearch.retry()
                } label: {
                    Text("Try Again", tableName: "DocumentSearch")
                }
                .buttonStyle(.bordered)
            case .results(let response):
                let hits = response.results
                if !hits.isEmpty || response.skipped > 0 {
                    Text("In the text", tableName: "DocumentSearch")
                        .font(.headline)
                        .accessibilityAddTraits(.isHeader)
                }
                if hits.isEmpty && titlesEmpty {
                    emptyState(title: "No matches", message: "Try a different filter or search.")
                }
                ForEach(hits) { hit in
                    searchHit(hit)
                }
                if response.total > hits.count {
                    searchNote(Text("More documents match than are shown. Add a word to narrow the search.", tableName: "DocumentSearch"))
                }
                if response.skipped > 0 {
                    searchNote(Text("Some documents were too large to search or could not be read.", tableName: "DocumentSearch"))
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func searchNote(_ text: Text) -> some View {
        text.font(.footnote).foregroundStyle(Color.textSecondary)
    }

    private func searchHit(_ hit: DocumentSearchHit) -> some View {
        var subtitle = librarySubtitle(instance: hit.instance, folder: hit.folder, mtime: hit.mtime)
        if hit.archive != nil {
            subtitle += " · " + String(localized: "In the archive", table: "DocumentSearch")
        }
        return VStack(alignment: .leading, spacing: Design.Space.s8) {
            Button { open(hit, at: hit.passages.first) } label: {
                VStack(alignment: .leading, spacing: Design.Space.s4) {
                    Text(verbatim: hit.title).font(.headline).foregroundStyle(Color.textPrimary)
                    Text(verbatim: subtitle).font(.caption).foregroundStyle(Color.textSecondary)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .contentShape(Rectangle())
            }
            .accessibilityLabel(Text(verbatim: "\(hit.title), \(subtitle)"))
            ForEach(hit.passages.indices, id: \.self) { index in
                let passage = hit.passages[index]
                Button { open(hit, at: passage) } label: {
                    Text(emphasisedPassage(passage))
                        .font(.body)
                        .multilineTextAlignment(.leading)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(Design.Space.s8)
                        .background(Color.elevated, in: RoundedRectangle(cornerRadius: Design.Radius.card))
                }
                .accessibilityLabel(Text(verbatim: passage.before + passage.match + passage.after))
            }
        }
        .buttonStyle(.plain)
    }

    private func emphasisedPassage(_ passage: DocumentSearchPassage) -> AttributedString {
        var match = AttributedString(passage.match)
        match.inlinePresentationIntent = .stronglyEmphasized
        return AttributedString(passage.before) + match + AttributedString(passage.after)
    }

    private func open(_ hit: DocumentSearchHit, at passage: DocumentSearchPassage?) {
        if let archive = hit.archive {
            archivePresentation = ArchivePresentation(documentID: archive)
            return
        }
        let pin = hit.pin
        instances.documentSearchLanding = passage.map { DocumentSearchLanding(pinID: pin.id, passage: $0) }
        instances.documentSearchReturn = .init(query: query, instance: activeInstance, filter: filter)
        open(pin)
    }

    private func emptyState(title: LocalizedStringKey, message: LocalizedStringKey) -> some View {
        MarkMessage(title, message: Text(message))
            .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private func pinButton(_ item: ArtifactsLibraryItem, pinned: Bool) -> some View {
        Button {
            Task { await instances.setPin(item.pin, pinned: !pinned) }
        } label: {
            Label(pinned ? "Unpin from Sidebar" : "Pin to Sidebar", systemImage: pinned ? "pin.slash" : "pin")
        }
    }

    private func rowAccessibilityLabel(_ item: ArtifactsLibraryItem, changed: Bool, pinned: Bool) -> String {
        var parts = [item.title, item.word != nil ? String(localized: "Word file", table: "Deck") : item.kind.spoken, item.instance]
        if !item.isArtifact, !item.folder.isEmpty { parts.append(item.folder) }
        if changed { parts.append(String(localized: "changed since you looked")) }
        if item.openComments > 0 {
            parts.append(item.openComments == 1
                         ? String(localized: "1 open comment")
                         : String(localized: "\(item.openComments) open comments"))
        }
        if pinned { parts.append(String(localized: "pinned to the sidebar")) }
        // The label replaces the row's own text: the time it is sorted by is said too.
        parts.append(item.mtime.formatted(.relative(presentation: .named)))
        return parts.joined(separator: ", ")
    }
}

private func librarySubtitle(instance: String?, folder: String, mtime: Date) -> String {
    var parts: [String] = []
    if let instance { parts.append(instance) }
    if !folder.isEmpty { parts.append(folder) }
    parts.append(mtime.formatted(.relative(presentation: .named)))
    return parts.joined(separator: " · ")
}

private struct LibraryCard: View {
    let item: ArtifactsLibraryItem
    let client: APIClient
    let showInstance: Bool
    let changed: Bool
    let pinned: Bool
    @Environment(\.pageChrome) private var pageChrome
    @Environment(\.scenePhase) private var scenePhase
    @Environment(\.colorScheme) private var scheme
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize
    @State private var preview: CGImage?
    @State private var previewKey: ArtifactThumbnails.Key?

    private var subtitle: String {
        librarySubtitle(instance: showInstance ? item.instance : nil, folder: item.folder, mtime: item.mtime)
    }

    private var titleLines: Int? {
        if dynamicTypeSize.isAccessibilitySize { return nil }
        #if os(iOS)
        return UIDevice.current.userInterfaceIdiom == .phone ? 2 : 1
        #else
        return 1
        #endif
    }

    private var key: ArtifactThumbnails.Key {
        ArtifactThumbnails.Key(client: client, item: item, scheme: scheme)
    }

    private var activeKey: ArtifactThumbnails.Key? {
        pageChrome != .hidden && scenePhase != .background ? key : nil
    }

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            Color.elevated
                .aspectRatio(16.0 / 10, contentMode: .fit)
                .overlay {
                    if let preview, previewKey?.sameSubject(as: key) == true {
                        Image(decorative: preview, scale: 1)
                            .resizable()
                            .scaledToFill()
                            .transition(.opacity)
                    } else {
                        Image(systemName: item.word != nil ? "doc.richtext" : item.kind.symbol)
                            .font(.largeTitle)
                            .foregroundStyle(Color.textTertiary)
                    }
                }
                .clipShape(RoundedRectangle(cornerRadius: Design.Radius.card))
                .overlay {
                    RoundedRectangle(cornerRadius: Design.Radius.card)
                        .strokeBorder(Color.hairline, lineWidth: 1)
                }
                .accessibilityHidden(true)
            HStack(alignment: .top, spacing: Design.Space.s4) {
                Group {
                    if let titleLines {
                        Text(item.title).lineLimit(titleLines)
                    } else {
                        Text(item.title).lineLimit(nil).fixedSize(horizontal: false, vertical: true)
                    }
                }
                .foregroundStyle(Color.textPrimary)
                .frame(maxWidth: .infinity, alignment: .leading)
                if changed {
                    Circle().fill(Color.brand)
                        .frame(width: Design.Space.s8, height: Design.Space.s8)
                }
                if item.openComments > 0 {
                    Label("\(item.openComments)", systemImage: "text.bubble")
                        .font(Design.Text.pill)
                        .foregroundStyle(Color.brand)
                }
                if pinned {
                    Image(systemName: "pin.fill")
                        .font(.caption2)
                        .foregroundStyle(Color.textSecondary)
                }
            }
            HStack(spacing: Design.Space.s4) {
                Image(systemName: item.word != nil ? "doc.richtext" : item.kind.symbol)
                Text(subtitle)
                    .lineLimit(dynamicTypeSize.isAccessibilitySize ? nil : 1)
                    .fixedSize(horizontal: false, vertical: dynamicTypeSize.isAccessibilitySize)
                    .truncationMode(.middle)
            }
            .font(Design.Text.metadata)
            .foregroundStyle(Color.textSecondary)
        }
        .contentShape(Rectangle())
        .task(id: activeKey) {
            guard let activeKey else { return }
            await ArtifactThumbnails.shared.load(key: activeKey, item: item, client: client) { image in
                withAnimation(reduceMotion ? nil : Design.Motion.spring) {
                    previewKey = activeKey
                    preview = image
                }
            }
        }
    }
}

private extension ArtifactsLibraryFilter {
    var title: LocalizedStringKey {
        switch self {
        case .all: "All"
        case .artifacts: "Artifacts"
        case .documents: "Documents"
        }
    }
}

private extension ArtifactsLibraryItem.Kind {
    var symbol: String {
        switch self {
        case .deck: "rectangle.on.rectangle"
        case .page: "doc.richtext"
        case .document: "doc.text"
        }
    }

    var spoken: String {
        switch self {
        case .deck: String(localized: "slide deck")
        case .page: String(localized: "page")
        case .document: String(localized: "document")
        }
    }
}

#if os(macOS)
/// Attach the toolbar search field only while this screen owns the window's toolbar, not when hidden behind another tab
/// or beside the chat in split view.
private struct ToolbarSearch: ViewModifier {
    let active: Bool
    @Binding var query: String

    func body(content: Content) -> some View {
        if active {
            content.uxSearchable(text: $query, placement: .toolbar, prompt: Text("Search artifacts and documents"))
        } else {
            content
        }
    }
}
#endif
