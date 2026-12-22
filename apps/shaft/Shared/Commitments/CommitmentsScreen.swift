import SHAFTKit
import SwiftUI

/// The sidebar's Commitments row: what every instance set itself to do, one click away.
struct CommitmentsRow: View {
    let open: () -> Void

    var body: some View {
        Button(action: open) {
            Label("Commitments", systemImage: "arrow.triangle.2.circlepath")
                .frame(maxWidth: .infinity, alignment: .leading)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}

/// Commitments: across every instance, the jobs it scheduled for itself (its plugins SHAFT runs every N minutes) and
/// the promises it made that are still open. Opened from the sidebar's Commitments row.
struct CommitmentsScreen: View {
    let client: APIClient
    @Environment(InstancesStore.self) private var instances
    @Environment(\.pageChrome) private var pageChrome
    #if os(macOS)
    @Environment(\.windowTitle) private var windowTitle
    #endif
    @State private var store: CommitmentsStore
    @State private var filter: CommitmentsFilter = .all
    @State private var selectedInstance: String?
    @State private var query = ""
    @State private var expanded: Set<String> = []

    init(client: APIClient) {
        self.client = client
        _store = State(initialValue: CommitmentsStore(client: client))
    }

    private struct RefreshKey: Hashable {
        let store: ObjectIdentifier
        let loaded: Bool
        let instances: [String]
    }

    private struct Notice: Identifiable {
        let instance: String
        let message: String
        let failure: Bool
        var id: String { "\(failure)/\(instance)/\(message)" }
    }

    private var instanceNames: [String] { instances.instances.map(\.name) }

    private var activeInstance: String? {
        guard instanceNames.count > 1, let selectedInstance, instanceNames.contains(selectedInstance) else { return nil }
        return selectedInstance
    }

    private var notices: [Notice] {
        let names = Set(store.failures.keys).union(store.notices.keys).sorted()
        return names.filter { activeInstance == nil || activeInstance == $0 }.flatMap { name in
            (store.failures[name].map { [Notice(instance: name, message: $0, failure: true)] } ?? [])
                + (store.notices[name] ?? []).map { Notice(instance: name, message: $0, failure: false) }
        }
    }

    var body: some View {
        let items = CommitmentsPage.filtered(store.items, filter: filter, instance: activeInstance, query: query)
        VStack(spacing: 0) {
            if !store.items.isEmpty {
                filterBar
                Divider()
            }
            content(items: items, notices: notices)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Color.canvas)
        #if os(macOS)
        .navigationTitle(windowTitle ?? String(localized: "Commitments"))
        .pageActions(title: String(localized: "Commitments")) {
            refreshButton
        }
        .modifier(CommitmentsToolbarSearch(active: pageChrome == .window, query: $query))
        #else
        .navigationTitle("Commitments")
        .navigationBarTitleDisplayMode(.inline)
        .searchable(text: $query, prompt: "Search commitments")
        #endif
        .onChange(of: ObjectIdentifier(client)) {
            store = CommitmentsStore(client: client)
        }
        .onChange(of: instanceNames) { _, names in
            if let selectedInstance, names.count <= 1 || !names.contains(selectedInstance) {
                self.selectedInstance = nil
            }
        }
        // Kept behind another tab, it waits; shown again, it asks at once.
        .task(id: pageChrome == .hidden
              ? nil
              : RefreshKey(store: ObjectIdentifier(store), loaded: instances.loaded, instances: instanceNames)) {
            guard pageChrome != .hidden else { return }
            let names = instanceNames
            guard instances.loaded || !names.isEmpty else { return }
            while !Task.isCancelled {
                await store.refresh(instances: names)
                do { try await Task.sleep(for: .seconds(30)) } catch { break }
            }
        }
    }

    private var refreshButton: some View {
        Button {
            Task { await store.refresh(instances: instanceNames) }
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
                TextField("Search commitments", text: $query)
                    .textFieldStyle(.roundedBorder)
                    .controlSize(.small)
            }
            #endif
        }
        .padding(.horizontal, Design.Space.gutter)
        .padding(.vertical, Design.Space.s12)
    }

    private var kindPicker: some View {
        Picker("Show", selection: $filter) {
            Text("All").tag(CommitmentsFilter.all)
            Text("Recurring").tag(CommitmentsFilter.recurring)
            Text("Promises").tag(CommitmentsFilter.promises)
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
                if activeInstance == nil { Label("All Instances", systemImage: "checkmark") } else { Text("All Instances") }
            }
            Divider()
            ForEach(instanceNames, id: \.self) { name in
                Button {
                    selectedInstance = name
                } label: {
                    if activeInstance == name { Label(name, systemImage: "checkmark") } else { Text(name) }
                }
            }
        } label: {
            Text(activeInstance ?? String(localized: "All Instances")).lineLimit(1)
        }
        .accessibilityLabel("Instance filter")
        .accessibilityValue(activeInstance ?? String(localized: "All Instances"))
    }

