import SHAFTKit
import SwiftUI

/// Compact relative date helpers for the Work list and detail timeline.
enum WorkStamp {
    /// Upcoming time for Scheduled rows and the detail's Next header (e.g. "tomorrow 04:00", "Sat 12:00", "1 Feb").
    static func upcoming(_ next: WorkNext, now: Date = Date(), calendar: Calendar = .current) -> String? {
        guard let date = next.at else { return next.atRaw }
        let days = calendar.dateComponents([.day], from: calendar.startOfDay(for: now),
                                           to: calendar.startOfDay(for: date)).day
        let style = Date.FormatStyle(calendar: calendar, timeZone: calendar.timeZone)
        let hasClock = !next.isDateOnly
        if days == 0 { return hasClock ? date.formatted(style.hour().minute()) : String(localized: "Today") }
        if days == 1 {
            return hasClock
                ? String(localized: "tomorrow \(date.formatted(style.hour().minute()))")
                : String(localized: "tomorrow")
        }
        if let days, (2...6).contains(days) {
            return hasClock
                ? date.formatted(style.weekday(.abbreviated).hour().minute())
                : date.formatted(style.weekday(.abbreviated))
        }
        if calendar.isDate(date, equalTo: now, toGranularity: .year) {
            return date.formatted(style.day().month(.abbreviated))
        }
        return date.formatted(style.day().month(.abbreviated).year())
    }

    /// Timeline timestamp in "What changed" (e.g. "today 12:51", "yesterday 20:16", "24 Dec 09:00").
    static func event(_ date: Date, now: Date = Date(), calendar: Calendar = .current) -> String {
        let style = Date.FormatStyle(calendar: calendar, timeZone: calendar.timeZone)
        let time = date.formatted(style.hour().minute())
        if calendar.isDate(date, inSameDayAs: now) { return String(localized: "today \(time)") }
        if let days = calendar.dateComponents([.day], from: calendar.startOfDay(for: date),
                                              to: calendar.startOfDay(for: now)).day, days == 1 {
            return String(localized: "yesterday \(time)")
        }
        return date.formatted(style.day().month(.abbreviated).hour().minute())
    }
}

/// Detail view for one work: Next, Why, What changed, Results, Promises, and Open Chat / Merge With… / Stop Following.
struct WorkDetailView: View {
    let key: WorkKey
    let store: WorkStore
    let showInstance: Bool
    let waitingItems: [WaitingItem]
    let openPage: (SidebarPin) -> Void
    let openThread: (ChatSelection) -> Void
    let waitingActions: (WaitingItem) -> WaitingRowActions
    let onMerged: (WorkKey) -> Void
    let onStopped: () -> Void
    let isSelected: () -> Bool

    @Environment(\.openURL) private var openURL
    @Environment(\.pageChrome) private var pageChrome
    @Environment(\.pageCovered) private var pageCovered
    @State private var merging = false
    @State private var confirmingStop = false
    @State private var expandedPromises: Set<String> = []

    private var entry: WorkEntry? {
        store.works.first { $0.key == key }
    }

    private var detail: WorkDetail? {
        guard store.detailKey == key && store.detail?.id == key.id else { return nil }
        return store.detail
    }

    private var displayRow: WorkRow? { detail?.row ?? entry?.row }

    private struct SeenSnapshot: Hashable {
        let at: Date
        let changed: Bool
        let visible: Bool
    }

