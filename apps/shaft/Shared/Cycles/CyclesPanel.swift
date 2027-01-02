import SHAFTKit
import SwiftUI

struct CyclesPanel: View {
    private enum Route: Hashable {
        case plans, cycle(String)
    }

    @State private var path: [Route] = []
    @Environment(ChatScreenModel.self) private var screen
    @Environment(\.scenePhase) private var scenePhase
    @State private var rating: RatingTarget?
    @State private var selecting: ChatScreenModel.Selecting?
    /// Owned by the side panel, so it outlives a switch to another segment.
    let cycles: CyclesStore

    var body: some View {
        NavigationStack(path: $path.uxRows("cycles") { $1.count > $0.count }) {
            List {
                let listRead = ReadState.all([cycles.planRead, cycles.pageRead])
                LoadWarnings(ReadState.all([listRead, cycles.earlierRead]).failure) {
                    if listRead.failure != nil { await cycles.refresh() }
                    else { await cycles.loadEarlier() }
                }
                if cycles.planRead.isPending(hasRows: cycles.plan != nil) {
                    Section("Now") { LoadPending("Loading plan…") }
                }
                if cycles.planRead.isUpdating(hasRows: cycles.plan != nil)
                    || cycles.pageRead.isUpdating(hasRows: !cycles.days.isEmpty) {
                    LoadUpdating()
                }
                if let plan = cycles.plan {
                    now(plan)
                    promised(plan)
                    Section {
                        NavigationLink(value: Route.plans) {
                            VStack(alignment: .leading, spacing: Design.Space.s4) {
                                Text("Its plans")
                                Text(plansSummary(plan)).font(Design.Text.metadata)
                                    .foregroundStyle(Color.textSecondary)
                            }
                        }
                    }
                }
                if !cycles.judgeError.isEmpty {
                    Text("verdicts could not be read: \(cycles.judgeError)").foregroundStyle(Color.danger)
                }
                let hasDays = !cycles.days.isEmpty
                if cycles.pageRead.isPending(hasRows: hasDays) {
                    LoadPending("Loading cycles…")
                } else if cycles.pageRead.isEmpty(hasRows: hasDays), cycles.earlierRead.failure == nil {
                    Text(cycles.filter.isEmpty ? "no cycles yet" : "no cycles match this filter")
                        .foregroundStyle(Color.textSecondary)
                }
                ForEach(cycles.days, id: \.date) { day in
                    Section {
                        if day.skippedLines > 0 {
                            Text("\(day.skippedLines) unreadable lines skipped").foregroundStyle(Color.warning)
                        }
                        ForEach(day.rows) { row in
                            NavigationLink(value: Route.cycle(row.id)) {
                                CycleRowView(row: row, judged: cycles.judgeError.isEmpty, target: $rating)
                            }
                        }
                    } header: {
                        VStack(alignment: .leading, spacing: Design.Space.s4) {
                            Text(CycleWords.day(day.date))
                            Text(CycleWords.counts(day.counts)).font(Design.Text.metadata)
                        }
                    }
                }
                if cycles.next != nil {
                    Button("Earlier days") { Task { await cycles.loadEarlier() } }
                        .disabled(cycles.loading)
                }
            }
            .listStyle(.plain)
            .scrollContentBackground(.hidden)
            .background(Color.elevated)
            .uxScreen("cycles")
            .navigationTitle("")                // the segment above names it
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .navigationDestination(for: Route.self) { route in
                switch route {
                case .plans:
                    if let plan = cycles.plan {
                        CyclePlansView(plan: plan, read: cycles.planRead, selecting: $selecting)
                    }
                case .cycle(let id):
                    CycleDetailView(id: id, target: $rating, selecting: $selecting)
                        .environment(cycles)
                        .environment(screen)
                }
            }
            .toolbar {
                #if os(macOS)
                InspectorActions { filterMenu }          // ✕ and the name: the side panel's bar
                #else
                ToolbarItem(placement: .primaryAction) { filterMenu }
                #endif
            }
            .refreshable {
                UXLog.shared.record(.control, "refresh", at: UXPlace(file: #fileID, line: #line, function: #function))
                await cycles.refresh()
            }
            #if os(macOS)
            .inspectorPage()
            #endif
        }
        .safeAreaInset(edge: .bottom, spacing: 0) { ratingStatus }
        .sheet(item: $rating) { target in RatingSheet(target: target, instance: cycles.instance, cycle: true) }
        .sheet(item: $selecting) { selection in
            SelectTextSheet(selecting: selection).environment(screen)
        }
        .environment(cycles)
        .task { await cycles.refresh() }
        .onChange(of: scenePhase) { if scenePhase == .active { Task { await cycles.refresh() } } }
    }

    /// The last feedback result stays visible below the list and its detail pages.
    @ViewBuilder
    private var ratingStatus: some View {
        if let said = cycles.ratingError?.message ?? cycles.ratingSaid {
            StatusLine(text: said, isError: cycles.ratingError != nil) { cycles.dismissRatingStatus() }
                .padding(.vertical, 2)
                .background(Color.elevated)
                .task(id: said) {
                    guard cycles.ratingError == nil else { return }
                    try? await Task.sleep(for: .seconds(5))
                    if cycles.ratingSaid == said { cycles.dismissRatingStatus() }
                }
        }
    }

    private var filterMenu: some View {
        Menu {
            Picker("Show", selection: Binding(get: { cycles.filter }, set: { value in
                Task { await cycles.setFilter(value) }
            })) {
                Text("All").tag("")
                Text("You asked").tag("yours")
                Text("Sent to you").tag("delivered")
                Text("Fell short").tag("short")
            }
        } label: {
            Label("Show", systemImage: cycles.filter.isEmpty ? "line.3.horizontal.decrease"
                                                              : "line.3.horizontal.decrease.circle.fill")
        }
        .accessibilityLabel(cycles.filter.isEmpty ? "Show all cycles" : "Filtered: \(filterName)")
    }

    private var filterName: String {
        ["yours": "You asked", "delivered": "Sent to you", "short": "Fell short"][cycles.filter] ?? "All"
    }

    /// What it is doing now and what it said comes next: the panel's first answer.
    @ViewBuilder
    private func now(_ plan: CyclePlan) -> some View {
        Section("Now") {
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                if let goal = plan.now.goal, !goal.isEmpty {
                    Text("Working on").font(Design.Text.metadata).foregroundStyle(Color.textSecondary)
                    Text(goal).lineLimit(4)
                } else {
                    Text((plan.now.state ?? "state unknown").capitalizedFirst)
                }
                Text(nowLine(plan)).font(Design.Text.metadata).foregroundStyle(Color.textSecondary)
            }
            if let step = plan.nextStep, !step.action.isEmpty {
                VStack(alignment: .leading, spacing: Design.Space.s4) {
                    Text("Then").font(Design.Text.metadata).foregroundStyle(Color.textSecondary)
                    Text(step.action).lineLimit(4)
                }
            }
        }
    }

    private func nowLine(_ plan: CyclePlan) -> String {
        var parts: [String] = []
        if let since = plan.now.since, !since.isEmpty { parts.append("since \(since)") }
        parts.append(CycleWords.nextCheck(plan.check))
        return parts.joined(separator: " · ")
    }

    /// Its open promises to the operator, soonest first; nothing at all when there are none.
    @ViewBuilder
    private func promised(_ plan: CyclePlan) -> some View {
        if !plan.commitmentsError.isEmpty {
            Section("Promised to you") {
                Text("could not read commitments: \(plan.commitmentsError)").foregroundStyle(Color.danger)
            }
        } else if !plan.commitments.isEmpty {
            Section("Promised to you") {
                ForEach(plan.commitments, id: \.id) { item in
                    VStack(alignment: .leading, spacing: Design.Space.s4) {
                        Text(item.promise)
                        Text(promiseDue(item)).font(Design.Text.metadata)
                            .foregroundStyle(item.status == "overdue" ? Color.danger : Color.textSecondary)
                    }
                }
            }
        }
    }

    private func promiseDue(_ item: CyclePlan.Commitment) -> String {
        let due = item.due.map { due in SHAFTJSON.parseStamp(due).map { Stamp.short($0) } ?? due }
        if item.status == "overdue" { return "overdue" + (due.map { " · was due \($0)" } ?? "") }
        return due.map { "due \($0)" } ?? "no due time"
    }

    private func plansSummary(_ plan: CyclePlan) -> String {
        var parts: [String] = []
        if !plan.unfinished.isEmpty { parts.append("\(plan.unfinished.count) unfinished") }
        if plan.queue.state == "unreadable" { parts.append("task queue unreadable") }
        else if plan.queue.open > 0 {
            parts.append("\(plan.queue.open) tasks" + (plan.queue.overdue > 0 ? " (\(plan.queue.overdue) overdue)" : ""))
        }
        if let projects = plan.projects, projects.open > 0 {
            parts.append("\(projects.open) \(projects.open == 1 ? "project" : "projects")")
        }
        parts.append("goals")
        parts.append("improvement plan")
        return parts.joined(separator: " · ")
    }
}

/// One finished cycle in the list: its goal, then one outcome mark and who it was for.
struct CycleRowView: View {
    let row: CycleRow
    /// False when the verdicts could not be read: no outcome is shown rather than a claim dressed as one.
    let judged: Bool
    @Binding var target: RatingTarget?