    @ViewBuilder
    private func content(items: [CommitmentsItem], notices: [Notice]) -> some View {
        if !store.loaded {
            ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if store.items.isEmpty && notices.isEmpty && store.groupError == nil {
            MarkMessage("Nothing scheduled",
                        message: Text("Jobs an instance schedules for itself and the promises it keeps open show here."))
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else {
            let showInstance = instanceNames.count > 1 && activeInstance == nil
            let jobs = items.filter { $0.kind == .job }
            let promises = items.filter { $0.kind == .promise }
            List {
                if let error = store.groupError {
                    Label(error.message, systemImage: "exclamationmark.triangle")
                        .font(.footnote).foregroundStyle(Color.warning)
                        .listRowBackground(Color.clear).listRowSeparator(.hidden)
                }
                if !notices.isEmpty {
                    Section {
                        ForEach(notices) { notice in
                            noticeRow(notice).listRowBackground(Color.clear).listRowSeparator(.hidden)
                        }
                    }
                }
                if !jobs.isEmpty {
                    Section {
                        ForEach(jobs) { item in
                            if let job = item.job { row(item) { JobRow(job: job, instance: showInstance ? item.instance : nil,
                                                                      expanded: expanded.contains(item.id)) } }
                        }
                    } header: {
                        sectionHeader("Recurring", detail: "Jobs it scheduled for itself")
                    }
                }
                if !promises.isEmpty {
                    Section {
                        ForEach(promises) { item in
                            if let promise = item.promise {
                                row(item) { PromiseRow(promise: promise, instance: showInstance ? item.instance : nil,
                                                       expanded: expanded.contains(item.id)) }
                            }
                        }
                    } header: {
                        sectionHeader("Promises", detail: "Open, with when they are due")
                    }
                }
                if jobs.isEmpty && promises.isEmpty {
                    Text("No matches").foregroundStyle(Color.textSecondary).listRowBackground(Color.clear)
                }
            }
            .listStyle(.plain)
            .scrollContentBackground(.hidden)
            .background(Color.canvas)
            .refreshable { await store.refresh(instances: instanceNames) }
        }
    }

    private func row<Content: View>(_ item: CommitmentsItem, @ViewBuilder _ label: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            Button {
                if expanded.contains(item.id) { expanded.remove(item.id) } else { expanded.insert(item.id) }
            } label: {
                label()
            }
            .buttonStyle(.plain)
            .accessibilityHint(expanded.contains(item.id) ? "Hides the details" : "Shows the details")
            #if os(iOS)
            if expanded.contains(item.id) {
                groupMenu(item)
                    .buttonStyle(.borderless)
            }
            #endif
        }
        .contextMenu { groupMenu(item) }
        .listRowBackground(Color.clear)
        .listRowSeparatorTint(Color.hairline)
    }

    private func groupMenu(_ item: CommitmentsItem) -> some View {
        WorkGroupMenu(groups: store.groups[item.instance] ?? [], current: item.group,
                      disabled: store.changingGroup.contains(item.id)) { group in
            Task { await store.setGroup(item, group: group, instances: instanceNames) }
        }
    }

    private func sectionHeader(_ title: LocalizedStringKey, detail: LocalizedStringKey) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: Design.Space.s8) {
            Text(title).font(Design.Text.metadata.weight(.semibold)).foregroundStyle(Color.textPrimary)
            Text(detail).font(Design.Text.metadata).foregroundStyle(Color.textSecondary)
        }
        .accessibilityElement(children: .combine)
    }

    private func noticeRow(_ notice: Notice) -> some View {
        let text = instanceNames.count > 1 ? "\(notice.instance): \(notice.message)" : notice.message
        return Label(notice.failure ? String(localized: "Couldn't read \(text)") : text,
                     systemImage: notice.failure ? "exclamationmark.triangle" : "info.circle")
            .font(.footnote)
            .foregroundStyle(notice.failure ? Color.warning : Color.textSecondary)
            .fixedSize(horizontal: false, vertical: true)
    }
}

