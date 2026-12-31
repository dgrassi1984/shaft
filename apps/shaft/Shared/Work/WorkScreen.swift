import SHAFTKit
import SwiftUI
#if canImport(UIKit)
import UIKit
#endif

/// The sidebar's Work row, replacing Waiting for You and Commitments, with a badge for the waiting count.
struct WorkSidebarRow: View {
    let counts: WaitingCounts?
    let loading: Bool
    var open: () -> Void

    var body: some View {
        Button(action: open) {
            HStack {
                Label("Work", systemImage: "checklist")
                Spacer()
                if let count = counts?.count, count > 0 {
                    Text("\(count)")
                        .font(.caption.weight(.semibold).monospacedDigit())
                        .foregroundStyle(Color.onAccent)
                        .padding(.horizontal, 6).padding(.vertical, 1)
                        .background(Capsule().fill(Color.danger))
                        .accessibilityLabel(count == 1 ? "1 thing waiting for you" : "\(count) things waiting for you")
                } else if loading {
                    ProgressView()
                        .controlSize(.mini)
                        .accessibilityLabel("Loading waiting count")
                }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityElement(children: .combine)
        .help("Everything your instances are working on or waiting on you for")
    }
}

#if DEBUG
/// Debug hook for `MacDevDriver` to open a specific work's detail without relying on SwiftUI hit-testing.
@MainActor
@Observable
final class WorkDevRequest {
    enum Target: Equatable {
        case id(instance: String?, id: String)
        case index(Int)
        case routines
        case upkeep
        case cycle
    }

    private(set) var target: Target?
    private(set) var revision = 0

    func show(_ target: Target?) {
        self.target = target
        revision += 1
    }
}

extension EnvironmentValues {
    @Entry var workDevRequest: WorkDevRequest? = nil
}
#endif

/// What is selected in the Work detail pane (or pushed on iPhone).
private enum WorkSelection: Hashable {
    case work(WorkKey)
    case cycle(WorkLiveItem)
    case routines
    case upkeep
    case history
}

/// Work: one view of what every instance is doing on its own — Waiting for you, In progress, Stuck, Open, Scheduled,
/// Delivered (7 days), plus quiet links to Routines and Own upkeep.
/// Falls back cleanly to waiting items, open promises, and routines against servers without `/work`.
struct WorkScreen: View {
    let client: APIClient
    let openPage: (SidebarPin) -> Void
    let openThread: (ChatSelection) -> Void

    @Environment(AppModel.self) private var model
    @Environment(InstancesStore.self) private var instances
    @Environment(\.pageChrome) private var pageChrome
    @Environment(\.openURL) private var openURL
    #if os(macOS)
    @Environment(\.windowTitle) private var windowTitle
    #endif
    #if DEBUG
    @Environment(\.workDevRequest) private var devRequest
    #endif

    @State private var store: WorkStore
    @State private var selectedInstance: String?
    @State private var query = ""
    @State private var selection: WorkSelection?
    @State private var expandedSections: Set<WorkSectionKind> = []
    @State private var expandedInline: Set<String> = []
    @State private var ignoringOlder: Int?
    @State private var settingsItem: WaitingItem?
    @State private var paneWidth: CGFloat = 0
    @Environment(\.workVisit) private var workVisit
    @State private var appliedWorkVisit: WorkVisit?

    init(client: APIClient, openPage: @escaping (SidebarPin) -> Void,
         openThread: @escaping (ChatSelection) -> Void) {
        self.client = client
        self.openPage = openPage
        self.openThread = openThread
        _store = State(initialValue: WorkStore(client: client))
    }

    private struct VisitVisibility: Equatable {
        let visit: WorkVisit
        let hidden: Bool
    }

    private struct RefreshKey: Hashable {
        let store: ObjectIdentifier
        let loaded: Bool
        let instances: [String]
    }

    private var instanceNames: [String] { instances.instances.map(\.name) }

    private var activeInstance: String? {
        guard let selectedInstance, instanceNames.contains(selectedInstance) else { return nil }
        return selectedInstance
    }

    private var showInstance: Bool {
        instanceNames.count > 1 && activeInstance == nil
    }

    /// Side-by-side list + detail when the pane has room on Mac and iPad; stacked push on iPhone and narrow windows.
    private var showsSplit: Bool {
        #if os(macOS)
        paneWidth == 0 || paneWidth >= 700
        #else
        UIDevice.current.userInterfaceIdiom != .phone && paneWidth >= 700
        #endif
    }

    private var lastCycleLine: String? {
        let cycles = instanceNames.compactMap { name -> (String, Date)? in
            guard (activeInstance == nil || activeInstance == name), let date = store.lastCycles[name] else { return nil }
            return (name, date)
        }
        guard let first = cycles.first else { return nil }
        if showInstance {
            let stamps = cycles.map { "\($0.0) \(SidebarStamp.text($0.1))" }.joined(separator: " · ")
            return String(localized: "Last cycle: \(stamps)")
        }
        return String(localized: "Last cycle \(SidebarStamp.text(first.1))")
    }

    private var filteredNotices: [(instance: String, message: String)] {
        store.notices.keys.sorted()
            .filter { activeInstance == nil || activeInstance == $0 }
            .flatMap { name in (store.notices[name] ?? []).map { (name, $0) } }
    }

    private func loadState(_ source: WorkLoadSource = .all) -> WorkLoadState {
        store.state(instance: activeInstance, instances: instanceNames, source: source)
    }

    private var instanceListPending: Bool {
        !instances.listConfirmed && (activeInstance == nil || !instances.loaded) && instances.error == nil
    }

    private var instanceListError: String? {
        guard !instances.listConfirmed && (activeInstance == nil || !instances.loaded) else { return nil }
        return instances.error?.message
    }

    private func retryWork() async {
        await store.refresh(instances: instanceNames, manual: true)
    }

    private func showsRoutinesLink(_ sections: WorkSections) -> Bool {
        let state = loadState(.routines)
        return (!sections.routines.isEmpty || !sections.ownPromises.isEmpty || !filteredNotices.isEmpty)
            && (state.answered || store.hasCachedRoutines(instance: activeInstance, instances: instanceNames))
    }

    private var unfiledCount: Int { store.unfiledCount(for: activeInstance) }

    private func hasRows(_ sections: WorkSections) -> Bool {
        var visible = sections
        if !showsRoutinesLink(sections) {
            visible.routines = []
            visible.ownPromises = []
        }
        return !visible.isEmpty || unfiledCount > 0 || !filteredNotices.isEmpty
    }

    private func showsLoading(_ sections: WorkSections) -> Bool {
        let state = loadState()
        return !hasRows(sections) && instanceListError == nil && (instanceListPending || state.updating)
            && (!state.hasFailure || store.isRefreshing)
    }

    @ViewBuilder
    private func workStatus(_ sections: WorkSections) -> some View {
        let state = loadState()
        let rows = hasRows(sections)
        if rows && instanceListError == nil && (state.updating || (instanceListPending && !state.hasFailure)) {
            LoadUpdating()
        }
        if let message = instanceListError {
            LoadWarnings(failures: ["": message], showInstance: false) { await instances.refresh() }
        }
        if state.hasFailure {
            LoadWarnings(failures: state.failures, showInstance: showInstance, retry: retryWork)
        }
        if !rows && state.confirmed && !instanceListPending && instanceListError == nil {
            emptyState.frame(maxWidth: .infinity)
        }
    }

    @ScaledMetric(relativeTo: .body) private var iconWidth = Design.Space.s24

    private var filterInToolbar: Bool { showsSplit || paneWidth < 560 }

    private var hasQuestions: Bool {
        store.waiting.contains { $0.knownKind == .question }
    }

    var body: some View {
        let sections = store.sections(instance: activeInstance, query: query)
        Group {
            if showsSplit {
                HStack(spacing: 0) {
                    listColumn(sections)
                        .frame(minWidth: 300, idealWidth: 360, maxWidth: 420)
                    Divider()
                    detailColumn(sections)
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                }
            } else {
                #if os(iOS)
                listColumn(sections)
                    .navigationDestination(item: $selection) { chosen in
                        detailContent(chosen, sections: sections)
                    }
                #else
                if let chosen = selection {
                    VStack(spacing: 0) {
                        HStack {
                            Button {
                                selection = nil
                            } label: {
                                Label("Work", systemImage: "chevron.left")
                            }
                            .buttonStyle(.plain)
                            .foregroundStyle(Color.brand)
                            Spacer()
                        }
                        .padding(.horizontal, Design.Space.gutter)
                        .padding(.vertical, Design.Space.s8)
                        Divider()
                        detailContent(chosen, sections: sections)
                            .frame(maxWidth: .infinity, maxHeight: .infinity)
                    }
                } else {
                    listColumn(sections)
                }
                #endif
            }
        }
        .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { paneWidth = $0 }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Color.canvas)
        #if os(macOS)
        .navigationTitle(windowTitle ?? String(localized: "Work"))
        .pageActions(title: String(localized: "Work")) {
            toolbarControls(sections)
        }
        .modifier(WorkToolbarSearch(active: pageChrome == .window, query: $query))
        #else
        .navigationTitle("Work")
        .navigationBarTitleDisplayMode(.inline)
        .uxSearchable(text: $query, prompt: Text("Search work"))
        .toolbar {
            ToolbarItemGroup(placement: .primaryAction) {
                toolbarControls(sections)
            }
        }
        #endif
        .sheet(item: $settingsItem, onDismiss: {
            Task {
                await store.refresh(instances: instanceNames, manual: true)
                await instances.refresh()
            }
        }) { item in
            if let name = item.instance {
                InstanceSettingsView(store: instances.settings(name), services: instances.services,
                                     initialPane: item.knownKind == .login ? .keys : .access)
                    .staysThroughQuit()
            }
        }
        .alert("Action failed", isPresented: Binding(
            get: { store.actionError != nil },
            set: { if !$0 { store.actionError = nil } }
        )) {
            Button("OK", role: .cancel) {}
        } message: {
            Text(store.actionError ?? "")
        }
        .onChange(of: VisitVisibility(visit: workVisit, hidden: pageChrome == .hidden), initial: true) { old, new in
            guard !new.hidden else { return }
            if appliedWorkVisit != new.visit {
                appliedWorkVisit = new.visit
                selectedInstance = new.visit.instance
                query = ""
                selection = nil
                store.clearDetail()
            } else if old.hidden && !new.hidden {
                // Returning through the tab strip has no chat-specific filter request.
                selectedInstance = nil
                query = ""
            }
        }
        .onChange(of: selection) {
            if case .work = selection { return }
            store.clearDetail()
        }
        .onChange(of: store.detailKey) { old, new in
            if let old, let new, selection == .work(old) {
                selection = .work(new)
            }
        }
        .task(id: selection) {
            guard case .work(let key) = selection else { return }
            if store.detailKey != key || store.detailRead.isPending(hasRows: false) {
                await store.loadDetail(key)
            }
            if !Task.isCancelled, selection == .work(key),
               let resolved = store.detailKey, resolved != key {
                selection = .work(resolved)
            }
        }
        .onChange(of: ObjectIdentifier(client)) {
            selection = nil
            store = WorkStore(client: client)
        }
        .onChange(of: instanceNames) { _, names in
            if let selectedInstance, !names.contains(selectedInstance) {
                self.selectedInstance = nil
            }
        }
        #if DEBUG
        .onChange(of: devRequest?.revision ?? 0, initial: true) {
            applyDevRequest(sections: store.sections(instance: activeInstance, query: query))
        }
        .onChange(of: store.loaded) {
            applyDevRequest(sections: store.sections(instance: activeInstance, query: query))
        }
        #endif
        // Kept behind another tab, it waits; shown again, it refreshes right away.
        .task(id: pageChrome == .hidden
              ? nil
              : RefreshKey(store: ObjectIdentifier(store), loaded: instances.loaded, instances: instanceNames)) {
            guard pageChrome != .hidden else { return }
            let names = instanceNames
            guard instances.loaded || !names.isEmpty else { return }
            while !Task.isCancelled {
                await store.refresh(instances: names)
                do { try await Task.sleep(for: .seconds(15)) } catch { break }
            }
        }
    }

    @ViewBuilder
    private func toolbarControls(_ sections: WorkSections) -> some View {
        Menu {
            if filterInToolbar && instanceNames.count > 1 {
                instanceMenu
            }
            if sections.changedCount > 0 {
                Button("Mark All as Seen") {
                    Task { await store.markAllSeen(instance: activeInstance, query: query) }
                }
            }
            if hasQuestions {
                Button("Ignore Questions Older Than a Day") { ignoringOlder = 1 }
                Button("Ignore Questions Older Than a Week") { ignoringOlder = 7 }
                Divider()
                Button("Ignore All Questions", role: .destructive) { ignoringOlder = 0 }
            }
        } label: {
            Label("Work Actions", systemImage: "ellipsis.circle")
        }
        .confirmationDialog(
            WaitingLabels.ignoreTitle(ignoringOlder ?? 0),
            isPresented: Binding(get: { ignoringOlder != nil }, set: { if !$0 { ignoringOlder = nil } }),
            titleVisibility: .visible
        ) {
            Button("Ignore", role: .destructive) {
                guard let days = ignoringOlder else { return }
                ignoringOlder = nil
                Task {
                    await store.ignoreWaiting(.olderThan(days: days))
                    await instances.refresh()
                }
            }
        } message: {
            Text("They leave this list and their chats. The instance is not told; the questions stay in the chat history.")
        }
        Button {
            Task {
                await store.refresh(instances: instanceNames, manual: true)
                await instances.refresh()
            }
        } label: {
            Label("Refresh", systemImage: "arrow.clockwise")
        }
        .help("Refresh work")
    }

    // MARK: - List Column

    @ViewBuilder
    private func listColumn(_ sections: WorkSections) -> some View {
        VStack(spacing: 0) {
            headerBar(sections)
            if let lastCycleLine {
                Text(lastCycleLine)
                    .font(.footnote)
                    .foregroundStyle(Color.textSecondary)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, Design.Space.gutter)
                    .padding(.top, Design.Space.s8)
            }
            if let error = store.groupError {
                WorkGroupErrorRow(error: error, dismiss: store.dismissGroupError)
                    .padding(.horizontal, Design.Space.gutter)
            }
            #if os(iOS)
            iosList(sections)
            #else
            macScrollList(sections)
            #endif
        }
        .uxScreen("work")
        .background(Color.canvas)
    }