    var body: some View {
        HStack(alignment: .bottom, spacing: Design.Space.s4) {
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                Text(row.goal ?? row.kind.capitalizedFirst).lineLimit(2)
                ViewThatFits(in: .horizontal) {
                    metadata(compact: false).fixedSize(horizontal: true, vertical: false)
                    metadata(compact: true)
                }
            }
            .accessibilityElement(children: .combine)
            .frame(maxWidth: .infinity, alignment: .leading)
            if row.rateable == true {
                CycleRatingControls(ts: row.id, rating: row.rating, target: $target)
                    .fixedSize()
            }
        }
    }

    private func metadata(compact: Bool) -> some View {
        HStack(spacing: Design.Space.s4) {
            if judged { CycleOutcomeMark(outcome: CycleOutcome(row), compact: compact) }
            Text(meta).font(Design.Text.metadata).foregroundStyle(Color.textSecondary).lineLimit(1)
        }
    }

    private var meta: String {
        var parts = [row.at.map { Stamp.time($0) } ?? "time unknown"]
        if row.kind != "cycle", row.goal != nil { parts.append(row.kind.capitalizedFirst) }   // else it is the title
        if row.origin == "operator" { parts.append("you asked") }
        if row.delivered { parts.append("sent to you") }
        return parts.joined(separator: " · ")
    }
}