/// A scheduled job: what it does, how often, and how its runs went.
private struct JobRow: View {
    let job: InstanceCommitments.Job
    let instance: String?
    let expanded: Bool
    @ScaledMetric(relativeTo: .body) private var iconWidth = Design.Space.s24

    private var tint: Color {
        switch job.state {
        case "failing": Color.danger
        case "off": Color.textSecondary
        default: Color.brand
        }
    }

    private var symbol: String {
        switch job.state {
        case "failing": "exclamationmark.arrow.triangle.2.circlepath"
        case "off": "pause.circle"
        default: "arrow.triangle.2.circlepath"
        }
    }

    private var when: String {
        var parts = [CommitmentsPage.frequency(minutes: job.everyMinutes)]
        switch job.state {
        case "running": parts.append(String(localized: "running now"))
        case "off": parts.append(String(localized: "switched off"))
        case "not run yet": parts.append(String(localized: "not run yet"))
        case "resuming":
            if let last = job.lastRun { parts.append(String(localized: "last \(Stamp.short(last))")) }
            parts.append(String(localized: "resumes at the next check"))
        default:
            if let last = job.lastRun { parts.append(String(localized: "last \(Stamp.short(last))")) }
            if let next = job.nextRun { parts.append(String(localized: "next \(Stamp.short(next))")) }
        }
        if let group = job.group { parts.append(group.name) }
        return parts.joined(separator: " · ")
    }

    private var trouble: String? {
        guard job.fails > 0 else { return nil }
        var text = job.fails == 1 ? String(localized: "failed last time") : String(localized: "failed \(job.fails) times in a row")
        if job.nowEveryMinutes != job.everyMinutes {
            text += " · " + String(localized: "now \(CommitmentsPage.frequency(minutes: job.nowEveryMinutes))")
        }
        return text
    }

    var body: some View {
        HStack(alignment: .top, spacing: Design.Space.s12) {
            Image(systemName: symbol)
                .foregroundStyle(tint)
                .frame(width: iconWidth)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                HStack(spacing: Design.Space.s8) {
                    Text(job.plugin).foregroundStyle(Color.textPrimary).lineLimit(1)
                    if job.state == "running" { ProgressView().controlSize(.mini) }
                    if let instance {
                        Text(instance).font(Design.Text.metadata).foregroundStyle(Color.textSecondary).lineLimit(1)
                    }
                }
                if !job.description.isEmpty {
                    Text(job.description)
                        .font(.callout)
                        .foregroundStyle(Color.textSecondary)
                        .lineLimit(expanded ? nil : 2)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Text(when).font(Design.Text.metadata).foregroundStyle(Color.textSecondary)
                if let trouble {
                    Text(trouble).font(Design.Text.metadata).foregroundStyle(Color.danger)
                }
                if expanded { details }
            }
            Spacer(minLength: 0)
        }
        .frame(minHeight: 44)
        .contentShape(Rectangle())
        .padding(.vertical, Design.Space.s4)
        .accessibilityElement(children: .combine)
    }