    @ViewBuilder
    private func headerBar(_ sections: WorkSections) -> some View {
        let showHeaderLine = sections.changedCount > 0
        let showFilter = instanceNames.count > 1 && !filterInToolbar
        let showInlineSearch: Bool = {
            #if os(macOS)
            pageChrome == .bar
            #else
            false
            #endif
        }()
        if showHeaderLine || showFilter || showInlineSearch {
            VStack(alignment: .leading, spacing: Design.Space.s8) {
                HStack(alignment: .firstTextBaseline, spacing: Design.Space.s8) {
                    if showHeaderLine {
                        Text(sections.changedCount == 1
                             ? "1 changed since you last looked"
                             : "\(sections.changedCount) changed since you last looked")
                            .font(.footnote)
                            .lineLimit(1)
                            .minimumScaleFactor(0.8)
                            .foregroundStyle(Color.textSecondary)
                        Spacer(minLength: Design.Space.s8)
                        Button("Mark All as Seen") {
                            Task { await store.markAllSeen(instance: activeInstance, query: query) }
                        }
                        .buttonStyle(.plain)
                        .font(.footnote.weight(.medium))
                        .foregroundStyle(Color.brand)
                        .fixedSize()
                        .accessibilityLabel("Mark all as seen")
                    } else if showFilter {
                        Spacer(minLength: 0)
                    }
                    if showFilter {
                        instanceMenu.font(.footnote).controlSize(.small)
                    }
                }
                #if os(macOS)
                if showInlineSearch {
                    TextField("Search work", text: $query)
                        .textFieldStyle(.roundedBorder)
                        .controlSize(.small)
                }
                #endif
            }
            .padding(.horizontal, Design.Space.gutter)
            .padding(.vertical, Design.Space.s12)
            Divider()
        }
    }

