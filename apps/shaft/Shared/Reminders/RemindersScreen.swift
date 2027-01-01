import SHAFTKit
import SwiftUI

/// Reminders (docs/app-api.md "Reminders"): what the instances set, and the operator's own. Due ones first, then the
/// upcoming, undated and finished. Done, Snooze, Cancel and Reopen act at once. When a reminder falls due, SHAFT
/// tells the operator and the chosen instance, if any. Shown in the main
/// window's detail pane, chosen from the sidebar's Reminders row (pushed on the phone, from its chat switcher and due
/// strip) and from a reminder's notification. It sits in the navigation stack of the pane that shows it.
struct RemindersScreen: View {
    let client: APIClient
    /// The reminder a notification tap named: shown highlighted.
    var focus: String? = nil
    @Binding var snoozeFocus: AppModel.ReminderSnoozeFocus?
    let openThread: (ChatSelection) -> Void
    @Environment(InstancesStore.self) private var instances
    @Environment(\.pageChrome) private var pageChrome
    #if os(macOS)
    @Environment(\.windowTitle) private var windowTitle
    #endif
    @State private var store: RemindersStore?
    @State private var composing = false

    var body: some View {
        Group {
            if let store {
                RemindersList(store: store, focus: focus, snoozeFocus: $snoozeFocus, openThread: showThread) {
                    composing = true
                }
            } else {
                LoadPending("Loading reminders…")
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .uxScreen("reminders")
        .background(Color.canvas)
        #if os(macOS)
        .navigationTitle(windowTitle ?? String(localized: "Reminders"))
        .navigationSubtitle(pageChrome == .window ? subtitle : "")
        .pageActions(title: String(localized: "Reminders")) {
            Button {
                if let store { Task { await store.refresh() } }
            } label: {
                Label("Refresh", systemImage: "arrow.clockwise")
            }
            .disabled(store == nil)
            Button { composing = true } label: { Label("New Reminder", systemImage: "plus") }
        }
        #else
        .navigationTitle("Reminders")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItemGroup(placement: .primaryAction) {
                Button { composing = true } label: { Label("New Reminder", systemImage: "plus") }
            }
        }
        #endif
        .sheet(isPresented: $composing) {
            if let store {
                NewReminderForm(store: store) { composing = false }
            }
        }
        // Resume polling with the same store when the tab comes back.
        .task(id: pageChrome == .hidden) {
            guard pageChrome != .hidden else { return }
            let store = self.store ?? RemindersStore(client: client)
            self.store = store
            while !Task.isCancelled {   // a reminder falls due or an instance sets one while this is open
                await store.refresh()
                try? await Task.sleep(for: .seconds(10))
            }
        }
    }

    private func showThread(_ selection: ChatSelection) {
        if instances.resolve(selection).isEarlier {
            // A reminder may have opened a thread since the sidebar's list was read.
            Task {
                await instances.refreshThreads(selection.instance)
                openThread(selection)
            }
        } else {
            openThread(selection)
        }
    }

    #if os(macOS)
    private var subtitle: String {
        guard let store, store.loaded else { return "" }
        let due = store.due.count
        let upcoming = store.upcoming.count
        let undated = store.undated.count
        return [due > 0 ? "\(due) due" : nil, upcoming > 0 ? "\(upcoming) upcoming" : nil,
                undated > 0 ? "\(undated) no date" : nil].compactMap { $0 }
            .joined(separator: " · ")
    }
    #endif
}

private struct RemindersList: View {
    let store: RemindersStore
    let focus: String?
    @Binding var snoozeFocus: AppModel.ReminderSnoozeFocus?
    let openThread: (ChatSelection) -> Void
    let newReminder: () -> Void
    @State private var customSnooze: CustomSnooze?
    #if os(iOS)
    @Environment(LocationSharing.self) private var locationSharing: LocationSharing?
    @Environment(\.openURL) private var openURL
    #endif