struct CycleRatingControls: View {
    let ts: String
    let rating: Rating?
    @Binding var target: RatingTarget?
    @Environment(CyclesStore.self) private var cycles

    var body: some View {
        HStack(spacing: 0) {
            ThumbButton(thumb: "up", rating: rating) { tap("up") }
            ThumbButton(thumb: "down", rating: rating) { tap("down") }
            if let rating {
                RatingState(rating: rating) { if let sheet = actions.sending(rating) { target = sheet } }
                    .padding(.leading, Design.Space.s4)
            }
        }
        .disabled(cycles.ratingInFlight(ts))
    }

    private func tap(_ thumb: String) {
        if let sheet = actions.tap(thumb, current: rating) { target = sheet }
    }

    private var actions: RatingActions {
        RatingActions(
            rate: { thumb, reason, _ in await cycles.rate(ts: ts, thumb: thumb, reason: reason) },
            clear: { id in await cycles.clearRating(id, ts: ts) },
            send: { id, reason in await cycles.sendRating(id, ts: ts, reason: reason) },
            error: { cycles.ratingError?.message }
        )
    }
}

/// The one outcome mark: the judge's verdict, or the instance's claim said as unchecked.
struct CycleOutcomeMark: View {
    let outcome: CycleOutcome
    var compact = false