    private var instanceMenu: some View {
        Menu {
            Button {
                selectedInstance = nil
            } label: {
                if activeInstance == nil { Label("All Instances", systemImage: "checkmark") }
                else { Text("All Instances") }
            }
            Divider()
            ForEach(instanceNames, id: \.self) { name in
                Button {
                    selectedInstance = name
                } label: {
                    if activeInstance == name { Label(name, systemImage: "checkmark") }
                    else { Text(name) }
                }
            }
        } label: {
            Text(activeInstance ?? String(localized: "All Instances")).lineLimit(1)
        }
        .accessibilityLabel("Instance filter")
        .accessibilityValue(activeInstance ?? String(localized: "All Instances"))
    }

    private var emptyState: some View {
        ContentUnavailableView(
            query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                ? "Nothing Under Way"
                : "No Matches",
            systemImage: "checklist",
            description: Text(query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                              ? "Things your instances are working on, waiting on you for, or have scheduled appear here."
                              : "No work matches your search.")
        )
    }

    #if os(iOS)
    private func iosList(_ sections: WorkSections) -> some View {
        List {
            workStatus(sections)
                .listRowInsets(EdgeInsets(top: 2, leading: 12, bottom: 2, trailing: 12))
                .listRowBackground(Color.clear)
                .listRowSeparator(.hidden)
            if unfiledCount > 0 {
                Text("\(unfiledCount) cycles still being sorted")
                    .font(.footnote).foregroundStyle(Color.textSecondary)
            }
            ForEach(Array(filteredNotices.enumerated()), id: \.offset) { _, notice in
                Text(showInstance ? "\(notice.instance): \(notice.message)" : notice.message)
                    .font(.footnote).foregroundStyle(Color.textSecondary)
            }
            waitingSection("Waiting for you", rows: sections.waiting, section: .waiting)
            waitingSection("Meetings to name or file", rows: sections.meetings, section: .meetings)
            waitsSection(sections.waits)
            if sections.inProgressCount > 0 {
                let shownLive = capped(sections.liveUnfiled, section: .inProgress)
                let remainingBudget = expandedSections.contains(.inProgress)
                    ? sections.inProgress.count
                    : max(0, WorkPage.sectionPreviewLimit - shownLive.count)
                let shownWorks = Array(sections.inProgress.prefix(remainingBudget))
                Section {
                    ForEach(shownLive) { live in
                        liveUnfiledRow(live)
                            .listRowInsets(EdgeInsets(top: 2, leading: 12, bottom: 2, trailing: 12))
                            .listRowBackground(Color.clear)
                            .listRowSeparator(.hidden)
                    }
                    ForEach(shownWorks) { entry in
                        workRowView(entry, kind: .inProgress)
                            .listRowInsets(EdgeInsets(top: 2, leading: 12, bottom: 2, trailing: 12))
                            .listRowBackground(Color.clear)
                            .listRowSeparator(.hidden)
                    }
                    if sections.inProgressCount > shownLive.count + shownWorks.count {
                        showAllButton(total: sections.inProgressCount, section: .inProgress)
                            .listRowBackground(Color.clear)
                            .listRowSeparator(.hidden)
                    }
                } header: {
                    sectionHeader("In progress", count: sections.inProgressCount)
                }
            }
            if sections.stuckCount > 0 {
                let shownWorks = capped(sections.stuckWorks, section: .stuck)
                let remainingBudget = expandedSections.contains(.stuck)
                    ? sections.failingRoutines.count
                    : max(0, WorkPage.sectionPreviewLimit - shownWorks.count)
                let shownJobs = Array(sections.failingRoutines.prefix(remainingBudget))
                Section {
                    ForEach(shownWorks) { entry in
                        workRowView(entry, kind: .stuck)
                            .listRowInsets(EdgeInsets(top: 2, leading: 12, bottom: 2, trailing: 12))
                            .listRowBackground(Color.clear)
                            .listRowSeparator(.hidden)
                    }
                    ForEach(shownJobs) { item in
                        inlineJobRow(item)
                            .listRowInsets(EdgeInsets(top: 2, leading: 12, bottom: 2, trailing: 12))
                            .listRowBackground(Color.clear)
                            .listRowSeparator(.hidden)
                    }
                    if sections.stuckCount > shownWorks.count + shownJobs.count {
                        showAllButton(total: sections.stuckCount, section: .stuck)
                            .listRowBackground(Color.clear)
                            .listRowSeparator(.hidden)
                    }
                } header: {
                    sectionHeader("Stuck", count: sections.stuckCount)
                }
            }
            if !sections.open.isEmpty {
                let shown = capped(sections.open, section: .open)
                Section {
                    ForEach(shown) { entry in
                        workRowView(entry, kind: .open)
                            .listRowInsets(EdgeInsets(top: 2, leading: 12, bottom: 2, trailing: 12))
                            .listRowBackground(Color.clear)
                            .listRowSeparator(.hidden)
                    }
                    if sections.open.count > shown.count {
                        showAllButton(total: sections.open.count, section: .open)
                            .listRowBackground(Color.clear)
                            .listRowSeparator(.hidden)
                    }
                } header: {
                    sectionHeader("Open", count: sections.open.count)
                }
            }
            if !sections.scheduled.isEmpty {
                let shown = capped(sections.scheduled, section: .scheduled)
                Section {
                    ForEach(shown) { entry in
                        workRowView(entry, kind: .scheduled)
                            .listRowInsets(EdgeInsets(top: 2, leading: 12, bottom: 2, trailing: 12))
                            .listRowBackground(Color.clear)
                            .listRowSeparator(.hidden)
                    }
                    if sections.scheduled.count > shown.count {
                        showAllButton(total: sections.scheduled.count, section: .scheduled)
                            .listRowBackground(Color.clear)
                            .listRowSeparator(.hidden)
                    }
                } header: {
                    sectionHeader("Scheduled", count: sections.scheduled.count)
                }
            }
            if !sections.delivered.isEmpty {
                let shown = capped(sections.delivered, section: .delivered)
                Section {
                    ForEach(shown) { entry in
                        workRowView(entry, kind: .delivered)
                            .listRowInsets(EdgeInsets(top: 2, leading: 12, bottom: 2, trailing: 12))
                            .listRowBackground(Color.clear)
                            .listRowSeparator(.hidden)
                    }
                    if sections.delivered.count > shown.count {
                        showAllButton(total: sections.delivered.count, section: .delivered)
                            .listRowBackground(Color.clear)
                            .listRowSeparator(.hidden)
                    }
                } header: {
                    sectionHeader("Delivered", count: sections.delivered.count)
                }
            }
            if !sections.fallbackPromises.isEmpty {
                Section {
                    ForEach(sections.fallbackPromises) { item in
                        inlinePromiseRow(item)
                            .listRowInsets(EdgeInsets(top: 2, leading: 12, bottom: 2, trailing: 12))
                            .listRowBackground(Color.clear)
                            .listRowSeparator(.hidden)
                    }
                } header: {
                    sectionHeader("Promises", count: sections.fallbackPromises.count)
                }
            }
            if hasRows(sections) || loadState().confirmed {
                Section {
                    quietFooterRows(sections)
                        .listRowInsets(EdgeInsets(top: 2, leading: 12, bottom: 2, trailing: 12))
                        .listRowBackground(Color.clear)
                        .listRowSeparator(.hidden)
                }
            }
        }
        .listStyle(.plain)
        .listSectionSpacing(0)
        .environment(\.defaultMinListHeaderHeight, 1)
        .scrollContentBackground(.hidden)
        .overlay {
            if showsLoading(sections) { LoadPending("Loading work…").allowsHitTesting(false) }
        }
        .refreshable {
            UXLog.shared.record(.control, "refresh", at: UXPlace(file: #fileID, line: #line, function: #function))
            await store.refresh(instances: instanceNames, manual: true)
            await instances.refresh()
        }
    }
    #else
    private func macScrollList(_ sections: WorkSections) -> some View {
        ScrollView {
            VStack(alignment: .leading, spacing: Design.Space.s16) {
                workStatus(sections)
                ForEach(Array(filteredNotices.enumerated()), id: \.offset) { _, notice in
                    Text(showInstance ? "\(notice.instance): \(notice.message)" : notice.message)
                        .font(.footnote).foregroundStyle(Color.textSecondary)
                }
                if unfiledCount > 0 {
                    Text("\(unfiledCount) cycles still being sorted")
                        .font(.footnote).foregroundStyle(Color.textSecondary)
                }
                waitingSection("Waiting for you", rows: sections.waiting, section: .waiting)
                waitingSection("Meetings to name or file", rows: sections.meetings, section: .meetings)
                waitsSection(sections.waits)
                if sections.inProgressCount > 0 {
                    let shownLive = capped(sections.liveUnfiled, section: .inProgress)
                    let remainingBudget = expandedSections.contains(.inProgress)
                        ? sections.inProgress.count
                        : max(0, WorkPage.sectionPreviewLimit - shownLive.count)
                    let shownWorks = Array(sections.inProgress.prefix(remainingBudget))
                    macSection("In progress", count: sections.inProgressCount) {
                        ForEach(shownLive) { live in liveUnfiledRow(live) }
                        ForEach(shownWorks) { entry in workRowView(entry, kind: .inProgress) }
                        if sections.inProgressCount > shownLive.count + shownWorks.count {
                            showAllButton(total: sections.inProgressCount, section: .inProgress)
                        }
                    }
                }
                if sections.stuckCount > 0 {
                    let shownWorks = capped(sections.stuckWorks, section: .stuck)
                    let remainingBudget = expandedSections.contains(.stuck)
                        ? sections.failingRoutines.count
                        : max(0, WorkPage.sectionPreviewLimit - shownWorks.count)
                    let shownJobs = Array(sections.failingRoutines.prefix(remainingBudget))
                    macSection("Stuck", count: sections.stuckCount) {
                        ForEach(shownWorks) { entry in workRowView(entry, kind: .stuck) }
                        ForEach(shownJobs) { item in inlineJobRow(item) }
                        if sections.stuckCount > shownWorks.count + shownJobs.count {
                            showAllButton(total: sections.stuckCount, section: .stuck)
                        }
                    }
                }
                if !sections.open.isEmpty {
                    let shown = capped(sections.open, section: .open)
                    macSection("Open", count: sections.open.count) {
                        ForEach(shown) { entry in workRowView(entry, kind: .open) }
                        if sections.open.count > shown.count {
                            showAllButton(total: sections.open.count, section: .open)
                        }
                    }
                }
                if !sections.scheduled.isEmpty {
                    let shown = capped(sections.scheduled, section: .scheduled)
                    macSection("Scheduled", count: sections.scheduled.count) {
                        ForEach(shown) { entry in workRowView(entry, kind: .scheduled) }
                        if sections.scheduled.count > shown.count {
                            showAllButton(total: sections.scheduled.count, section: .scheduled)
                        }
                    }
                }
                if !sections.delivered.isEmpty {
                    let shown = capped(sections.delivered, section: .delivered)
                    macSection("Delivered", count: sections.delivered.count) {
                        ForEach(shown) { entry in workRowView(entry, kind: .delivered) }
                        if sections.delivered.count > shown.count {
                            showAllButton(total: sections.delivered.count, section: .delivered)
                        }
                    }
                }
                if !sections.fallbackPromises.isEmpty {
                    macSection("Promises", count: sections.fallbackPromises.count) {
                        ForEach(sections.fallbackPromises) { item in inlinePromiseRow(item) }
                    }
                }
                if hasRows(sections) || loadState().confirmed {
                    VStack(alignment: .leading, spacing: Design.Space.s4) {
                        quietFooterRows(sections)
                    }
                    .padding(.top, Design.Space.s8)
                }
            }
            .padding(Design.Space.gutter)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .overlay {
            if showsLoading(sections) { LoadPending("Loading work…").allowsHitTesting(false) }
        }
        .refreshable {
            UXLog.shared.record(.control, "refresh", at: UXPlace(file: #fileID, line: #line, function: #function))
            await store.refresh(instances: instanceNames, manual: true)
            await instances.refresh()
        }
    }

    private func macSection<Content: View>(
        _ title: LocalizedStringKey, count: Int, table: String? = nil, @ViewBuilder content: () -> Content
    ) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            sectionHeader(title, count: count, table: table)
            VStack(alignment: .leading, spacing: 2) {
                content()
            }
        }
    }

    #endif

    @ViewBuilder
    private func waitingSection(_ title: LocalizedStringKey, rows: [WorkWaitingRow],
                                section: WorkSectionKind) -> some View {
        if !rows.isEmpty {
            #if os(iOS)
            Section {
                waitingSectionRows(rows, section: section)
            } header: {
                sectionHeader(title, count: rows.count)
            }
            #else
            macSection(title, count: rows.count) {
                waitingSectionRows(rows, section: section)
            }
            #endif
        }
    }

    @ViewBuilder
    private func waitingSectionRows(_ rows: [WorkWaitingRow], section: WorkSectionKind) -> some View {
        let shown = capped(rows, section: section)
        ForEach(shown) { row in
            waitingRowView(row)
                #if os(iOS)
                .listRowInsets(EdgeInsets(top: 2, leading: 12, bottom: 2, trailing: 12))
                .listRowBackground(Color.clear)
                .listRowSeparator(.hidden)
                .swipeActions(edge: .trailing) {
                    if case .item(let item, _) = row, let ignore = waitingActions(for: item).ignore {
                        Button(WaitingLabels.ignoreActionTitle(item), systemImage: "xmark.circle", role: .destructive, action: ignore)
                    }
                }
                .swipeActions(edge: .leading) {
                    if case .item(let item, _) = row, let review = waitingActions(for: item).review {
                        Button("Review…", systemImage: "checkmark.seal", action: review)
                            .tint(Color.brand)
                    }
                }
                #endif
        }
        if rows.count > shown.count {
            showAllButton(total: rows.count, section: section)
                #if os(iOS)
                .listRowBackground(Color.clear)
                .listRowSeparator(.hidden)
                #endif
        }
    }

    @ViewBuilder
    private func waitsSection(_ rows: [WorkWaitItem]) -> some View {
        if !rows.isEmpty {
            #if os(iOS)
            Section {
                waitRows(rows)
            } header: {
                sectionHeader("Waiting for others", count: rows.count, table: "Waits")
            }
            #else
            macSection("Waiting for others", count: rows.count, table: "Waits") {
                waitRows(rows)
            }
            #endif
        }
    }

    @ViewBuilder
    private func waitRows(_ rows: [WorkWaitItem]) -> some View {
        let shown = capped(rows, section: .waits)
        ForEach(shown) { item in
            WorkWaitRow(
                wait: item.wait,
                instance: showInstance ? item.instance : nil,
                open: item.wait.cid.map { cid in
                    { openThread(ChatSelection(item.instance, WorkChat(cid: cid).ref)) }
                },
                close: { Task { await store.closeWait(item.key) } }
            )
            #if os(iOS)
            .listRowInsets(EdgeInsets(top: 2, leading: 12, bottom: 2, trailing: 12))
            .listRowBackground(Color.clear)
            .listRowSeparator(.hidden)
            #endif
        }
        if rows.count > shown.count {
            showAllButton(total: rows.count, section: .waits)
                #if os(iOS)
                .listRowBackground(Color.clear)
                .listRowSeparator(.hidden)
                #endif
        }
    }

    private func sectionHeader(_ title: LocalizedStringKey, count: Int, table: String? = nil) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: Design.Space.s8) {
            Text(title, tableName: table)
                .font(.footnote.weight(.semibold))
                .foregroundStyle(Color.textSecondary)
            Text("\(count)")
                .font(Design.Text.metadata)
                .foregroundStyle(Color.textTertiary)
        }
        .padding(.horizontal, Design.Space.s8)
        .listRowInsets(EdgeInsets(top: Design.Space.s8, leading: 12, bottom: 0, trailing: 12))
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(.isHeader)
    }

    private func capped<T>(_ rows: [T], section: WorkSectionKind) -> [T] {
        expandedSections.contains(section) ? rows : Array(rows.prefix(WorkPage.sectionPreviewLimit))
    }

    private func showAllButton(total: Int, section: WorkSectionKind) -> some View {
        Button("Show all \(total)") {
            expandedSections.insert(section)
        }
        .buttonStyle(.plain)
        .font(.footnote.weight(.medium))
        .foregroundStyle(Color.brand)
        .padding(.horizontal, Design.Space.s8)
        .padding(.vertical, Design.Space.s4)
    }

    // MARK: - Rows

    @ViewBuilder
    private func waitingRowView(_ row: WorkWaitingRow) -> some View {
        switch row {
        case .item(let item, let work):
            let isSelected = work.map { selection == .work($0.key) } ?? false
            WaitingItemRow(
                item: item,
                work: work,
                showInstance: showInstance,
                selected: isSelected,
                actions: waitingActions(for: item, linkedWork: work)
            )
        case .work(let entry):
            workRowView(entry, kind: .waiting)
        }
    }

    private func liveUnfiledRow(_ live: WorkLiveItem) -> some View {
        let goal = live.goal.isEmpty ? String(localized: "Choosing what to do") : live.goal
        let stamp = live.paused ? String(localized: "paused") : String(localized: "now")
        let status = live.paused ? String(localized: "in progress, paused") : String(localized: "in progress now")
        let isSelected = switch selection {
        case .work(let key): live.workKey == key
        case .cycle(let item): live.isSameCycle(as: item)
        default: false
        }
        return Button {
            selectLive(live)
        } label: {
            HStack(alignment: .firstTextBaseline, spacing: Design.Space.s8) {
                workGlyph(kind: .inProgress, paused: live.paused)
                    .frame(width: iconWidth)
                    .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 2) {
                    Text(verbatim: goal)
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(Color.textPrimary)
                        .lineLimit(1)
                    if showInstance {
                        Text(live.instance)
                            .font(.footnote)
                            .foregroundStyle(Color.textSecondary)
                            .lineLimit(1)
                    }
                }
                Spacer(minLength: Design.Space.s8)
                Text(stamp)
                    .font(Design.Text.metadata)
                    .foregroundStyle(Color.textSecondary)
                    .fixedSize()
            }
            .padding(Design.Space.s8)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous)
                    .fill(isSelected ? Color.rowSelected : Color.clear)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityElement(children: .combine)
        .accessibilityLabel("\(goal), \(status)\(showInstance ? ", \(live.instance)" : "")")
        .accessibilityHint(live.workKey == nil ? "Shows cycle details" : "Shows work details")
        .accessibilityAddTraits(isSelected ? .isSelected : [])
    }

