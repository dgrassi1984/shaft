import SHAFTKit
import SwiftUI

struct CalendarRow: View {
    let open: () -> Void

    var body: some View {
        Button(action: open) {
            Label("Calendar", systemImage: "calendar")
                .frame(maxWidth: .infinity, alignment: .leading)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}

struct CalendarScreen: View {
    let client: APIClient
    let instance: String?
    let openThread: (ChatSelection) -> Void
    let openMeeting: (String) -> Void
    let joinAndRecord: (URL) async throws -> Void
    let recording: Bool
    @Environment(InstancesStore.self) private var instances
    #if os(macOS)
    @Environment(\.windowTitle) private var windowTitle
    #endif

    var body: some View {
        Group {
            if let instance {
                CalendarAgendaScreen(store: CalendarStore(client: client, instance: instance),
                                     openThread: openThread, openMeeting: openMeeting,
                                     joinAndRecord: joinAndRecord, recording: recording)
                    .id(Identity(client: ObjectIdentifier(client), instance: instance))
            } else {
                Group {
                    if let error = instances.error, instances.instances.isEmpty {
                        LoadWarnings(error.message) { await instances.refresh() }
                            .padding(Design.Space.gutter)
                    } else if instances.listConfirmed || !instances.instances.isEmpty {
                        ContentUnavailableView("Choose an Instance", systemImage: "calendar",
                                               description: Text("Select an instance in the sidebar to use Calendar."))
                    } else {
                        LoadPending("Loading instances…")
                    }
                }
                #if os(macOS)
                .pageActions(title: String(localized: "Calendar")) { EmptyView() }
                #endif
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .uxScreen("calendar")
        .background(Color.canvas)
        #if os(macOS)
        .navigationTitle(windowTitle ?? String(localized: "Calendar"))
        #else
        .navigationTitle("Calendar")
        .navigationBarTitleDisplayMode(.inline)
        #endif
    }

    private struct Identity: Hashable {
        let client: ObjectIdentifier
        let instance: String
    }
}

private struct CalendarAgendaScreen: View {
    @State var store: CalendarStore
    let openThread: (ChatSelection) -> Void
    let openMeeting: (String) -> Void
    let joinAndRecord: (URL) async throws -> Void
    let recording: Bool
    @Environment(AppModel.self) private var model
    @Environment(InstancesStore.self) private var instances
    #if os(iOS)
    @Environment(\.horizontalSizeClass) private var horizontalSizeClass
    #endif
    @Environment(\.pageChrome) private var pageChrome
    @AppStorage(CalendarViewMode.storageKey) private var storedView = ""
    @State private var date = CalendarDate.calendar.startOfDay(for: .now)
    @State private var pickingDate = false
    @State private var access = false
    #if os(iOS)
    @State private var detail: CalendarEvent?
    #endif

    private var isCompact: Bool {
        #if os(iOS)
        horizontalSizeClass == .compact
        #else
        false
        #endif
    }

    private var mode: CalendarViewMode {
        CalendarViewMode.resolve(stored: storedView, compactWidth: isCompact)
    }

    private var modeBinding: Binding<CalendarViewMode> {
        Binding(get: { mode }, set: { storedView = $0.rawValue })
    }

    /// What the agenda is asked for: these days, while they are on screen.
    private struct Asked: Equatable {
        let window: AgendaWindow
        let shown: Bool
    }

    private var window: AgendaWindow {
        switch mode {
        case .agenda: AgendaWindow.agenda(from: date)
        case .week: AgendaWindow.week(containing: date)
        }
    }

    private var windowRead: ReadState {
        store.requestedWindow == window ? store.windowRead : ReadState()
    }

    private var actions: CalendarActions {
        CalendarActions(
            store: store,
            instances: instances,
            openThread: openThread,
            openMeeting: openMeeting,
            joinAndRecord: joinAndRecord,
            recording: recording,
            review: { model.openApproval = $0 }
        )
    }

    var body: some View {
        VStack(spacing: 0) {
            header
                .frame(maxWidth: mode == .agenda ? 680 : .infinity, alignment: .leading)
                .padding(.horizontal, Design.Space.gutter)
                .padding(.vertical, Design.Space.s12)
                .frame(maxWidth: .infinity)
            Divider()
            if let failure = windowRead.failure {
                LoadWarnings(failure) { await store.refresh(window) }
                    .frame(maxWidth: mode == .agenda ? 680 : .infinity, alignment: .leading)
                    .padding(.horizontal, Design.Space.gutter)
                    .padding(.top, Design.Space.s12)
            }
            content
        }
        // Shown again from behind another tab, it asks again: events move while nobody looks.
        .task(id: Asked(window: window, shown: pageChrome != .hidden)) {
            if pageChrome != .hidden { await store.refresh(window) }
        }
        #if os(macOS)
        .pageActions(title: String(localized: "Calendar")) { refreshButton }
        #else
        .toolbar {
            ToolbarItem(placement: .primaryAction) { refreshButton }
        }
        #endif
        .sheet(isPresented: $access, onDismiss: { Task { await store.refresh(window) } }) {
            InstanceSettingsView(store: instances.settings(store.instance), services: instances.services)
                .environment(instances)
                .environment(\.instanceAccessOnly, true)
                .staysThroughQuit()
        }
        #if os(iOS)
        .sheet(item: $detail) { event in
            NavigationStack {
                ScrollView {
                    CalendarEventCard(event: store.listing?.events.first { $0.id == event.id } ?? event, actions: actions) {
                        detail = nil
                    }
                        .padding(Design.Space.gutter)
                }
                .background(Color.canvas)
                .uxScreen("event")
                .navigationTitle("Event Details")
                .navigationBarTitleDisplayMode(.inline)
                .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { detail = nil } } }
            }
        }
        #endif
        .alert("Calendar", isPresented: Binding(get: { store.actionMessage != nil },
                                                set: { if !$0 { store.actionMessage = nil } })) {
            if let fix = store.actionFix {
                GoogleFixButtons(fix: fix) { store.actionMessage = $0 }
            }
            Button("OK", role: .cancel) {}
        } message: {
            Text(store.actionMessage ?? "")
        }
        .safeAreaInset(edge: .bottom) {
            if let notice = store.notice {
                Label(notice, systemImage: "checkmark.circle")
                    .font(.callout)
                    .foregroundStyle(Color.brand)
                    .padding(Design.Space.s12)
                    .frame(maxWidth: .infinity)
                    .background(Color.elevated)
            }
        }
        // Pause the notice's expiry while the page is behind another tab.
        .task(id: pageChrome == .hidden ? nil : store.notice) {
            guard pageChrome != .hidden, store.notice != nil else { return }
            try? await Task.sleep(for: .seconds(4))
            if !Task.isCancelled { store.notice = nil }
        }
    }

    private var refreshButton: some View {
        Button {
            Task { await store.refresh(window) }
        } label: {
            Label("Refresh", systemImage: "arrow.clockwise")
        }
    }

    @ViewBuilder
    private var content: some View {
        switch mode {
        case .agenda:
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: Design.Space.s12, pinnedViews: [.sectionHeaders]) {
                        Color.clear.frame(height: 0).id("calendar-agenda-top")
                        if let listing = store.listing, store.loadedWindow == window {
                            agenda(listing)
                        } else if windowRead.isPending(hasRows: false) {
                            LoadPending("Loading calendar…")
                        }
                    }
                    .frame(maxWidth: 680, alignment: .leading)
                    .padding(Design.Space.gutter)
                    .frame(maxWidth: .infinity)
                }
                .refreshable {
                    UXLog.shared.record(.control, "refresh", at: UXPlace(file: #fileID, line: #line, function: #function))
                    await store.refresh(window)
                }
                .onChange(of: window) { proxy.scrollTo("calendar-agenda-top", anchor: .top) }
            }

        case .week:
            if let listing = store.listing, store.loadedWindow == window {
                CalendarWeekView(listing: listing, selectedDate: date, actions: actions, read: windowRead) {
                    access = true
                }
            } else if windowRead.isPending(hasRows: false) {
                LoadPending("Loading calendar…")
            } else {
                Spacer(minLength: 0)
            }
        }
    }

    private var header: some View {
        let step = mode == .week ? 7 : 14
        let prevLabel = mode == .week ? "Previous Week" : "Previous Two Weeks"
        let nextLabel = mode == .week ? "Next Week" : "Next Two Weeks"

        return VStack(alignment: .leading, spacing: Design.Space.s8) {
            HStack(spacing: Design.Space.s12) {
                Text("Calendar for \(store.instance)")
                    .font(.headline)
                    .foregroundStyle(Color.textPrimary)
                    .lineLimit(1)
                Spacer(minLength: Design.Space.s8)
                Picker("Calendar View", selection: modeBinding) {
                    ForEach(CalendarViewMode.allCases) { item in
                        Text(item.title).tag(item)
                    }
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .fixedSize()
            }
            HStack(spacing: Design.Space.s8) {
                Button { move(-step) } label: { Label(prevLabel, systemImage: "chevron.left").labelStyle(.iconOnly) }
                Button { move(step) } label: { Label(nextLabel, systemImage: "chevron.right").labelStyle(.iconOnly) }
                Button {
                    pickingDate = true
                } label: {
                    Label(dateButtonLabel, systemImage: "calendar")
                        .lineLimit(1)
                }
                .accessibilityHint(mode == .week ? "Choose a date in the week" : "Choose the first day of the agenda")
                .popover(isPresented: $pickingDate) {
                    DatePicker(mode == .week ? "Date" : "First day", selection: $date, displayedComponents: .date)
                        .labelsHidden()
                        .uxScreen("calendar.date.picker")
                        .datePickerStyle(.graphical)
                        .padding(Design.Space.s16)
                        .frame(minWidth: 280, idealWidth: 310)
                        .onChange(of: date) { pickingDate = false }
                }
                Button("Today") { date = CalendarDate.calendar.startOfDay(for: .now) }
            }
            .buttonStyle(.bordered)
        }
    }

    private var dateButtonLabel: String {
        switch mode {
        case .agenda:
            return date.formatted(.dateTime.month(.abbreviated).day().year())
        case .week:
            let start = window.start
            let end = window.end
            if start < end {
                return (start..<end).formatted(.interval.month(.abbreviated).day().year())
            }
            return start.formatted(.dateTime.month(.abbreviated).day().year())
        }
    }

    @ViewBuilder
    private func agenda(_ listing: CalendarListing) -> some View {
        let days = window.days(in: listing)
        let hasRows = !days.isEmpty
        let read = windowRead
        if read.isUpdating(hasRows: hasRows) {
            LoadUpdating()
        }
        ForEach(listing.problems, id: \.account) { problem in
            CalendarProblemBanner(message: "\(problem.account) · \(problem.message)")
        }
        if read.isPending(hasRows: hasRows) {
            LoadPending("Loading calendar…")
        } else if read.confirmed && listing.problems.isEmpty && listing.accounts == 0 {
            CalendarNoAccountView { access = true }
                .frame(maxWidth: .infinity)
        } else if read.isEmpty(hasRows: hasRows) && listing.problems.isEmpty && listing.accounts > 0 {
            ContentUnavailableView("No Events", systemImage: "calendar",
                                   description: Text("This two-week window has no events."))
                .frame(maxWidth: .infinity)
        }
        ForEach(days) { day in
            Section {
                ForEach(day.items) { item in
                    switch item {
                    case .event(let event): eventRow(event)
                    case .proposal(let proposal): proposalRow(proposal)
                    }
                }
            } header: {
                Text(day.label)
                    .font(.headline)
                    .foregroundStyle(Color.textPrimary)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.vertical, Design.Space.s8)
                    .background(Color.canvas)
                    .accessibilityAddTraits(.isHeader)
            }
        }
    }

    private func eventRow(_ event: CalendarEvent) -> some View {
        HStack(alignment: .top, spacing: Design.Space.s12) {
            #if os(iOS)
            Button { detail = event } label: { CalendarEventSummary(event: event, actions: actions) }
                .buttonStyle(.plain)
                .accessibilityHint("Shows event details")
            #else
            CalendarAgendaEvent(event: event, actions: actions)
            #endif
            Menu {
                actions.eventMenu(event)
            } label: {
                Label("Event Actions", systemImage: "ellipsis.circle").labelStyle(.iconOnly)
            }
            #if os(macOS)
            .menuStyle(.borderlessButton)
            #endif
            .fixedSize()
        }
        .padding(Design.Space.s12)
        .background(Color.elevated, in: RoundedRectangle(cornerRadius: Design.Radius.card))
        .contextMenu { actions.eventMenu(event) }
    }

    private func proposalRow(_ proposal: CalendarProposal) -> some View {
        let card = RoundedRectangle(cornerRadius: Design.Radius.card)
        return CalendarProposalContent(proposal: proposal, actions: actions)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(Design.Space.s12)
            .background(Color.elevated, in: card)
            .overlay {
                card.strokeBorder(Color.textTertiary, style: StrokeStyle(lineWidth: 1, dash: [4, 4]))
                    .allowsHitTesting(false)
            }
            .contextMenu { actions.proposalMenu(proposal) }
    }

    private func move(_ days: Int) {
        date = CalendarDate.calendar.date(byAdding: .day, value: days, to: date) ?? date
    }
}

@MainActor
struct CalendarActions {
    let store: CalendarStore
    let instances: InstancesStore
    let openThread: (ChatSelection) -> Void
    let openMeeting: (String) -> Void
    let joinAndRecord: (URL) async throws -> Void
    let recording: Bool
    /// Opens the proposal's card in Approvals. The calendar shows only its time and title, so it is approved there,
    /// where who would be told and everything that changes are on screen.
    let review: (String) -> Void

