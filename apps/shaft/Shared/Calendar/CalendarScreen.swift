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

    var body: some View {
        Group {
            if let instance {
                CalendarAgendaScreen(store: CalendarStore(client: client, instance: instance),
                                     openThread: openThread, openMeeting: openMeeting,
                                     joinAndRecord: joinAndRecord, recording: recording)
                    .id(Identity(client: ObjectIdentifier(client), instance: instance))
            } else if instances.loaded {
                ContentUnavailableView("Choose an Instance", systemImage: "calendar",
                                       description: Text("Select an instance in the sidebar to use Calendar."))
            } else {
                ProgressView()
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Color.canvas)
        .navigationTitle("Calendar")
        #if os(iOS)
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
    @Environment(InstancesStore.self) private var instances
    @State private var date = CalendarDate.calendar.startOfDay(for: .now)
    @State private var pickingDate = false
    @State private var access = false
    #if os(iOS)
    @State private var detail: CalendarEvent?
    #endif

    private var window: AgendaWindow { AgendaWindow(start: CalendarDate.calendar.startOfDay(for: date)) }

    var body: some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: Design.Space.s12, pinnedViews: [.sectionHeaders]) {
                    header.id("calendar-header")
                    if let error = store.loadError {
                        banner(error.message)
                    }
                    if let listing = store.listing, store.loadedWindow == window {
                        agenda(listing)
                    } else if store.loadError == nil {
                        ProgressView().frame(maxWidth: .infinity)
                    }
                }
                .frame(maxWidth: 680, alignment: .leading)
                .padding(Design.Space.gutter)
                .frame(maxWidth: .infinity)
            }
            .onChange(of: window) { proxy.scrollTo("calendar-header", anchor: .top) }
        }
        .task(id: window) { await store.refresh(window) }
        .refreshable { await store.refresh(window) }
        .toolbar {
            ToolbarItem(placement: .primaryAction) {
                Button {
                    Task { await store.refresh(window) }
                } label: {
                    Label("Refresh", systemImage: "arrow.clockwise")
                }
            }
        }
        .sheet(isPresented: $access, onDismiss: { Task { await store.refresh(window) } }) {
            InstanceSettingsView(store: instances.settings(store.instance), services: instances.services)
                .environment(instances)
                .environment(\.instanceAccessOnly, true)
        }
        #if os(iOS)
        .sheet(item: $detail) { event in
            NavigationStack {
                ScrollView {
                    eventSummary(event, expanded: true)
                        .padding(Design.Space.gutter)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .background(Color.canvas)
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
        .task(id: store.notice) {
            guard store.notice != nil else { return }
            try? await Task.sleep(for: .seconds(4))
            if !Task.isCancelled { store.notice = nil }
        }
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            Text("Calendar for \(store.instance)")
                .font(.headline)
                .foregroundStyle(Color.textPrimary)
            HStack(spacing: Design.Space.s8) {
                Button { move(-14) } label: { Label("Previous Two Weeks", systemImage: "chevron.left").labelStyle(.iconOnly) }
                Button { move(14) } label: { Label("Next Two Weeks", systemImage: "chevron.right").labelStyle(.iconOnly) }
                Button {
                    pickingDate = true
                } label: {
                    Label(date.formatted(.dateTime.month(.abbreviated).day().year()), systemImage: "calendar")
                }
                .accessibilityHint("Choose the first day of the agenda")
                .popover(isPresented: $pickingDate) {
                    DatePicker("First day", selection: $date, displayedComponents: .date)
                        .labelsHidden()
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

    @ViewBuilder
    private func agenda(_ listing: CalendarListing) -> some View {
        ForEach(listing.problems, id: \.account) { problem in
            banner("\(problem.account) · \(problem.message)")
        }
        if listing.accounts == 0 {
            ContentUnavailableView {
                Label("No Google Account Connected", systemImage: "calendar")
            } description: {
                Text("Connect a Google account in the instance’s Access settings.")
            } actions: {
                Button("Open Access Settings") { access = true }
                    .buttonStyle(.borderedProminent)
            }
        }
        let days = window.days(in: listing)
        if days.isEmpty && listing.accounts > 0 {
            ContentUnavailableView("No Events", systemImage: "calendar",
                                   description: Text("This two-week window has no events."))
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

    private func banner(_ message: String) -> some View {
        Label(message, systemImage: "exclamationmark.triangle")
            .font(.footnote)
            .foregroundStyle(Color.warning)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(Design.Space.s12)
            .background(Color.warning.opacity(0.10), in: RoundedRectangle(cornerRadius: Design.Radius.card))
    }

    private func eventRow(_ event: CalendarEvent) -> some View {
        HStack(alignment: .top, spacing: Design.Space.s12) {
            #if os(iOS)
            Button { detail = event } label: { eventSummary(event) }
                .buttonStyle(.plain)
                .accessibilityHint("Shows event details")
            #else
            eventSummary(event)
            #endif
            Menu {
                actions(event)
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
        .contextMenu { actions(event) }
    }

    private func eventSummary(_ event: CalendarEvent, expanded: Bool = false) -> some View {
        let ended = CalendarDate.parse(event.end, allDay: event.allDay).map { $0 <= .now } ?? false
        let people = expanded ? event.people[...] : event.people.prefix(3)
        let more = event.people.count - people.count
        return HStack(alignment: .top, spacing: Design.Space.s8) {
            Circle()
                .fill(eventColor(event.color))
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

    private func eventColor(_ hex: String) -> Color {
        guard hex.count == 7, hex.first == "#", let rgb = UInt32(hex.dropFirst(), radix: 16) else { return .brand }
        return Color(red: Double(rgb >> 16) / 255, green: Double((rgb >> 8) & 255) / 255, blue: Double(rgb & 255) / 255)
    }

    @ViewBuilder
    private func actions(_ event: CalendarEvent) -> some View {
        Button(event.threadId == nil ? "Open Thread" : "Go to Thread", systemImage: "bubble.left") {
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
            run {
                let answer = try await store.thread(for: event, prepare: true)
                store.notice = answer.prepared ? "Preparation requested in the event thread." : "Preparation was skipped."
                await store.refreshCurrent()
            }
        }
        .disabled(store.working)
        if let url = event.joinUrl, CalendarDate.parse(event.end, allDay: event.allDay).map({ $0 > .now }) == true {
            Button("Join & Record", systemImage: "record.circle") { run { try await joinAndRecord(url) } }
                .disabled(store.working || recording)
        }
        if let id = event.meetingId {
            Button("Transcript", systemImage: "doc.text") { openMeeting(id) }
        }
        if event.recurring {
            Button(event.muted ? "Unmute Series" : "Mute Series", systemImage: event.muted ? "bell" : "bell.slash") {
                run {
                    try await store.mute(event)
                    await store.refreshCurrent()
                }
            }
            .disabled(store.working)
        }
    }

    private func proposalRow(_ proposal: CalendarProposal) -> some View {
        let card = RoundedRectangle(cornerRadius: Design.Radius.card)
        return VStack(alignment: .leading, spacing: Design.Space.s4) {
            Text(AgendaItem.proposal(proposal).timeLabel).font(.caption.monospacedDigit())
            Text(proposal.headline).font(.subheadline.weight(.semibold)).foregroundStyle(Color.textPrimary)
            Text(proposal.title)
            Text("\(proposal.instance) · \(proposal.calendar)").font(.caption)
            HStack {
                Button("Approve") { decide(proposal, .approve) }
                    .buttonStyle(.borderedProminent)
                    .tint(Color.brand)
                Button("Decline", role: .destructive) { decide(proposal, .decline) }
                    .buttonStyle(.bordered)
            }
            .disabled(store.working)
        }
        .foregroundStyle(Color.textSecondary)
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(Design.Space.s12)
        .background(Color.elevated, in: card)
        .overlay {
            card.strokeBorder(Color.textTertiary, style: StrokeStyle(lineWidth: 1, dash: [4, 4]))
                .allowsHitTesting(false)
        }
    }

    private func decide(_ proposal: CalendarProposal, _ decision: Approval.Decision) {
        run {
            let answer = try await store.decide(proposal, decision)
            await store.refreshCurrent()
            if answer.state == .failed {
                store.actionMessage = answer.result.isEmpty ? "The calendar change could not be submitted." : answer.result
            }
        }
    }

    private func move(_ days: Int) {
        date = CalendarDate.calendar.date(byAdding: .day, value: days, to: date) ?? date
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