    var body: some View {
        list
            .sheet(item: $customSnooze) { choice in
                SnoozeReminderForm(store: store, choice: choice) {
                    // A save that ends after its sheet was closed leaves the next one open.
                    if customSnooze == choice { customSnooze = nil }
                }
            }
            .onChange(of: notificationSnooze, initial: true) { _, choice in
                guard let choice else { return }
                customSnooze = choice
                snoozeFocus = nil
            }
    }

    private var notificationSnooze: CustomSnooze? {
        guard let snoozeFocus, let reminder = store.reminders.first(where: { $0.id == snoozeFocus.id }) else {
            return nil
        }
        return CustomSnooze(reminder: reminder, firedFor: snoozeFocus.firedFor)
    }

    @ViewBuilder
    private var list: some View {
        #if os(macOS)
        // macOS List rows inserted after loading can stay stuck at 24 pt until the window resizes.
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: Design.Space.s24) {
                    loadStatus
                    if store.listRead.isEmpty(hasRows: hasRows) {
                        emptyState.frame(maxWidth: .infinity)
                    }
                    section("Due", store.due, tint: .danger)
                    section("Upcoming", store.upcoming, tint: .textPrimary)
                    section("No Date", store.undated, tint: .textPrimary)
                    section("Done", store.finished, tint: .textSecondary)
                }
                .frame(maxWidth: 680, alignment: .leading)
                .padding(Design.Space.gutter)
                .frame(maxWidth: .infinity)
            }
            .onChange(of: availableFocus, initial: true) { _, target in
                if let target { proxy.scrollTo(target, anchor: .center) }
            }
        }
        #else
        List {
            arrivalWarning
            loadStatus
            if store.listRead.isEmpty(hasRows: hasRows) {
                emptyState
            }
            section("Due", store.due)
            section("Upcoming", store.upcoming)
            section("No Date", store.undated)
            section("Done", store.finished)
        }
        .listStyle(.insetGrouped)
        // The app's canvas and cards, as Waiting for You: the system's grey and white stood out beside them.
        .scrollContentBackground(.hidden)
        .refreshable {
            UXLog.shared.record(.control, "refresh", at: UXPlace(file: #fileID, line: #line, function: #function))
            await store.refresh()
        }
        #endif
    }

    private var hasRows: Bool { !store.reminders.isEmpty }

    #if os(iOS)
    @ViewBuilder
    private var arrivalWarning: some View {
        if let locationSharing, locationSharing.supportsMessageLocation, locationSharing.arrivalDetection != .on,
           !locationSharing.waitingPlaces.isEmpty {
            VStack(alignment: .leading, spacing: Design.Space.s8) {
                Label(LocationSharing.arrivalWarningTitle, systemImage: "location.slash")
                    .font(.headline).foregroundStyle(Color.warning)
                Text(locationSharing.arrivalWarningMessage)
                    .font(.callout).foregroundStyle(Color.textSecondary)
                Button(locationSharing.arrivalFixTitle) {
                    Task {
                        if await locationSharing.fixArrivalDetection(), let url = LocationSharing.settingsURL { openURL(url) }
                    }
                }
                .buttonStyle(.borderless)
                .disabled(locationSharing.deletionPending || locationSharing.isUnsupported)
            }
            .padding(.vertical, Design.Space.s4)
            .listRowBackground(Color.elevated)
        }
    }
    #endif

    @ViewBuilder
    private var loadStatus: some View {
        if let failure = store.listRead.failure {
            LoadWarnings(failure) { await store.refresh() }
        }
        if let error = store.error, error.message != store.listRead.failure {
            Label(error.message, systemImage: "exclamationmark.triangle")
                .font(.footnote).foregroundStyle(Color.warning)
                .fixedSize(horizontal: false, vertical: true)
        }
        if store.listRead.isPending(hasRows: hasRows) {
            LoadPending("Loading reminders…")
        } else if store.listRead.isUpdating(hasRows: hasRows) {
            LoadUpdating()
        }
    }

    private var emptyState: some View {
        ContentUnavailableView {
            Label("No Reminders", systemImage: "bell")
        } description: {
            Text(store.enabled.isEmpty
                 ? "No reminders. An instance sets them once you switch Reminders on in its Access settings; New sets one of yours."
                 : "No reminders yet. \(store.enabled.joined(separator: ", ")) may set them; New sets one of yours.")
        } actions: {
            Button("New Reminder", action: newReminder)
                .buttonStyle(.borderedProminent)
        }
    }

    #if os(macOS)
    private var availableFocus: String? {
        guard let focus, store.reminders.contains(where: { $0.id == focus }) else { return nil }
        return focus
    }

    @ViewBuilder
    private func section(_ title: String, _ rows: [Reminder], tint: Color) -> some View {
        if !rows.isEmpty {
            let card = RoundedRectangle(cornerRadius: Design.Radius.card)
            VStack(alignment: .leading, spacing: Design.Space.s8) {
                HStack(spacing: Design.Space.s8) {
                    Text(title).font(.headline).foregroundStyle(tint)
                    Text(rows.count.formatted())
                        .font(.subheadline.monospacedDigit()).foregroundStyle(Color.textSecondary)
                }
                .accessibilityElement(children: .combine)
                .accessibilityAddTraits(.isHeader)

                VStack(spacing: 0) {
                    ForEach(rows) { reminder in
                        if reminder.id != rows.first?.id {
                            Divider().overlay(Color.hairline).padding(.leading, 44)
                        }
                        row(reminder).id(reminder.id)
                    }
                }
                .background(Color.elevated, in: card)
                .clipShape(card)
                .overlay { card.stroke(Color.hairline, lineWidth: 0.5).allowsHitTesting(false) }
            }
        }
    }
    #else
    @ViewBuilder
    private func section(_ title: String, _ rows: [Reminder]) -> some View {
        if !rows.isEmpty {
            Section(title) {
                ForEach(rows) { reminder in
                    row(reminder)
                        .listRowInsets(EdgeInsets())
                        .listRowBackground(reminder.id == focus ? Color.brand.opacity(0.14) : Color.elevated)
                }
            }
        }
    }
    #endif

    private func row(_ reminder: Reminder) -> some View {
        ReminderRow(reminder: reminder, store: store, focused: reminder.id == focus, openThread: openThread) {
            customSnooze = CustomSnooze(reminder: reminder)
        }
    }
}