    func eventColor(_ hex: String?) -> Color {
        hex.flatMap { Color(hexRGB: $0) } ?? .brand
    }

    /// What an event offers in a menu: its actions, and its meeting's link.
    @ViewBuilder
    func eventMenu(_ event: CalendarEvent) -> some View {
        eventActions(event)
        if let url = event.connectURL {
            Divider()
            Link(destination: url) { Label("Join at \(TextLinks.label(for: url))", systemImage: "video") }
            joinAndRecordButton(event)
            Button("Copy Meeting Link", systemImage: "doc.on.doc") { Clipboard.copy(url.absoluteString) }
        }
    }

    @ViewBuilder
    func joinAndRecordButton(_ event: CalendarEvent, onTrigger: (() -> Void)? = nil) -> some View {
        if let url = event.joinUrl, CalendarDate.parse(event.end, allDay: event.allDay).map({ $0 > .now }) == true {
            Button("Join & Record", systemImage: "record.circle") {
                onTrigger?()
                run { try await joinAndRecord(url) }
            }
            .disabled(store.working || recording)
        }
    }

    @ViewBuilder
    func eventActions(_ event: CalendarEvent, onTrigger: (() -> Void)? = nil) -> some View {
        Button(event.threadId == nil ? "Open Thread" : "Go to Thread", systemImage: "bubble.left") {
            onTrigger?()
            run {
                if let id = event.threadId {
                    try await showThread(id)
                } else {
                    let answer = try await store.thread(for: event, prepare: false)
                    try await showThread(answer.threadId)
                }
            }
        }
        .disabled(store.working)
        Button("Prepare Now", systemImage: "sparkles") {
            onTrigger?()
            run {
                let answer = try await store.thread(for: event, prepare: true)
                store.notice = answer.prepared ? "Preparation requested in the event thread." : "Preparation was skipped."
                await store.refreshCurrent()
            }
        }
        .disabled(store.working)
        if let id = event.meetingId {
            Button("Transcript", systemImage: "doc.text") {
                onTrigger?()
                openMeeting(id)
            }
        }
        if event.recurring {
            Button(event.muted ? "Unmute Series" : "Mute Series", systemImage: event.muted ? "bell" : "bell.slash") {
                onTrigger?()
                run {
                    let muted = try await store.mute(event)
                    store.notice = muted
                        ? "Series muted: no new threads will open for «\(event.title)»."
                        : "Series unmuted: threads will open again for «\(event.title)»."
                    await store.refreshCurrent()
                }
            }
            .disabled(store.working)
        }
    }