    var body: some View {
        if outcome != .none {
            HStack(spacing: Design.Space.s4) {
                Image(systemName: outcome.symbol)
                if !compact { Text(outcome.label) }
            }
            .font(Design.Text.metadata)
            .foregroundStyle(tone)
            .lineLimit(1)
            .fixedSize()
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(outcome.label)
        }
    }

    private var tone: Color {
        switch outcome {
        case .judged(.yes): Color.brand
        case .judged(.partial), .claimed(.partial): Color.warning
        case .judged(.no), .claimed(.no), .unfinished: Color.danger
        default: Color.textSecondary
        }
    }
}

/// The instance's own working state, one tap away from the panel: what it left unfinished, its task queue, projects,
/// goals and improvement plan.
struct CyclePlansView: View {
    let plan: CyclePlan
    let read: ReadState
    @Environment(CyclesStore.self) private var cycles
    @Binding var selecting: ChatScreenModel.Selecting?
    #if os(macOS)
    @Environment(\.dismiss) private var dismiss
    @State private var pageWidth: CGFloat = 0
    #endif

    var body: some View {
        List {
            LoadWarnings(read.failure) { await cycles.refresh() }
            if read.isUpdating(hasRows: true) { LoadUpdating() }
            if read.confirmed || !plan.unfinished.isEmpty {
                Section("Left unfinished") { CycleLines(values: plan.unfinished, empty: "nothing recorded") }
            }
            if let step = plan.nextStep {
                Section("Its next step") {
                    Text(step.action)
                    if let revise = step.reviseIf, !revise.isEmpty { CycleLine(label: "Revise if", value: revise) }
                    CycleLine(label: "Set by the cycle of", value: step.at.map { Stamp.short($0) })
                }
            }
            if !plan.check.skipped.isEmpty {
                Section("Last skipped check") { Text(plan.check.skipped) }
            }
            Section(queueTitle) {
                if plan.queue.state == "none" {
                    if read.confirmed { Text("no task queue") }
                }
                else if plan.queue.state == "unreadable" {
                    Text(plan.queue.error).foregroundStyle(Color.danger)
                } else if plan.queue.rows.isEmpty {
                    if read.confirmed { Text("no open tasks") }
                } else {
                    ForEach(plan.queue.rows, id: \.id) { row in
                        VStack(alignment: .leading, spacing: Design.Space.s4) {
                            Text(row.task)
                            Text(queueDue(row)).font(Design.Text.metadata)
                                .foregroundStyle(row.overdue ? Color.danger : Color.textSecondary)
                        }
                    }
                    if plan.queue.open > plan.queue.rows.count {
                        Text("\(plan.queue.open - plan.queue.rows.count) more").foregroundStyle(Color.textSecondary)
                    }
                }
            }
            if let projects = plan.projects {
                Section(read.confirmed || projects.open > 0 ? "Projects · \(projects.open) open" : "Projects") {
                    if !projects.error.isEmpty { Text(projects.error).foregroundStyle(Color.danger) }
                    else if projects.rows.isEmpty {
                        if read.confirmed { Text("no projects") }
                    }
                    else { ForEach(projects.rows, id: \.id) { ProjectRow(project: $0) } }
                }
            }
            Section {
                UXDisclosure {
                    if !plan.goalsError.isEmpty { Text(plan.goalsError).foregroundStyle(Color.danger) }
                    else if plan.goals.isEmpty {
                        if read.confirmed { Text("nothing recorded") }
                    }
                    else { MessageMarkdown(source: plan.goals) }
                } label: {
                    Text("Goals").textSelection(.disabled)
                }
                UXDisclosure {
                    if !plan.improvementError.isEmpty { Text(plan.improvementError).foregroundStyle(Color.danger) }
                    else if let improvement = plan.improvement {
                        CycleLine(label: "From", value: improvement.at.map { Stamp.full($0) })
                        MessageMarkdown(source: improvement.text)
                    } else if read.confirmed { Text("no improvement plan recorded") }
                } label: {
                    Text("Improvement plan").textSelection(.disabled)
                }
            }
        }
        .listStyle(.plain)
        .scrollContentBackground(.hidden)
        .background(Color.elevated)
        .textSelection(.enabled)
        .environment(\.quoteSource, "From your plans")
        .safeAreaInset(edge: .bottom, spacing: 0) {
            CycleFeedbackField(page: "plans", quote: "About your plans")
        }
        .uxScreen("plans")
        .navigationTitle("Its plans")
        #if os(macOS)
        .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { pageWidth = $0 }
        .inspectorPage()
        #else
        .navigationBarTitleDisplayMode(.inline)
        #endif
        .toolbar {
            #if os(macOS)
            InspectorHeader(title: "Its plans", width: pageWidth, buttons: 1, menus: 0,
                            symbol: "chevron.left", label: "Back", action: { dismiss() }) { selectText }
            #else
            ToolbarItem(placement: .primaryAction) { selectText }
            #endif
        }
    }

