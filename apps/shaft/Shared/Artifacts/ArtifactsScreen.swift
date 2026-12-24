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
        .uxScreen("artifacts")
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
        .uxSearchable(text: $query, prompt: Text("Search artifacts and documents"))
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
            ScrollView {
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
                if !failures.isEmpty {
                    VStack(alignment: .leading, spacing: Design.Space.s8) {
                        ForEach(failures) { failure in
                            failureRow(failure)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.top, Design.Space.s12)
                }
            }
            .contentMargins(.horizontal, Design.Space.gutter)
            .contentMargins(.vertical, Design.Space.s12)
            .background(Color.canvas)
            .refreshable {
                UXLog.shared.record(.control, "refresh", at: UXPlace(file: #fileID, line: #line, function: #function))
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
        var parts: [String] = []
        if showInstance { parts.append(item.instance) }
        if !item.folder.isEmpty { parts.append(item.folder) }
        parts.append(item.mtime.formatted(.relative(presentation: .named)))
        return parts.joined(separator: " · ")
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