private struct ReminderRow: View {
    let reminder: Reminder
    let store: RemindersStore
    let focused: Bool
    let openThread: (ChatSelection) -> Void
    let chooseSnoozeDate: () -> Void
    @Environment(InstancesStore.self) private var instances
    @Environment(\.openURL) private var openURL
    @State private var choosingThreadInstance = false
    #if os(macOS)
    @State private var hovering = false
    @State private var hoveringCheck = false
    #else
    @State private var choosingSnooze = false
    #endif

    private var busy: Bool { store.working.contains(reminder.id) }
    private var instanceNames: [String] { instances.instances.map(\.name) }
    private var snoozeTitle: String { reminder.fireAt == nil ? "Remind Me" : "Snooze" }
    /// A reminder waiting for a place or car event has no time to move.
    private var canSnooze: Bool { reminder.active && !reminder.waitingForArrival && !reminder.waitingForCar }

    var body: some View {
        let links = reminder.links
        HStack(alignment: .top, spacing: Design.Space.s12) {
            statusControl
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                Text(TextLinks.attributed(reminder.title))
                    .font(.body.weight(reminder.due ? .semibold : .medium))
                    .foregroundStyle(reminder.active ? Color.textPrimary : Color.textSecondary)
                    .strikethrough(reminder.status == "cancelled")
                    .tint(Color.brand)
                if let body = reminder.body, !body.isEmpty {
                    Text(TextLinks.attributed(body))
                        .font(.callout).foregroundStyle(Color.textSecondary).lineLimit(4)
                        .tint(Color.brand)
                }
                linkControl(links)
                    .font(.footnote)
                metadata
                #if os(iOS)
                threadButton(reservingWidth: true)
                    .buttonStyle(.borderless)
                    .disabled(busy)
                #endif
            }
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)
            // Snooze presents from the row itself; give this dialog its own host.
            .confirmationDialog("New Thread With", isPresented: $choosingThreadInstance, titleVisibility: .visible) {
                ForEach(instanceNames, id: \.self) { name in
                    Button(name) { createThread(instance: name) }
                }
                Button("Cancel", role: .cancel) {}
            }