    @ViewBuilder
    func proposalMenu(_ proposal: CalendarProposal, onTrigger: (() -> Void)? = nil) -> some View {
        Button("Review…", systemImage: "checkmark.seal") {
            onTrigger?()
            review(proposal.id)
        }
        Button("Decline", systemImage: "xmark", role: .destructive) {
            onTrigger?()
            decide(proposal, .decline)
        }
        .disabled(store.working)
    }

    func decide(_ proposal: CalendarProposal, _ decision: Approval.Decision) {
        run {
            let answer = try await store.decide(proposal, decision)
            await store.refreshCurrent()
            if answer.state == .failed {
                store.actionMessage = answer.result.isEmpty ? "The calendar change could not be submitted." : answer.result
            }
        }
    }

    private func showThread(_ id: String) async throws {
        let selection = ChatSelection(store.instance, .thread(id))
        if instances.resolve(selection).isEarlier {
            await instances.refreshThreads(selection.instance)
            if let error = instances.threadsError[selection.instance] { throw error }
        }
        openThread(selection)
    }

    private func run(_ action: @escaping @MainActor () async throws -> Void) {
        guard !store.working else { return }
        store.working = true
        store.actionFix = nil
        store.notice = nil
        Task {
            defer { store.working = false }
            do {
                try await action()
            } catch {
                if let api = APIError.from(error) {
                    store.actionMessage = api.message
                    if case .server(_, let error) = api { store.actionFix = error.fix }
                }
            }
        }
    }
}

struct CalendarEventSummary: View {
    let event: CalendarEvent
    let actions: CalendarActions

