import SHAFTKit
import SwiftUI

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
    @Environment(\.pageChrome) private var pageChrome
    #if os(macOS)
    @Environment(\.windowTitle) private var windowTitle
    #endif
    @State private var library: ArtifactsLibraryStore
    @State private var filter: ArtifactsLibraryFilter = .all
    @State private var selectedInstance: String?
    @State private var query = ""

    init(client: APIClient, open: @escaping (SidebarPin) -> Void) {
        self.client = client
        self.open = open
        _library = State(initialValue: ArtifactsLibraryStore(client: client))
    }

    private struct RefreshKey: Hashable {
        let library: ObjectIdentifier
        let loaded: Bool
        let instances: [String]
    }

    private struct Failure: Identifiable {
        let instance: String
        let message: String
        var id: String { instance }
    }

    private var instanceNames: [String] { instances.instances.map(\.name) }

    private var activeInstance: String? {
        guard instanceNames.count > 1, let selectedInstance, instanceNames.contains(selectedInstance) else { return nil }
        return selectedInstance
    }

    private var filteredItems: [ArtifactsLibraryItem] {
        ArtifactsLibrary.filtered(library.items, filter: filter, instance: activeInstance, query: query)
    }

    private var sortedFailures: [Failure] {
        library.failures.keys.sorted().compactMap { name in
            library.failures[name].map { Failure(instance: name, message: $0) }
        }
    }

    var body: some View {
        let items = filteredItems
        let pinnedIDs = Set(instances.pins.map(\.id))
        let failures = sortedFailures
        VStack(spacing: 0) {
            if !library.items.isEmpty {
                filterBar
                Divider()
            }
            content(items: items, pinnedIDs: pinnedIDs, failures: failures)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Color.canvas)
        #if os(macOS)
        .navigationTitle(windowTitle ?? String(localized: "Artifacts"))
        .pageActions(title: String(localized: "Artifacts")) {
            refreshButton
        }
        .modifier(ToolbarSearch(active: pageChrome == .window, query: $query))
        #else
        .navigationTitle("Artifacts")
        .navigationBarTitleDisplayMode(.inline)
        .searchable(text: $query, prompt: "Search artifacts and documents")
        .toolbar {
            if !failures.isEmpty {
                ToolbarItem(placement: .primaryAction) { refreshButton }
            }
        }
        #endif
        .onChange(of: ObjectIdentifier(client)) {
            library = ArtifactsLibraryStore(client: client)
        }
        .onChange(of: instanceNames) { _, names in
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
                do { try await Task.sleep(for: .seconds(30)) } catch { break }
            }
        }
    }

    private var refreshButton: some View {
        Button {
            Task { await library.refresh(instances: instanceNames) }
        } label: {
            Label("Refresh", systemImage: "arrow.clockwise")
        }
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
                TextField("Search artifacts and documents", text: $query)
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

    @ViewBuilder
    private func content(items: [ArtifactsLibraryItem], pinnedIDs: Set<String>, failures: [Failure]) -> some View {
        if !library.loaded {
            ProgressView()
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if library.items.isEmpty {
            emptyState(
                title: "No artifacts yet",
                message: "Pages, decks and documents from your instances show here.",
                failures: failures
            )
        } else if items.isEmpty {
            emptyState(
                title: "No matches",
                message: "Try a different filter or search.",
                failures: failures
            )
        } else {
            let showInstance = instanceNames.count > 1
            List {
                ForEach(items) { item in
                    let pinned = pinnedIDs.contains(item.id)
                    let changed = instances.pageMarks.isNew(id: item.id, version: item.pin.version, changed: item.changed)
                    let canPin = item.isArtifact ? instances.pinsSupported : instances.docPinsSupported
                    Button { open(item.pin) } label: {
                        LibraryRow(item: item, showInstance: showInstance, changed: changed, pinned: pinned)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel(rowAccessibilityLabel(item, changed: changed, pinned: pinned))
                    // The context menu and the swipe hold Pin too; VoiceOver reaches it here, as on the sidebar's pins.
                    .accessibilityAction(named: pinned ? "Unpin from Sidebar" : "Pin to Sidebar") {
                        if canPin || pinned { Task { await instances.setPin(item.pin, pinned: !pinned) } }
                    }
                    .listRowBackground(Color.clear)
                    .listRowSeparatorTint(Color.hairline)
                    .contextMenu {
                        Button("Open") { open(item.pin) }
                        if canPin || pinned {
                            pinButton(item, pinned: pinned)
                        }
                    }
                    #if os(iOS)
                    .swipeActions(edge: .leading, allowsFullSwipe: true) {
                        if canPin || pinned {
                            pinButton(item, pinned: pinned).tint(Color.brand)
                        }
                    }
                    #endif
                }
                if !failures.isEmpty {
                    Section {
                        ForEach(failures) { failure in
                            failureRow(failure)
                                .listRowBackground(Color.clear)
                                .listRowSeparator(.hidden)
                        }
                    }
                }
            }
            .listStyle(.plain)
            .scrollContentBackground(.hidden)
            .background(Color.canvas)
            .refreshable {
                await library.refresh(instances: instanceNames)
            }
        }
    }

    private func emptyState(title: LocalizedStringKey, message: LocalizedStringKey, failures: [Failure]) -> some View {
        VStack(spacing: 0) {
            MarkMessage(title, message: Text(message))
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            if !failures.isEmpty {
                Divider()
                VStack(alignment: .leading, spacing: Design.Space.s8) {
                    ForEach(failures) { failure in
                        failureRow(failure)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, Design.Space.gutter)
                .padding(.vertical, Design.Space.s12)
                .background(Color.canvas)
            }
        }
    }

    private func failureRow(_ failure: Failure) -> some View {
        Label("Couldn't read \(failure.instance): \(failure.message)", systemImage: "exclamationmark.triangle")
            .font(.footnote)
            .foregroundStyle(Color.warning)
            .fixedSize(horizontal: false, vertical: true)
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

private struct LibraryRow: View {
    let item: ArtifactsLibraryItem
    let showInstance: Bool
    let changed: Bool
    let pinned: Bool
    @ScaledMetric(relativeTo: .body) private var iconWidth = Design.Space.s24

    private var subtitle: String {
        var parts: [String] = []
        if showInstance { parts.append(item.instance) }
        if !item.isArtifact, !item.folder.isEmpty { parts.append(item.folder) }
        return parts.joined(separator: " · ")
    }

    var body: some View {
        HStack(spacing: Design.Space.s12) {
            Image(systemName: item.word != nil ? "doc.richtext" : item.kind.symbol)
                .foregroundStyle(Color.brand)
                .frame(width: iconWidth)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                Text(item.title)
                    .foregroundStyle(Color.textPrimary)
                    .lineLimit(1)
                    .truncationMode(.tail)
                if !subtitle.isEmpty {
                    Text(subtitle)
                        .font(Design.Text.metadata)
                        .foregroundStyle(Color.textSecondary)
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
            }
            Spacer(minLength: Design.Space.s8)
            HStack(spacing: Design.Space.s8) {
                if changed {
                    Circle()
                        .fill(Color.brand)
                        .frame(width: 7, height: 7)
                        .accessibilityHidden(true)
                }
                if item.openComments > 0 {
                    HStack(spacing: Design.Space.s4) {
                        Image(systemName: "text.bubble")
                        Text("\(item.openComments)")
                    }
                    .font(Design.Text.pill)
                    .foregroundStyle(Color.brand)
                    .accessibilityHidden(true)
                }
                if pinned {
                    Image(systemName: "pin.fill")
                        .font(.caption2)
                        .foregroundStyle(Color.textSecondary)
                        .accessibilityHidden(true)
                }
                Text(item.mtime, format: .relative(presentation: .named))
                    .font(Design.Text.metadata)
                    .foregroundStyle(Color.textSecondary)
                    .lineLimit(1)
            }
        }
        .frame(minHeight: 44)
        .contentShape(Rectangle())
        .alignmentGuide(.listRowSeparatorLeading) { $0[.leading] + iconWidth + Design.Space.s12 }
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
            content.searchable(text: $query, placement: .toolbar, prompt: "Search artifacts and documents")
        } else {
            content
        }
    }
}
#endif