            #if os(macOS)
            trailingActions
                .opacity(hovering || focused ? 1 : 0)
                .allowsHitTesting(hovering || focused)
                .disabled(busy || !(hovering || focused))
            #else
            Menu {
                rowActions(links)
            } label: {
                Label("Reminder Actions", systemImage: "ellipsis.circle")
                    .labelStyle(.iconOnly)
            }
            .buttonStyle(.borderless)
            .disabled(busy && links.isEmpty)
            #endif
        }
        .padding(.horizontal, Design.Space.s16)
        .padding(.vertical, Design.Space.s12)
        .contentShape(Rectangle())
        #if os(macOS)
        .background(focused ? Color.brand.opacity(0.14) : Color.rowSelected.opacity(hovering ? 0.45 : 0))
        .onHover { hovering = $0 }
        #else
        .swipeActions(allowsFullSwipe: false) {
            if !busy { threadButton().tint(Color.brand) }
            if !busy && reminder.active {
                cancelButton
                if canSnooze {
                    Button {
                        choosingSnooze = true
                    } label: {
                        Label(snoozeTitle, systemImage: "moon.zzz")
                    }
                    .tint(Color.brand)
                }
            }
        }
        .confirmationDialog(reminder.fireAt == nil ? "Remind Me" : "Snooze Reminder",
                            isPresented: $choosingSnooze, titleVisibility: .visible) {
            snoozePresets()
        }
        #endif
        .contextMenu { rowActions(links) }
        .menuOrder(.fixed)
        .accessibilityElement(children: .contain)
        .accessibilityActions {
            linkActions(links)
            if !busy {
                threadButton()
                if reminder.active {
                    if canSnooze { snoozePresets(prefix: "\(snoozeTitle): ") }
                    cancelButton
                } else {
                    reopenButton
                }
            }
        }
    }

    @ViewBuilder
    private func linkControl(_ links: [URL]) -> some View {
        if links.count == 1, let url = links.first {
            openLinkButton(url, title: "Open \(TextLinks.label(for: url))")
                .buttonStyle(.bordered)
                .controlSize(.small)
        } else if links.count > 1 {
            Menu {
                linkActions(links)
            } label: {
                Label("Open Link", systemImage: "arrow.up.right")
            }
            .menuStyle(.button)
            .buttonStyle(.bordered)
            .controlSize(.small)
        }
    }

    /// One entry per link, named by its host; links to the same host show their whole addresses.
    private func linkActions(_ links: [URL]) -> some View {
        let hosts = links.map { TextLinks.label(for: $0) }
        return ForEach(links, id: \.self) { url in
            let host = TextLinks.label(for: url)
            let shared = hosts.count { $0 == host } > 1
            openLinkButton(url, title: "Open \(shared ? url.absoluteString : host)")
        }
    }

    private func openLinkButton(_ url: URL, title: String) -> some View {
        Button {
            openURL(url)
        } label: {
            Label(title, systemImage: "arrow.up.right")
                .lineLimit(1)
                .truncationMode(.middle)
        }
    }

    private var statusControl: some View {
        Group {
            if busy {
                ProgressView().controlSize(.small)
                    .accessibilityLabel("Updating \(reminder.title)")
            } else if reminder.active {
                Button { act(.complete) } label: {
                    Image(systemName: completionIcon)
                        .foregroundStyle(reminder.due ? Color.danger : Color.brand)
                        .frame(width: Design.Space.s24, height: Design.Space.s24)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("Mark \(reminder.title) done")
                #if os(macOS)
                .help("Mark Done")
                .onHover { hoveringCheck = $0 }
                #endif
            } else {
                let cancelled = reminder.status == "cancelled"
                Image(systemName: cancelled ? "xmark.circle" : "checkmark.circle.fill")
                    .foregroundStyle(cancelled ? Color.textTertiary : Color.textSecondary)
                    .accessibilityHidden(true)
            }
        }
        .font(.system(size: 18))
        .frame(width: Design.Space.s24, height: Design.Space.s24)
    }

    private var completionIcon: String {
        #if os(macOS)
        if hoveringCheck { return "checkmark.circle.fill" }
        #endif
        return "circle"
    }

    /// One line of facts that wraps as text does: when (red when due), whose, and "Only <instance>" for an old
    /// reminder made not to notify. One Text, not a row of Labels: a List cell on iOS laid Labels out as its own
    /// icon-and-title rows, a screen tall.
    private var metadata: some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            metadataLine
            if !reminder.active, let note = reminder.note, !note.isEmpty {
                Text(note).italic()
            }
        }
        .font(.caption)
        .foregroundStyle(Color.textSecondary)
        .fixedSize(horizontal: false, vertical: true)
    }

    private var metadataLine: Text {
        let when = reminder.fireAt?.formatted(date: .abbreviated, time: .shortened)
        let time: Text
        if !reminder.active {
            let at = (reminder.completedAt ?? reminder.fireAt)?.formatted(date: .abbreviated, time: .shortened)
            let by = reminder.completedBy.map { $0 == "operator" ? " by you" : " by \($0)" } ?? ""
            time = Text("\(reminder.status.capitalized)\(by)\(at.map { " · \($0)" } ?? "")")
        } else if let when {
            if reminder.due {
                time = Text("\(Image(systemName: "bell.badge.fill")) \(when)").foregroundStyle(Color.danger).fontWeight(.medium)
            } else if reminder.status == "snoozed" {
                time = Text("\(Image(systemName: "moon.zzz")) Snoozed until \(when)").foregroundStyle(Color.brand)
            } else {
                time = Text("\(Image(systemName: "calendar")) \(when)")
            }
        } else if let title = reminder.waitingMomentTitle {
            let icon = reminder.waitingForCar ? "car" : "location"
            time = (Text(Image(systemName: icon)) + Text(" ") + Text(title)).foregroundStyle(Color.brand)
        } else if let place = reminder.place {
            time = Text("\(Image(systemName: "location")) When you arrive at \(place.label)").foregroundStyle(Color.brand)
        } else {
            time = Text("No date")
        }
        let owner = reminder.instance.map { reminder.createdBy == "operator" ? "\($0) · set by you" : $0 } ?? "You"
        var line = time.monospacedDigit() + Text("  ·  \(owner)")
        if (when != nil || reminder.place != nil || reminder.waitingForCar) && !reminder.notifyOperator {
            line = line + Text("  ·  \(Image(systemName: "bell.slash")) Only \(reminder.instance ?? "the instance")")
                .foregroundStyle(Color.textTertiary)
        }
        if let group = reminder.group { line = line + Text("  ·  \(group.name)") }
        return line
    }

    #if os(macOS)
    private var trailingActions: some View {
        HStack(spacing: Design.Space.s8) {
            threadButton(reservingWidth: true).buttonStyle(.bordered).fixedSize()
            if reminder.active {
                if canSnooze {
                    snoozeMenu.labelStyle(.iconOnly)
                        .menuStyle(.borderlessButton)
                        .fixedSize()
                        .help(snoozeTitle)
                }
                cancelButton.labelStyle(.iconOnly)
                    .buttonStyle(.borderless)
                    .help("Cancel Reminder")
            } else {
                reopenButton.buttonStyle(.bordered).fixedSize()
            }
        }
        .controlSize(.small)
    }
    #endif

    @ViewBuilder
    private func rowActions(_ links: [URL]) -> some View {
        linkActions(links)
        if !busy {
            if let instance = reminder.instance {
                WorkGroupMenu(groups: store.groups[instance] ?? [], current: reminder.group) { group in
                    Task { await store.setGroup(reminder, group: group) }
                }
            }
            threadButton()
            if reminder.active {
                Button("Done", systemImage: "checkmark") { act(.complete) }
                if canSnooze { snoozeMenu }
                Divider()
                cancelButton
            } else {
                reopenButton
            }
        }
    }

    @ViewBuilder
    private func threadButton(reservingWidth: Bool = false) -> some View {
        let hasThread = reminder.thread != nil
        if hasThread || (store.canOpenThread && (reminder.instance != nil || !instanceNames.isEmpty)) {
            Button {
                if let thread = reminder.thread {
                    openThread(ChatSelection(thread.instance, .thread(thread.id)))
                } else if reminder.instance != nil {
                    createThread(instance: nil)
                } else if instanceNames.count == 1, let name = instanceNames.first {
                    createThread(instance: name)
                } else {
                    choosingThreadInstance = true
                }
            } label: {
                if reservingWidth {
                    ZStack(alignment: .leading) {
                        threadLabel(open: !hasThread).hidden().accessibilityHidden(true)
                        threadLabel(open: hasThread)
                    }
                } else {
                    threadLabel(open: hasThread)
                }
            }
        }
    }

    private func threadLabel(open: Bool) -> some View {
        let title: LocalizedStringKey = open ? "Open Thread" : "New Thread"
        return Label(title, systemImage: open ? "bubble.left" : "plus.bubble")
    }

    private func createThread(instance: String?) {
        Task {
            if let thread = await store.openThread(reminder, instance: instance)?.thread {
                let ref = ChatRef.thread(thread.id)
                // Open for writing even when the thread list cannot be read right after.
                instances.adoptThread(thread.instance, ref)
                openThread(ChatSelection(thread.instance, ref))
            }
        }
    }

    private var snoozeMenu: some View {
        Menu {
            snoozePresets()
        } label: {
            Label(snoozeTitle, systemImage: "moon.zzz")
        }
    }

    @ViewBuilder
    private func snoozePresets(prefix: String = "") -> some View {
        let now = Date.now
        let calendar = Calendar.current
        ForEach(ReminderAction.Snooze.allCases, id: \.self) { preset in
            Button(prefix + preset.label(now: now, calendar: calendar)) { act(.snooze, preset) }
        }
        Button(prefix + "Choose date and time…", action: chooseSnoozeDate)
    }

    private var cancelButton: some View {
        Button("Cancel Reminder", systemImage: "xmark", role: .destructive) { act(.cancel) }
            .accessibilityLabel("Cancel \(reminder.title)")
    }

    private var reopenButton: some View {
        Button("Reopen", systemImage: "arrow.uturn.backward") { act(.reopen) }
    }

    private func act(_ act: ReminderAction.Act, _ snooze: ReminderAction.Snooze? = nil) {
        Task { await store.act(reminder, act, snooze: snooze) }
    }
}