    var body: some View {
        let ended = CalendarDate.parse(event.end, allDay: event.allDay).map { $0 <= .now } ?? false
        let people = event.people.prefix(3)
        let more = event.otherGuestTotal - people.count
        HStack(alignment: .top, spacing: Design.Space.s8) {
            Circle()
                .fill(actions.eventColor(event.color))
                .frame(width: 8, height: 8)
                .padding(.top, 5)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                Text(AgendaItem.event(event).timeLabel)
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(Color.textSecondary)
                Text(event.title)
                    .font(.body.weight(.medium))
                    .foregroundStyle(ended ? Color.textSecondary : Color.textPrimary)
                Text(event.calendar)
                if !people.isEmpty {
                    Label(people.joined(separator: ", ") + (more > 0 ? " +\(more)" : ""), systemImage: "person.2")
                }
                if let location = event.location, !location.isEmpty {
                    Label(location, systemImage: "location")
                }
                if event.response == "declined" {
                    Text("Declined")
                }
                if event.recurring && event.muted {
                    Label("Series muted", systemImage: "bell.slash")
                }
                if event.threadId != nil || event.meetingId != nil {
                    // What the event already has, in sight without opening its actions.
                    HStack(spacing: Design.Space.s12) {
                        if event.threadId != nil { Label("Thread", systemImage: "bubble.left") }
                        if event.meetingId != nil { Label("Recording", systemImage: "waveform") }
                    }
                    .foregroundStyle(Color.accentColor)
                }
            }
            .font(.caption)
            .foregroundStyle(Color.textSecondary)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .contentShape(Rectangle())
        .opacity(event.response == "declined" ? 0.6 : 1)
        .accessibilityElement(children: .combine)
    }
}

#if os(macOS)
/// An event of the agenda, with its card in a popover: a day after another, an all-day event has a row, and a
/// popover, in each.
private struct CalendarAgendaEvent: View {
    let event: CalendarEvent
    let actions: CalendarActions
    @State private var showing = false