    private var selectText: some View {
        Button {
            selecting = .init(text: CycleWords.readable(plan), source: "From your plans")
        } label: {
            Label("Select text", systemImage: "selection.pin.in.out")
        }
        .help("Select text")
    }

    private var queueTitle: String {
        guard plan.queue.state != "none", plan.queue.state != "unreadable" else { return "Task queue" }
        guard read.confirmed || plan.queue.open > 0 else { return "Task queue" }
        return "Task queue · \(plan.queue.open) open" + (plan.queue.overdue > 0 ? " · \(plan.queue.overdue) overdue" : "")
    }

    private func queueDue(_ row: CyclePlan.Queue.Row) -> String {
        let late = row.overdue ? "overdue · " : ""
        if let text = row.dueAtText { return late + text }
        guard let date = row.dueAt else { return late + "due now" }
        if row.dueAtIsDate {
            let formatter = DateFormatter()
            formatter.timeZone = TimeZone(secondsFromGMT: 0)
            formatter.dateStyle = .medium
            formatter.timeStyle = .none
            return late + "due " + formatter.string(from: date)
        }
        return late + "due " + Stamp.short(date)
    }
}

struct CycleFeedbackField: View {
    let page: String
    let quote: String
    @Environment(CyclesStore.self) private var cycles
    @Environment(ChatScreenModel.self) private var screen
    @State private var dictation = FieldDictation()
    @State private var finishing = false
    @FocusState private var focused: Bool

    private var text: Binding<String> {
        Binding(get: { cycles.feedbackText(for: page) }, set: { cycles.setFeedbackText($0, for: page) })
    }

    private var prompt: LocalizedStringKey { "Write feedback to \(cycles.instance)…" }