    private func workRowView(_ entry: WorkEntry, kind: WorkSectionKind) -> some View {
        let isSelected = selection == .work(entry.key)
        let canClose = entry.row.closable && (kind == .stuck || kind == .open || kind == .delivered)
        let subtitle = workSubtitle(entry, kind: kind)
        let stamp = workStamp(entry, kind: kind)
        let a11y = [
            entry.row.displayTitle,
            subtitle,
            stamp,
            entry.row.changed ? String(localized: "changed since you last looked") : nil,
        ].compactMap { $0?.isEmpty == false ? $0 : nil }.joined(separator: ", ")

        return Button {
            selectWork(entry.key)
        } label: {
            HStack(alignment: .firstTextBaseline, spacing: Design.Space.s8) {
                workGlyph(kind: kind, paused: entry.paused)
                    .frame(width: iconWidth, alignment: .center)
                    .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 2) {
                    Text(verbatim: entry.row.displayTitle)
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(Color.textPrimary)
                        .lineLimit(1)
                    if !subtitle.isEmpty {
                        Text(verbatim: subtitle)
                            .font(.footnote)
                            .foregroundStyle(Color.textSecondary)
                            .lineLimit(1)
                    }
                }
                Spacer(minLength: Design.Space.s8)
                HStack(spacing: 6) {
                    if let stamp {
                        Text(stamp)
                            .font(Design.Text.metadata)
                            .foregroundStyle(Color.textSecondary)
                            .fixedSize()
                    }
                    if entry.row.changed {
                        Circle()
                            .fill(Color.brand)
                            .frame(width: 7, height: 7)
                            .accessibilityHidden(true)
                    }
                }
            }
            .padding(Design.Space.s8)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous)
                    .fill(isSelected ? Color.rowSelected : Color.clear)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(a11y)
        .accessibilityHint("Shows work details")
        .accessibilityAddTraits(isSelected ? .isSelected : [])
        .contextMenu {
            if canClose {
                Button("Done", systemImage: "checkmark.circle") {
                    closeWork(entry)
                }
            }
        }
        .accessibilityActions {
            if canClose {
                Button("Done") { closeWork(entry) }
            }
        }
        #if os(iOS)
        .swipeActions(edge: .trailing) {
            if canClose {
                Button("Done", systemImage: "checkmark.circle") {
                    closeWork(entry)
                }
                .tint(Color.brand)
            }
        }
        #endif
    }

    @ViewBuilder
    private func workGlyph(kind: WorkSectionKind, paused: Bool) -> some View {
        switch kind {
        case .waiting, .meetings, .waits:
            Circle().fill(Color.warning).frame(width: 7, height: 7)
        case .inProgress:
            if paused {
                Image(systemName: "pause.fill").font(.caption).foregroundStyle(Color.textSecondary)
            } else {
                ProgressView().controlSize(.mini)
            }
        case .stuck:
            Image(systemName: "exclamationmark.triangle.fill")
                .font(.caption)
                .foregroundStyle(Color.danger)
        case .open:
            Circle().strokeBorder(Color.textSecondary, lineWidth: 1).frame(width: 7, height: 7)
        case .scheduled:
            Image(systemName: "clock")
                .font(.caption)
                .foregroundStyle(Color.textSecondary)
        case .delivered:
            Image(systemName: "checkmark")
                .font(.caption.weight(.semibold))
                .foregroundStyle(Color.brand)
        }
    }

    private func workSubtitle(_ entry: WorkEntry, kind: WorkSectionKind) -> String {
        var parts: [String] = []
        if kind == .open, let at = entry.row.at {
            parts.append(String(localized: "last update \(SidebarStamp.text(at))"))
        }
        if showInstance { parts.append(entry.instance) }
        if let group = entry.row.group { parts.append(group.name) }
        if kind == .inProgress, entry.liveGoal == "" {
            parts.append(String(localized: "Choosing what to do"))
        } else if !entry.row.change.isEmpty {
            parts.append(entry.row.change)
        } else if let goal = entry.liveGoal, !goal.isEmpty {
            parts.append(goal)
        } else if kind == .scheduled, let nextText = entry.row.next?.text, !nextText.isEmpty {
            parts.append(nextText)
        }
        return parts.joined(separator: " · ")
    }

    private func workStamp(_ entry: WorkEntry, kind: WorkSectionKind) -> String? {
        if kind == .inProgress { return entry.paused ? String(localized: "paused") : String(localized: "now") }
        if kind == .open { return nil }
        if kind == .scheduled, let next = entry.row.next, let when = WorkStamp.upcoming(next) { return when }
        if kind == .delivered, let at = entry.row.deliveredAt ?? entry.row.at { return SidebarStamp.text(at) }
        if let at = entry.row.at { return SidebarStamp.text(at) }
        return nil
    }

    private func inlineJobRow(_ item: WorkJobItem) -> some View {
        let isExpanded = expandedInline.contains(item.id)
        return Button {
            if isExpanded { expandedInline.remove(item.id) } else { expandedInline.insert(item.id) }
        } label: {
            JobRow(job: item.job, instance: showInstance ? item.instance : nil, expanded: isExpanded)
                .padding(.horizontal, Design.Space.s8)
        }
        .buttonStyle(.plain)
        .accessibilityHint(isExpanded ? "Hides the details" : "Shows the details")
        .workGroupActions(store: store, instance: item.instance, work: "job:\(item.job.plugin)",
                          current: item.job.group, expanded: isExpanded)
    }

    private func inlinePromiseRow(_ item: WorkPromiseItem) -> some View {
        let isExpanded = expandedInline.contains(item.id)
        return Button {
            if isExpanded { expandedInline.remove(item.id) } else { expandedInline.insert(item.id) }
        } label: {
            PromiseRow(promise: item.promise, instance: showInstance ? item.instance : nil, expanded: isExpanded)
                .padding(.horizontal, Design.Space.s8)
        }
        .buttonStyle(.plain)
        .accessibilityHint(isExpanded ? "Hides the details" : "Shows the details")
        .workGroupActions(store: store, instance: item.instance, work: "promise:\(item.promise.id)",
                          current: item.promise.group, expanded: isExpanded)
    }

    @ViewBuilder
    private func quietFooterRows(_ sections: WorkSections) -> some View {
        if showsRoutinesLink(sections) {
            let count = sections.routines.count
            let failing = sections.failingRoutines.count
            let summary: String = {
                guard loadState(.routines).confirmed, !instanceListPending, instanceListError == nil else {
                    return String(localized: "Routines")
                }
                let noun = count == 1 ? String(localized: "1 routine") : String(localized: "\(count) routines")
                if failing > 0 { return String(localized: "\(noun), \(failing) failing") }
                return count > 0 ? String(localized: "\(noun), all others fine") : String(localized: "Routines")
            }()
            quietLinkRow(summary, selected: selection == .routines) {
                selection = .routines
            }
        }
        if sections.upkeepCount > 0 || !sections.upkeep.isEmpty {
            let count = max(sections.upkeepCount, sections.upkeep.count)
            let label = count == 1
                ? String(localized: "Own upkeep: 1 task since yesterday")
                : String(localized: "Own upkeep: \(count) tasks since yesterday")
            quietLinkRow(label, selected: selection == .upkeep) {
                selection = .upkeep
            }
        }
        quietLinkRow("All work", selected: selection == .history) {
            selection = .history
        }
    }

    private func quietLinkRow(_ title: String, selected: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: Design.Space.s4) {
                Text(title)
                    .font(.footnote)
                    .foregroundStyle(Color.textSecondary)
                Image(systemName: "chevron.right")
                    .font(.caption2)
                    .foregroundStyle(Color.textTertiary)
                    .accessibilityHidden(true)
                Spacer(minLength: 0)
            }
            .padding(.horizontal, Design.Space.s8)
            .padding(.vertical, Design.Space.s8)
            .background(
                RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous)
                    .fill(selected ? Color.rowSelected : Color.clear)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(selected ? .isSelected : [])
    }

    // MARK: - Detail Column

    @ViewBuilder
    private func detailColumn(_ sections: WorkSections) -> some View {
        if let selection {
            detailContent(selection, sections: sections)
        } else {
            ContentUnavailableView(
                "Select a Work",
                systemImage: "checklist",
                description: Text("Choose a work from the list to see why it exists, what changed, and its results.")
            )
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }

    @ViewBuilder
    private func detailContent(_ chosen: WorkSelection, sections: WorkSections) -> some View {
        switch chosen {
        case .work(let key):
            let linkedWaiting = store.waiting.filter {
                $0.instanceWaits && $0.instance == key.instance && $0.work?.id == key.id
            }
            WorkDetailView(
                key: key,
                store: store,
                showInstance: showInstance,
                waitingItems: linkedWaiting,
                openPage: openPage,
                openThread: openThread,
                waitingActions: { waitingActions(for: $0, linkedWork: nil) },
                onMerged: { target in
                    if selection == .work(key) { selection = .work(target) }
                },
                onStopped: {
                    if selection == .work(key) { selection = nil }
                },
                isSelected: { selection == .work(key) && pageChrome != .hidden }
            )
            .id(key)
        case .cycle(let item):
            WorkCycleDetailView(item: item, store: store, showInstance: showInstance, showWork: selectWork)
                .id(item)
        case .routines:
            WorkRoutinesView(store: store, routines: sections.routines, ownPromises: sections.ownPromises,
                             notices: filteredNotices, showInstance: showInstance, load: loadState(.routines),
                             inventoryPending: instanceListPending, inventoryError: instanceListError,
                             retry: retryWork, retryInventory: instances.refresh)
        case .upkeep:
            WorkUpkeepView(rows: sections.upkeep, totalCount: sections.upkeepCount, showInstance: showInstance,
                           load: loadState(.upkeep), inventoryPending: instanceListPending, inventoryError: instanceListError,
                           retry: retryWork, retryInventory: instances.refresh)
        case .history:
            WorkHistoryView(store: store, instances: activeInstance.map { [$0] } ?? instanceNames,
                            inventoryPending: instanceListPending, inventoryError: instanceListError,
                            retryInventory: instances.refresh, open: { selectWork($0.key) })

        }
    }

    // MARK: - Actions

    private func selectLive(_ item: WorkLiveItem) {
        if let key = item.workKey {
            selectWork(key)
        } else {
            selection = .cycle(item)
        }
    }

    private func selectWork(_ key: WorkKey) {
        if selection != .work(key) {
            store.clearDetail()
            selection = .work(key)
        }
    }

    private func closeWork(_ entry: WorkEntry) {
        let key = entry.key
        Task {
            if await store.done(key), selection == .work(key) {
                selection = nil
            }
        }
    }

    private func waitingActions(for item: WaitingItem, linkedWork: WorkEntry? = nil) -> WaitingRowActions {
        let openWork: (() -> Void)? = linkedWork.map { entry in
            { selectWork(entry.key) }
        }
        let openDestination: (() -> Void)? = {
            switch item.knownKind {
            case .approval:
                return { model.openApproval = item.itemID }
            case .meeting:
                return { model.openMeeting = item.itemID }
            case .contact:
                return { model.openContacts = true }
            case .login, .ssh:
                guard item.instance != nil else { return nil }
                return { settingsItem = item }
            case .question:
                guard let chat = item.chat else { return nil }
                return {
                    if let key = item.key { model.openQuestion = QuestionFocus(chat: chat, key: key) }
                    model.openChat = chat
                }
            case .ask:
                guard let chat = item.chat else { return nil }
                return { model.openChat = chat }
            case .draft:
                return { openURL(WaitingLabels.gmailDraftsURL) }
            case .reminder, nil:
                return nil
            }
        }()

        let review = item.knownKind == .approval ? openDestination : nil

        let ignore: (() -> Void)? = switch item.knownKind {
        case .question:
            {
                Task {
                    await store.ignoreWaiting(.questions([item.itemID]))
                    await instances.refresh()
                }
            }
        case .meeting where (item.voices ?? 0) > 0, .ask, .draft:
            {
                Task {
                    await store.ignoreWaiting(.items([item.id]))
                    await instances.refresh()
                }
            }
        case .approval, .reminder, .contact, .login, .ssh, .meeting, nil:
            nil
        }

        return WaitingRowActions(
            openWork: openWork,
            openDestination: openDestination,
            review: review,
            ignore: ignore
        )
    }

    #if DEBUG
    private func applyDevRequest(sections: WorkSections) {
        guard let target = devRequest?.target else { return }
        switch target {
        case .routines:
            selection = .routines
        case .upkeep:
            selection = .upkeep
        case .cycle:
            if let item = sections.liveUnfiled.first(where: { $0.workKey == nil }) {
                selectLive(item)
            }
        case .id(let instance, let id):
            if let entry = store.works.first(where: { $0.row.id == id && (instance == nil || $0.instance == instance) }) {
                selectWork(entry.key)
            } else if let instance {
                selectWork(WorkKey(instance: instance, id: id))
            }
        case .index(let oneBased):
            let ordered: [WorkEntry] =
                sections.waiting.compactMap(\.linkedWork)
                + sections.inProgress + sections.stuckWorks + sections.open + sections.scheduled + sections.delivered
            let idx = oneBased - 1
            if ordered.indices.contains(idx) {
                selectWork(ordered[idx].key)
            }
        }
    }
    #endif
}