    var body: some View {
        Button { showing = true } label: { CalendarEventSummary(event: event, actions: actions) }
            .buttonStyle(.plain)
            .accessibilityHint("Shows event details")
            .popover(isPresented: $showing) {
                CalendarEventPopover(event: event, actions: actions) { showing = false }
                    .uxScreen("event")
            }
    }
}
#endif

struct CalendarProposalContent: View {
    let proposal: CalendarProposal
    let actions: CalendarActions
    var onTrigger: (() -> Void)? = nil

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            Group {
                Text(AgendaItem.proposal(proposal).timeLabel).font(.caption.monospacedDigit())
                Text(proposal.headline).font(.subheadline.weight(.semibold)).foregroundStyle(Color.textPrimary)
                Text(proposal.title)
                Text("\(proposal.instance) · \(proposal.calendar)").font(.caption)
            }
            .foregroundStyle(Color.textSecondary)
            HStack {
                Button("Review…") {
                    onTrigger?()
                    actions.review(proposal.id)
                }
                .buttonStyle(.borderedProminent)
                .tint(Color.brand)
                Button("Decline", role: .destructive) {
                    onTrigger?()
                    actions.decide(proposal, .decline)
                }
                .buttonStyle(.bordered)
            }
            .disabled(actions.store.working)
        }
    }
}

struct CalendarProblemBanner: View {
    let message: String

    var body: some View {
        Label(message, systemImage: "exclamationmark.triangle")
            .font(.footnote)
            .foregroundStyle(Color.warning)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(Design.Space.s12)
            .background(Color.warning.opacity(0.10), in: RoundedRectangle(cornerRadius: Design.Radius.card))
    }
}

struct CalendarNoAccountView: View {
    let openAccess: () -> Void

    var body: some View {
        ContentUnavailableView {
            Label("No Google Account Connected", systemImage: "calendar")
        } description: {
            Text("Connect a Google account in the instance’s Access settings.")
        } actions: {
            Button("Open Access Settings", action: openAccess)
                .buttonStyle(.borderedProminent)
        }
    }
}