private struct CustomSnooze: Identifiable, Equatable {
    let reminder: Reminder
    var firedFor: String? = nil
    var id: String { reminder.id }
}

private struct SnoozeReminderForm: View {
    let store: RemindersStore
    let choice: CustomSnooze
    var done: () -> Void
    @State private var until = SnoozeReminderForm.tomorrowMorning()
    @State private var saving = false

    var body: some View {
        NavigationStack {
            Form {
                DatePicker("Remind me at", selection: $until, in: Date.now...)
                if let error = store.error {
                    Text(error.message).font(.footnote).foregroundStyle(Color.warning)
                }
            }
            .navigationTitle(choice.reminder.title)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel", action: done) }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Snooze") {
                        saving = true
                        Task {
                            // After a refusal the list is read again: the next try is for the reminder as it is now.
                            let current = store.reminders.first { $0.id == choice.reminder.id } ?? choice.reminder
                            let snoozed = await store.snooze(current, until: until, firedFor: choice.firedFor)
                            saving = false
                            if snoozed { done() }
                        }
                    }
                    .disabled(saving)
                }
            }
        }
        #if os(macOS)
        .formStyle(.grouped)
        .frame(minWidth: 420, minHeight: 160)
        #else
        .presentationDetents([.medium])
        #endif
    }

    private static func tomorrowMorning() -> Date {
        let calendar = Calendar.current
        let now = Date.now
        let tomorrow = calendar.date(byAdding: .day, value: 1, to: now) ?? now
        return calendar.date(bySettingHour: 9, minute: 0, second: 0, of: tomorrow) ?? tomorrow
    }
}