    var body: some View {
        let read = store.detailKey == key ? store.detailRead : ReadState()
        let snapshot = detail.flatMap { detail in
            detail.row.at.map { SeenSnapshot(at: $0, changed: detail.row.changed,
                                            visible: pageChrome != .hidden && !pageCovered) }
        }
        ScrollView {
            VStack(alignment: .leading, spacing: Design.Space.s20) {
                if let error = store.groupError {
                    WorkGroupErrorRow(error: error, dismiss: store.dismissGroupError)
                }
                if let row = displayRow {
                    header(row)
                }
                if let entry, entry.isLive {
                    WorkLiveStatusView(instance: entry.instance, since: entry.liveSince, paused: entry.paused)
                }
                if !waitingItems.isEmpty {
                    waitingBanner
                }
                LoadWarnings(read.failure) { await store.loadDetail(key) }
                if read.isUpdating(hasRows: detail != nil) {
                    LoadUpdating()
                } else if read.isPending(hasRows: detail != nil) {
                    LoadPending("Loading work…")
                        .padding(.vertical, Design.Space.s24)
                }
                if let detail {
                    if !detail.row.why.isEmpty {
                        WorkDetailSection("Why") {
                            Text(detail.row.why)
                                .font(.body)
                                .foregroundStyle(Color.textPrimary)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                    if !detail.events.isEmpty {
                        WorkDetailSection("What changed") {
                            VStack(alignment: .leading, spacing: Design.Space.s12) {
                                ForEach(detail.events) { event in
                                    eventRow(event)
                                }
                            }
                        }
                    }
                    if !detail.results.isEmpty {
                        WorkDetailSection("Results") {
                            VStack(spacing: Design.Space.s8) {
                                ForEach(detail.results) { fact in
                                    resultRow(fact)
                                }
                            }
                        }
                    }
                    if let next = detail.row.next, !next.text.isEmpty {
                        WorkDetailSection("Next") {
                            HStack(alignment: .firstTextBaseline, spacing: Design.Space.s8) {
                                Image(systemName: "clock")
                                    .foregroundStyle(Color.textSecondary)
                                    .accessibilityHidden(true)
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(next.text)
                                        .font(.body)
                                        .foregroundStyle(Color.textPrimary)
                                    if let when = WorkStamp.upcoming(next) {
                                        Text(when)
                                            .font(Design.Text.metadata)
                                            .foregroundStyle(Color.textSecondary)
                                    }
                                }
                            }
                            .accessibilityElement(children: .combine)
                        }
                    }
                    if !detail.promises.isEmpty {
                        WorkDetailSection("Promises") {
                            VStack(spacing: 0) {
                                ForEach(detail.promises) { promise in
                                    let expanded = expandedPromises.contains(promise.id)
                                    let group = promise.group
                                    Button {
                                        if expanded { expandedPromises.remove(promise.id) }
                                        else { expandedPromises.insert(promise.id) }
                                    } label: {
                                        PromiseRow(promise: promise.asCommitmentPromise,
                                                   instance: nil,
                                                   expanded: expanded)
                                    }
                                    .buttonStyle(.plain)
                                    .accessibilityHint(expanded ? "Hides the details" : "Shows the details")
                                    .workGroupActions(store: store, instance: key.instance, work: "promise:\(promise.id)",
                                                      current: group, expanded: expanded)
                                    if promise.id != detail.promises.last?.id { Divider() }
                                }
                            }
                        }
                    }
                    actionButtons(detail)
                } else if let row = entry?.row, !row.why.isEmpty {
                    WorkDetailSection("Why") {
                        Text(row.why)
                            .font(.body)
                            .foregroundStyle(Color.textPrimary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
            .padding(Design.Space.gutter)
            .frame(maxWidth: Design.measure, alignment: .leading)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .uxScreen("work.detail")
        .background(Color.canvas)
        .task(id: snapshot) {
            if let snapshot, snapshot.changed, snapshot.visible, isSelected() {
                await store.markDetailSeen(key, at: snapshot.at)
            }
        }
        .sheet(isPresented: $merging) {
            WorkMergeSheet(source: key,
                           sourceTitle: displayRow?.displayTitle ?? key.id,
                           targets: store.mergeTargets(for: key)) { target in
                Task {
                    if let merged = await store.merge(key, into: target.row.id) {
                        onMerged(merged)
                    }
                }
            }
        }
        .confirmationDialog(
            String(localized: "Stop following “\(displayRow?.displayTitle ?? key.id)”?" ),
            isPresented: $confirmingStop,
            titleVisibility: .visible
        ) {
            Button("Stop Following", role: .destructive) {
                Task {
                    if await store.stop(key) {
                        onStopped()
                    }
                }
            }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("It leaves your Work list. This does not stop \(key.instance) from working on it.")
        }
    }

    private func header(_ row: WorkRow) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            HStack(alignment: .firstTextBaseline, spacing: Design.Space.s8) {
                Text(verbatim: row.displayTitle)
                    .font(.title2.bold())
                    .foregroundStyle(Color.textPrimary)
                    .fixedSize(horizontal: false, vertical: true)
                if showInstance {
                    Text(key.instance)
                        .font(Design.Text.metadata)
                        .foregroundStyle(Color.textSecondary)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 2)
                        .pill()
                }
            }
            if let group = row.group {
                Label(group.name, systemImage: "folder").font(.subheadline).foregroundStyle(Color.textSecondary)
            }
            if let next = row.next {
                let subtitle = [next.text.isEmpty ? String(localized: "Next check") : next.text,
                                WorkStamp.upcoming(next)]
                    .compactMap { $0 }
                    .joined(separator: " ")
                Label(subtitle, systemImage: "clock")
                    .font(.subheadline)
                    .foregroundStyle(Color.textSecondary)
            }
            if let closed = row.closed {
                Label(closedLine(closed), systemImage: "checkmark.circle")
                    .font(.subheadline)
                    .foregroundStyle(Color.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private func closedLine(_ closed: WorkClosed) -> String {
        let who = closed.by == "operator"
            ? String(localized: "Closed by you")
            : String(localized: "Closed by \(key.instance)")
        let reason = closed.why.trimmingCharacters(in: .whitespacesAndNewlines)
        return reason.isEmpty ? who : "\(who) · \(reason)"
    }

    private var waitingBanner: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            ForEach(waitingItems) { item in
                let acts = waitingActions(item)
                VStack(alignment: .leading, spacing: Design.Space.s8) {
                    HStack(alignment: .firstTextBaseline, spacing: Design.Space.s8) {
                        Circle().fill(Color.warning).frame(width: 7, height: 7).accessibilityHidden(true)
                        Text(verbatim: item.title)
                            .font(.subheadline)
                            .foregroundStyle(Color.textPrimary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    HStack(spacing: Design.Space.s8) {
                        if let openDest = acts.openDestination {
                            Button(WaitingLabels.primaryActionTitle(item), action: openDest)
                                .buttonStyle(.bordered)
                        }
                        if let complete = acts.complete {
                            Button("Complete", action: complete)
                                .buttonStyle(.borderedProminent)
                                .tint(Color.brand)
                        }
                        if let ignore = acts.ignore {
                            Button(WaitingLabels.ignoreActionTitle(item), role: .destructive, action: ignore)
                                .buttonStyle(.bordered)
                        }
                    }
                    .controlSize(.small)
                }
                .padding(Design.Space.s12)
                .frame(maxWidth: .infinity, alignment: .leading)
                .elevatedBlock()
            }
        }
    }

    private func eventRow(_ event: WorkEvent) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: Design.Space.s12) {
            Text(event.at.map { WorkStamp.event($0) } ?? "—")
                .font(Design.Text.metadata)
                .foregroundStyle(Color.textSecondary)
                .frame(width: 96, alignment: .leading)
                .fixedSize(horizontal: true, vertical: false)
            VStack(alignment: .leading, spacing: 2) {
                Text(verbatim: event.text)
                    .font(.subheadline)
                    .foregroundStyle(Color.textPrimary)
                    .fixedSize(horizontal: false, vertical: true)
                if let sub = eventSubline(event) {
                    Text(sub)
                        .font(.footnote)
                        .foregroundStyle(Color.textSecondary)
                }
            }
            Spacer(minLength: 0)
        }
        .accessibilityElement(children: .combine)
    }

    private func eventSubline(_ event: WorkEvent) -> String? {
        var parts: [String] = []
        if event.asked { parts.append(String(localized: "You asked in chat")) }
        for fact in event.facts {
            let label = factEventLabel(fact)
            if !parts.contains(label) { parts.append(label) }
        }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }

    private func factEventLabel(_ fact: WorkFact) -> String {
        switch fact.knownKind {
        case .message: String(localized: "Message sent")
        case .document: String(localized: "Document updated")
        case .artifact: String(localized: "Page updated")
        case .draft: String(localized: "Draft ready in Gmail")
        case .remarkable: String(localized: "Sent to reMarkable")
        case .chatDraft: String(localized: "Chat draft ready")
        case nil: fact.kind.isEmpty ? String(localized: "Result") : fact.kind
        }
    }

    private func resultRow(_ fact: WorkFact) -> some View {
        let action = resultAction(fact)
        return HStack(spacing: Design.Space.s12) {
            Text(verbatim: fact.displayTitle)
                .font(.subheadline)
                .foregroundStyle(Color.textPrimary)
                .lineLimit(2)
            Spacer(minLength: Design.Space.s8)
            if let action {
                Button(action.label, action: action.run)
                    .buttonStyle(.plain)
                    .font(.subheadline.weight(.medium))
                    .foregroundStyle(Color.brand)
                    .accessibilityHint(action.hint)
            } else {
                Text(factEventLabel(fact))
                    .font(Design.Text.metadata)
                    .foregroundStyle(Color.textSecondary)
            }
        }
        .padding(.horizontal, Design.Space.s12)
        .padding(.vertical, Design.Space.s12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .elevatedBlock()
    }

    private struct FactAction {
        let label: String
        let hint: String
        let run: () -> Void
    }

    private func resultAction(_ fact: WorkFact) -> FactAction? {
        switch fact.knownKind {
        case .document:
            let path = fact.ref.hasPrefix("notes/docs/")
                ? String(fact.ref.dropFirst("notes/docs/".count))
                : fact.ref
            guard !path.isEmpty else { return nil }
            return FactAction(label: String(localized: "Open document"), hint: "Opens the document") {
                openPage(SidebarPin(instance: key.instance, document: path))
            }
        case .artifact:
            let slug = fact.ref.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
            guard !slug.isEmpty else { return nil }
            let title = fact.title.isEmpty ? slug : fact.title
            return FactAction(label: String(localized: "Open page"), hint: "Opens the artifact") {
                openPage(SidebarPin(instance: key.instance, slug: slug, title: title, version: ""))
            }
        case .message, .chatDraft:
            guard let chat = detail?.chat(for: fact) else { return nil }
            let label = chat.ref.isFrom ? String(localized: "Open Main chat") : String(localized: "Open chat")
            return FactAction(label: label, hint: "Opens the chat") {
                openThread(ChatSelection(key.instance, chat.ref))
            }
        case .draft:
            return FactAction(label: String(localized: "Open in Gmail"), hint: "Opens Gmail drafts") {
                openURL(WaitingLabels.gmailDraftsURL)
            }
        case .remarkable, nil:
            return nil
        }
    }

    @ViewBuilder
    private func actionButtons(_ detail: WorkDetail) -> some View {
        let targets = store.mergeTargets(for: key)
        ViewThatFits(in: .horizontal) {
            HStack(spacing: Design.Space.s8) {
                closeToggleButton(detail)
                openChatButton(detail)
                mergeButton(disabled: targets.isEmpty)
                followToggleButton(detail)
            }
            VStack(alignment: .leading, spacing: Design.Space.s8) {
                closeToggleButton(detail)
                openChatButton(detail)
                mergeButton(disabled: targets.isEmpty)
                followToggleButton(detail)
            }
        }
        .padding(.top, Design.Space.s4)
    }

    @ViewBuilder
    private func closeToggleButton(_ detail: WorkDetail) -> some View {
        if detail.row.closed != nil {
            Button("Reopen") {
                Task { await store.reopen(key) }
            }
            .buttonStyle(.bordered)
        } else if detail.row.closable {
            Button("Done") {
                Task {
                    if await store.done(key) {
                        onStopped()
                    }
                }
            }
            .buttonStyle(.borderedProminent)
            .tint(Color.brand)
        }
    }

    @ViewBuilder
    private func openChatButton(_ detail: WorkDetail) -> some View {
        if detail.chats.count > 1 {
            Menu("Open Chat") {
                ForEach(detail.chats) { chat in
                    Button(chat.displayTitle) {
                        openThread(ChatSelection(key.instance, chat.ref))
                    }
                }
            }
            .buttonStyle(.bordered)
        } else if let chat = detail.chats.first {
            Button(chat.ref.isFrom ? "Open Main Chat" : "Open Chat") {
                openThread(ChatSelection(key.instance, chat.ref))
            }
            .buttonStyle(.bordered)
        }
    }

    private func mergeButton(disabled: Bool) -> some View {
        let noTargets = disabled && !store.fallbackInstances.contains(key.instance)
            && store.state(instance: key.instance, source: .upkeep).confirmed
        return Button("Merge With…") { merging = true }
            .buttonStyle(.bordered)
            .disabled(disabled)
            .help(noTargets ? "No other works on \(key.instance) to merge into" : "Merge this work into another work")
    }

    @ViewBuilder
    private func followToggleButton(_ detail: WorkDetail) -> some View {
        if detail.stopped {
            Button("Follow Again") {
                Task { await store.follow(key) }
            }
            .buttonStyle(.bordered)
        } else {
            Button("Stop Following") { confirmingStop = true }
                .buttonStyle(.bordered)
                .help("Hide this work from your list; does not stop \(key.instance)")
        }
    }
}

/// Picker sheet for merging one work into another work of the same instance.
struct WorkMergeSheet: View {
    let source: WorkKey
    let sourceTitle: String
    let targets: [WorkEntry]
    let onMerge: (WorkEntry) -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var query = ""

    private var filtered: [WorkEntry] {
        let trimmed = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return targets }
        return targets.filter { entry in
            [entry.row.title, entry.row.change, entry.row.why].contains {
                $0.range(of: trimmed, options: [.caseInsensitive, .diacriticInsensitive]) != nil
            }
        }
    }

    var body: some View {
        NavigationStack {
            List {
                Section {
                    ForEach(filtered) { target in
                        Button {
                            onMerge(target)
                            dismiss()
                        } label: {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(verbatim: target.row.displayTitle)
                                    .foregroundStyle(Color.textPrimary)
                                if !target.row.change.isEmpty {
                                    Text(verbatim: target.row.change)
                                        .font(.footnote)
                                        .foregroundStyle(Color.textSecondary)
                                        .lineLimit(1)
                                }
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                    }
                } header: {
                    Text("Merge “\(sourceTitle)” into:")
                }
            }
            .uxSearchable(text: $query, prompt: Text("Filter works"))
            .uxScreen("work.merge")
            .navigationTitle("Merge With…")
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
            }
        }
        .sheetFrame(minWidth: 420, minHeight: 360)
    }
}

/// Detail view for the quiet "Routines" row: lists every scheduled routine using `JobRow`.
struct WorkRoutinesView: View {
    let store: WorkStore
    let routines: [WorkJobItem]
    let ownPromises: [WorkPromiseItem]
    let notices: [(instance: String, message: String)]
    let showInstance: Bool
    let load: WorkLoadState
    let inventoryPending: Bool
    let inventoryError: String?
    let retry: @MainActor () async -> Void
    let retryInventory: @MainActor () async -> Void
    @State private var expanded: Set<String> = []

    private var hasRows: Bool { !routines.isEmpty || !ownPromises.isEmpty || !notices.isEmpty }
    private var updating: Bool { inventoryError == nil && (load.updating || (inventoryPending && !load.hasFailure)) }

    var body: some View {
        List {
            if hasRows && updating {
                LoadUpdating().listRowBackground(Color.clear).listRowSeparator(.hidden)
            }
            if let inventoryError {
                LoadWarnings(failures: ["": inventoryError], showInstance: false, retry: retryInventory)
                    .listRowBackground(Color.clear).listRowSeparator(.hidden)
            }
            if load.hasFailure {
                LoadWarnings(failures: load.failures, showInstance: showInstance, retry: retry)
                    .listRowBackground(Color.clear).listRowSeparator(.hidden)
            }
            if let error = store.groupError {
                WorkGroupErrorRow(error: error, dismiss: store.dismissGroupError)
                    .listRowBackground(Color.clear).listRowSeparator(.hidden)
            }
            if !notices.isEmpty {
                Section {
                    ForEach(Array(notices.enumerated()), id: \.offset) { _, notice in
                        let text = showInstance ? "\(notice.instance): \(notice.message)" : notice.message
                        Label(text, systemImage: "info.circle")
                            .font(.footnote)
                            .foregroundStyle(Color.textSecondary)
                            .listRowBackground(Color.clear)
                    }
                }
            }
            if routines.isEmpty && load.confirmed && !inventoryPending && inventoryError == nil {
                Text("No scheduled routines.")
                    .foregroundStyle(Color.textSecondary)
                    .listRowBackground(Color.clear)
            } else if !routines.isEmpty {
                Section {
                    ForEach(routines) { item in
                        let isExpanded = expanded.contains(item.id)
                        Button {
                            if isExpanded { expanded.remove(item.id) } else { expanded.insert(item.id) }
                        } label: {
                            JobRow(job: item.job,
                                   instance: showInstance ? item.instance : nil,
                                   expanded: isExpanded)
                        }
                        .buttonStyle(.plain)
                        .accessibilityHint(isExpanded ? "Hides the details" : "Shows the details")
                        .workGroupActions(store: store, instance: item.instance, work: "job:\(item.job.plugin)",
                                          current: item.job.group, expanded: isExpanded)
                        .listRowBackground(Color.clear)
                        .listRowSeparatorTint(Color.hairline)
                    }
                } header: {
                    Text("Routines")
                }
            }
            if !ownPromises.isEmpty {
                Section {
                    ForEach(ownPromises) { item in
                        let isExpanded = expanded.contains(item.id)
                        Button {
                            if isExpanded { expanded.remove(item.id) } else { expanded.insert(item.id) }
                        } label: {
                            PromiseRow(promise: item.promise,
                                       instance: showInstance ? item.instance : nil,
                                       expanded: isExpanded)
                        }
                        .buttonStyle(.plain)
                        .accessibilityHint(isExpanded ? "Hides the details" : "Shows the details")
                        .workGroupActions(store: store, instance: item.instance, work: "promise:\(item.promise.id)",
                                          current: item.promise.group, expanded: isExpanded)
                        .listRowBackground(Color.clear)
                        .listRowSeparatorTint(Color.hairline)
                    }
                } header: {
                    Text("Its own promises")
                }
            }
        }
        .listStyle(.plain)
        .scrollContentBackground(.hidden)
        .background(Color.canvas)
        .overlay {
            if !hasRows && updating { LoadPending("Loading work…").allowsHitTesting(false) }
        }
        .uxScreen("routines")
        .navigationTitle("Routines")
        #if os(iOS)
        .navigationBarTitleDisplayMode(.inline)
        #endif
    }
}

/// Detail view for the quiet "Own upkeep" row: shows maintenance tasks from the last 24 hours.
struct WorkUpkeepView: View {
    let rows: [WorkUpkeepItem]
    let totalCount: Int
    let showInstance: Bool
    let load: WorkLoadState
    let inventoryPending: Bool
    let inventoryError: String?
    let retry: @MainActor () async -> Void
    let retryInventory: @MainActor () async -> Void

    private var hasRows: Bool { !rows.isEmpty || totalCount > 0 }
    private var confirmed: Bool { load.confirmed && !inventoryPending && inventoryError == nil }
    private var updating: Bool { inventoryError == nil && (load.updating || (inventoryPending && !load.hasFailure)) }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: Design.Space.s16) {
                if hasRows && updating { LoadUpdating() }
                if let inventoryError {
                    LoadWarnings(failures: ["": inventoryError], showInstance: false, retry: retryInventory)
                }
                LoadWarnings(failures: load.failures, showInstance: showInstance, retry: retry)
                VStack(alignment: .leading, spacing: Design.Space.s4) {
                    Text("Own upkeep")
                        .font(.title2.bold())
                        .foregroundStyle(Color.textPrimary)
                    if hasRows {
                        Text(totalCount == 1
                             ? "1 internal task since yesterday"
                             : "\(totalCount) internal tasks since yesterday")
                            .font(.subheadline)
                            .foregroundStyle(Color.textSecondary)
                    }
                }
                if !hasRows && confirmed {
                    Text("No internal upkeep tasks in the last 24 hours.")
                        .foregroundStyle(Color.textSecondary)
                } else if !rows.isEmpty {
                    VStack(alignment: .leading, spacing: Design.Space.s12) {
                        ForEach(rows) { row in
                            HStack(alignment: .firstTextBaseline, spacing: Design.Space.s12) {
                                Text(row.at.map { WorkStamp.event($0) } ?? "—")
                                    .font(Design.Text.metadata)
                                    .foregroundStyle(Color.textSecondary)
                                    .frame(width: 96, alignment: .leading)
                                    .fixedSize(horizontal: true, vertical: false)
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(verbatim: row.goal)
                                        .font(.subheadline)
                                        .foregroundStyle(Color.textPrimary)
                                        .fixedSize(horizontal: false, vertical: true)
                                    if showInstance {
                                        Text(row.instance)
                                            .font(Design.Text.metadata)
                                            .foregroundStyle(Color.textSecondary)
                                    }
                                }
                                Spacer(minLength: 0)
                            }
                            .accessibilityElement(children: .combine)
                        }
                    }
                }
            }
            .padding(Design.Space.gutter)
            .frame(maxWidth: Design.measure, alignment: .leading)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .background(Color.canvas)
        .overlay {
            if !hasRows && updating { LoadPending("Loading work…").allowsHitTesting(false) }
        }
        .uxScreen("work.upkeep")
        .navigationTitle("Own upkeep")
        #if os(iOS)
        .navigationBarTitleDisplayMode(.inline)
        #endif
    }
}