#if os(macOS)
/// Toolbar search field, active only while this screen owns the window's toolbar.
private struct WorkToolbarSearch: ViewModifier {
    let active: Bool
    @Binding var query: String

    func body(content: Content) -> some View {
        if active {
            content.uxSearchable(text: $query, placement: .toolbar, prompt: Text("Search work"))
        } else {
            content
        }
    }
}
#endif

struct WorkVisit: Equatable {
    var instance: String? = nil
    var revision = 0
}

extension EnvironmentValues {
    @Entry var workVisit: WorkVisit = WorkVisit()
}

private struct WorkHistoryView: View {
    let store: WorkStore
    let instances: [String]
    let inventoryPending: Bool
    let inventoryError: String?
    let retryInventory: @MainActor () async -> Void
    let open: (WorkEntry) -> Void
    @State private var query = ""
    @State private var retry = 0
    @State private var activeRequest: Request?
    @State private var loadGeneration = 0
    @State private var entries: [WorkEntry] = []
    @State private var read = ReadState()

    private struct Scope: Hashable {
        let store: ObjectIdentifier
        let instances: [String]
    }

    private struct Request: Hashable {
        let scope: Scope
        let retry: Int
    }

    var body: some View {
        let scope = Scope(store: ObjectIdentifier(store), instances: instances)
        let request = Request(scope: scope, retry: retry)
        let state = activeRequest == request ? read : ReadState()
        VStack {
            TextField("Search all work", text: $query)
                .padding()
            if let inventoryError {
                LoadWarnings(inventoryError, retry: retryInventory)
                    .padding(.horizontal)
            }
            if let failure = state.failure {
                LoadWarnings(failure) { retry += 1 }
                    .padding(.horizontal)
            }
            historyList(activeRequest?.scope == scope ? entries : [], read: state)
        }
        .uxScreen("work.all")
        .navigationTitle("All work")
        .task(id: request) { await load(request) }
    }