    private var canSend: Bool {
        !finishing && !cycles.feedbackInFlight(page) && (dictation.hasPendingAudio || !text.wrappedValue.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
    }

    var body: some View {
        if !screen.archived {
            HStack(alignment: .bottom, spacing: Design.Space.s8) {
                HStack(alignment: .bottom, spacing: Design.Space.s4) {
                    field
                        .frame(minHeight: DictateButton.compactSide)      // one line centred on 🎙
                    DictateButton(dictation, text: text, instance: cycles.instance)
                }
                    .padding(Design.Space.s8)
                    // The panel is `elevated` itself: the same colour would leave the field without an edge.
                    .background(Color.canvas, in: RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous))
                    .overlay(RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous)
                        .strokeBorder(Color.hairline))
                    .disabled(finishing || cycles.feedbackInFlight(page))
                Button(action: send) {
                    Image(systemName: "arrow.up")
                        #if os(iOS)
                        .frame(minWidth: 28, minHeight: 28)      // a finger's room
                        #endif
                }
                .compactPrimary()
                .accessibilityLabel("Send feedback")
                .disabled(!canSend)
            }
            .padding(Design.Space.s8)
            .background(Color.elevated)
            #if os(macOS)
            .background {
                if focused {
                    // Take ⌘Return even for an empty draft so it does not reach Chat → Send.
                    Button("") { if canSend { send() } }
                        .keyboardShortcut(.return, modifiers: .command)
                        .opacity(0)
                        .frame(width: 0, height: 0)
                        .accessibilityHidden(true)
                }
            }
            #endif
        }
    }

    @ViewBuilder
    private var field: some View {
        #if os(macOS)
        // Return ends editing in a Mac TextField. Size a TextEditor with its hidden text instead.
        Text(text.wrappedValue + "\u{200B}")
            .lineLimit(1...5)
            .padding(.horizontal, 5)
            .hidden()
            .frame(maxWidth: .infinity, alignment: .leading)
            .overlay {
                TextEditor(text: text)
                    .scrollContentBackground(.hidden)
                    .scrollIndicators(.never)
                    .focused($focused)
                    .accessibilityLabel(Text(prompt))
            }
            .overlay(alignment: .topLeading) {
                if text.wrappedValue.isEmpty {
                    Text(prompt).foregroundStyle(Color.textTertiary)
                        .padding(.horizontal, 5)
                        .allowsHitTesting(false)
                        .accessibilityHidden(true)
                }
            }
            .font(.body)
        #else
        TextField(prompt, text: text, axis: .vertical)
            .lineLimit(1...5)
            .textFieldStyle(.plain)
            .focused($focused)
        #endif
    }

    private func send() {
        guard canSend else { return }
        let textAtSend = dictation.phase == .idle ? text.wrappedValue : nil
        if textAtSend == nil { dictation.hold(text) }
        finishing = true
        let cid = screen.chat.chatID
        Task {
            defer { finishing = false }
            if textAtSend == nil, !(await dictation.finishForSend(timeout: .seconds(4))) { return }
            let feedback = textAtSend ?? text.wrappedValue
            guard !feedback.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return }
            await cycles.sendFeedback(page: page, quote: quote, cid: cid, text: feedback)
        }
    }
}

extension String {
    /// "in a cycle" → "In a cycle": only the first letter, unlike `capitalized`.
    var capitalizedFirst: String { prefix(1).uppercased() + dropFirst() }
}

/// One of the instance's projects: an open one with how it stands against its boundaries, a closed one with its
/// outcome and evidence; both with what "done" means.
struct ProjectRow: View {
    let project: CyclePlan.Project

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            Text(project.name).fontWeight(.semibold)
            if project.isOpen {
                if let health = project.health {
                    Text(health).foregroundStyle(healthColor(health))
                }
                CycleLine(label: "Due", value: due)
                Text(usage).font(Design.Text.metadata)
            } else {
                Text(project.status.capitalized + (project.closedAt.map { " · \(Stamp.short($0))" } ?? ""))
                if let evidence = project.evidence, !evidence.isEmpty { Text(evidence) }
            }
            Text("Done means: \(project.success)").font(Design.Text.metadata).foregroundStyle(Color.textSecondary)
        }
    }

    private var due: String? {
        guard let deadline = project.deadline else { return nil }
        let left = project.hoursLeft.map { $0 > 0 ? " · \(String(format: "%.1f", $0)) h left" : " · past" } ?? ""
        return Stamp.short(deadline) + left
    }

    private var usage: String {
        var parts = ["calls \(project.calls ?? 0)/\(project.budgetCalls.map(String.init) ?? "unbounded")"]
        if let usd = project.usd {
            parts.append(String(format: "$%.2f", usd) + "/" + (project.budgetUsd.map { String(format: "$%.2f", $0) } ?? "unbounded"))
        }
        return parts.joined(separator: " · ")
    }

    private func healthColor(_ health: String) -> Color {
        if health.hasPrefix("past boundary") { return Color.danger }
        if health.hasPrefix("at risk") { return Color.warning }
        return Color.textSecondary
    }
}

struct CycleLine: View {
    let label: String
    let value: String?
    var body: some View { Text("\(label): \(value.flatMap { $0.isEmpty ? nil : $0 } ?? "unknown")") }
}

struct CycleLines: View {
    let values: [String]
    var empty = "nothing recorded"
    var body: some View {
        if values.isEmpty { Text(empty) }
        else { ForEach(Array(values.enumerated()), id: \.offset) { _, text in MessageMarkdown(source: text) } }
    }
}