    @ViewBuilder
    private var details: some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            if job.recent.runs > 0 {
                detail(job.recent.failed == 0
                       ? String(localized: "Last \(job.recent.runs) runs all succeeded")
                       : String(localized: "\(job.recent.failed) of the last \(job.recent.runs) runs failed"))
            }
            if let ok = job.lastOk, job.fails > 0 { detail(String(localized: "Last success \(Stamp.short(ok))")) }
            if job.canWake { detail(String(localized: "Can wake the instance when it finds something")) }
            if job.long { detail(String(localized: "Long job: may run up to the long limit and resume")) }
            if !job.publishes.isEmpty {
                detail(String(localized: "Updates \(job.publishes.joined(separator: ", "))"))
            }
            if let error = job.lastError, !error.isEmpty {
                Text(error)
                    .font(.caption.monospaced())
                    .foregroundStyle(Color.danger)
                    .lineLimit(8)
                    .textSelection(.enabled)
            }
            if !job.runs.isEmpty {
                Text("Recent runs").font(Design.Text.metadata.weight(.semibold)).foregroundStyle(Color.textSecondary)
                    .padding(.top, Design.Space.s4)
                ForEach(Array(job.runs.enumerated()), id: \.offset) { _, run in
                    Text(runLine(run))
                        .font(Design.Text.metadata)
                        .foregroundStyle(run.outcome == "failed" ? Color.danger : Color.textSecondary)
                        .lineLimit(2)
                }
            }
        }
        .padding(.top, Design.Space.s4)
    }

    private func detail(_ text: String) -> some View {
        Text(text).font(Design.Text.metadata).foregroundStyle(Color.textSecondary)
    }

    private func runLine(_ run: InstanceCommitments.Job.Run) -> String {
        var parts = [run.at.map { Stamp.short($0) } ?? "—", run.outcome]
        if let seconds = run.seconds { parts.append(String(format: "%.1f s", seconds)) }
        if run.delivered { parts.append(String(localized: "sent a message")) }
        if run.woke { parts.append(String(localized: "asked to wake it")) }
        if !run.published.isEmpty { parts.append(String(localized: "updated \(run.published.joined(separator: ", "))")) }
        if let error = run.error, !error.isEmpty { parts.append(error) }
        return parts.joined(separator: " · ")
    }
}

/// An open promise: what, to whom, and when it is due.
private struct PromiseRow: View {
    let promise: InstanceCommitments.Promise
    let instance: String?
    let expanded: Bool
    @ScaledMetric(relativeTo: .body) private var iconWidth = Design.Space.s24

    private var overdue: Bool { promise.status == "overdue" }

    private var due: String {
        let when = promise.due.map { due in
            SHAFTJSON.parseStamp(due).map { Stamp.short($0) } ?? due
        }
        // Only a promise made to the operator is "to you": one to another instance names it.
        let to = promise.isSelf ? String(localized: "to itself")
            : promise.madeTo == "operator" ? String(localized: "to you") : String(localized: "to \(promise.madeTo)")
        if overdue { return [String(localized: "overdue"), when.map { String(localized: "was due \($0)") }, to]
            .compactMap { $0 }.joined(separator: " · ") }
        return [when.map { String(localized: "due \($0)") } ?? String(localized: "no due time"), to].joined(separator: " · ")
    }

    var body: some View {
        HStack(alignment: .top, spacing: Design.Space.s12) {
            Image(systemName: overdue ? "exclamationmark.circle" : "checkmark.circle")
                .foregroundStyle(overdue ? Color.danger : Color.brand)
                .frame(width: iconWidth)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                Text(promise.promise)
                    .foregroundStyle(Color.textPrimary)
                    .lineLimit(expanded ? nil : 3)
                    .fixedSize(horizontal: false, vertical: true)
                HStack(spacing: Design.Space.s8) {
                    Text(due).foregroundStyle(overdue ? Color.danger : Color.textSecondary)
                    if let instance { Text(instance).foregroundStyle(Color.textSecondary) }
                    if let group = promise.group { Text(group.name).foregroundStyle(Color.textSecondary) }
                }
                .font(Design.Text.metadata)
                if expanded {
                    Text("Kept when: \(promise.criterion)")
                        .font(Design.Text.metadata)
                        .foregroundStyle(Color.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                    Text(promise.id).font(.caption2.monospaced()).foregroundStyle(Color.textSecondary)
                        .textSelection(.enabled)
                }
            }
            Spacer(minLength: 0)
        }
        .frame(minHeight: 44)
        .contentShape(Rectangle())
        .padding(.vertical, Design.Space.s4)
        .accessibilityElement(children: .combine)
    }
}

#if os(macOS)
/// The toolbar search field, only while this screen owns the window's toolbar.
private struct CommitmentsToolbarSearch: ViewModifier {
    let active: Bool
    @Binding var query: String

    func body(content: Content) -> some View {
        if active {
            content.searchable(text: $query, placement: .toolbar, prompt: "Search commitments")
        } else {
            content
        }
    }
}
#endif