private struct NewReminderForm: View {
    let store: RemindersStore
    var done: () -> Void
    @Environment(InstancesStore.self) private var instances
    @State private var title = ""
    @State private var detail = ""
    @State private var hasDate = true
    @State private var due = Calendar.current.date(byAdding: .hour, value: 1, to: .now) ?? .now
    @State private var instance = ""
    @State private var saving = false

    var body: some View {
        NavigationStack {
            Form {
                TextField("Title", text: $title)
                TextField("Details", text: $detail, axis: .vertical).lineLimit(2...5)
                Toggle("Date", isOn: $hasDate)
                if hasDate {
                    DatePicker("Due", selection: $due, in: Date.now...)
                    Picker("Tell an instance too", selection: $instance) {
                        Text("No").tag("")
                        ForEach(instances.instances.map(\.name), id: \.self) { Text($0).tag($0) }
                    }
                    if instances.instances.isEmpty {
                        if let error = instances.error {
                            LoadWarnings(error.message) { await instances.refresh() }
                        } else if !instances.listConfirmed {
                            LoadPending("Loading instances…")
                        }
                    }
                }
                if let error = store.error {
                    Text(error.message).font(.footnote).foregroundStyle(Color.warning)
                }
            }
            .task(id: hasDate) {
                if hasDate && !instances.listConfirmed && instances.error == nil { await instances.refresh() }
            }
            .uxScreen("reminder.new")
            .navigationTitle("New reminder")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel", action: done) }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Save") {
                        saving = true
                        Task {
                            let new = NewReminder(title: title, due: hasDate ? due : nil, body: detail,
                                                  instance: hasDate && !instance.isEmpty ? instance : nil)
                            let made = await store.create(new)
                            saving = false
                            if made { done() }
                        }
                    }
                    .disabled(title.trimmingCharacters(in: .whitespaces).isEmpty || saving)
                }
            }
        }
        #if os(macOS)
        .formStyle(.grouped)
        .frame(minWidth: 420, minHeight: 320)
        #endif
        .staysThroughQuit()
    }
}

/// The sidebar's Reminders row: shown when an instance may set reminders or one is active, with the due count.
struct RemindersRow: View {
    let counts: ReminderCounts
    var open: () -> Void

    var body: some View {
        Button(action: open) {
            HStack {
                Label("Reminders", systemImage: counts.due > 0 ? "bell.badge" : "bell")
                Spacer()
                if counts.due > 0 {
                    Text("\(counts.due)")
                        .font(.caption.weight(.semibold).monospacedDigit())
                        .foregroundStyle(Color.onAccent)
                        .padding(.horizontal, 6).padding(.vertical, 1)
                        .background(Capsule().fill(Color.danger))
                        .accessibilityLabel("\(counts.due) due")
                } else if counts.open > 0 {
                    Text("\(counts.open)").font(.caption.monospacedDigit()).foregroundStyle(Color.textSecondary)
                        .accessibilityLabel("\(counts.open) upcoming")
                }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}