    @ViewBuilder
    private func historyList(_ entries: [WorkEntry], read: ReadState) -> some View {
        let search = query.trimmingCharacters(in: .whitespacesAndNewlines)
        let matches = entries.filter { entry in
            search.isEmpty || [entry.instance, entry.row.title, entry.row.change, entry.row.why, entry.row.group?.name ?? ""].contains {
                $0.localizedCaseInsensitiveContains(search)
            }
        }
        let hasRows = !matches.isEmpty
        if read.isPending(hasRows: hasRows) || (!hasRows && inventoryPending && read.failure == nil) {
            LoadPending("Loading work…")
        } else {
            if read.isUpdating(hasRows: hasRows) || (hasRows && inventoryPending && read.failure == nil) {
                LoadUpdating()
            }
            historyRows(matches, showEmpty: read.isEmpty(hasRows: hasRows) && inventoryError == nil, searching: !search.isEmpty)
        }
    }

    private func historyRows(_ matches: [WorkEntry], showEmpty: Bool, searching: Bool) -> some View {
        List {
            if showEmpty {
                Text(searching ? "No work matches your search." : "No work yet.")
                    .foregroundStyle(Color.textSecondary)
                    .listRowBackground(Color.clear)
            }
            ForEach(matches) { entry in
                HStack {
                    Button { open(entry) } label: {
                        VStack(alignment: .leading) {
                            Text(entry.row.displayTitle)
                            Text([entry.instance, entry.row.group?.name].compactMap { $0 }.joined(separator: " · "))
                                .font(.footnote).foregroundStyle(Color.textSecondary)
                            if let closed = entry.row.closed {
                                Text(closed.by == "operator"
                                     ? String(localized: "Closed by you")
                                     : String(localized: "Closed by \(entry.instance)"))
                                    .font(.footnote).foregroundStyle(Color.textSecondary)
                            }
                            if entry.row.stopped {
                                Text("Not followed").font(.footnote).foregroundStyle(Color.textSecondary)
                            }
                        }
                    }
                    .buttonStyle(.plain)
                    Spacer()
                    if entry.row.closed != nil {
                        Button("Reopen") {
                            Task {
                                if await store.reopen(entry.key) { retry += 1 }
                            }
                        }
                        .buttonStyle(.bordered)
                    }
                    if entry.row.stopped {
                        Button("Follow Again") {
                            Task {
                                if await store.follow(entry.key) { retry += 1 }
                            }
                        }
                        .buttonStyle(.bordered)
                    }
                }
            }
        }
    }

    private func load(_ request: Request) async {
        guard !Task.isCancelled else { return }
        loadGeneration += 1
        let generation = loadGeneration
        if activeRequest?.scope != request.scope { entries = [] }
        activeRequest = request
        read.reset()
        do {
            let loaded = try await store.history(instances: request.scope.instances)
            guard !Task.isCancelled, loadGeneration == generation else { return }
            entries = loaded
            read.succeed()
        } catch {
            guard !Task.isCancelled, loadGeneration == generation else { return }
            read.fail(error)
        }
    }
}
