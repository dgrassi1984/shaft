import SHAFTKit
import SwiftUI

/// Reminders (docs/app-api.md "Reminders"): what the instances set, and the operator's own. Due ones first, then the
/// upcoming, then the finished; Done, Snooze, Cancel and Reopen act at once. New sets one of the operator's own: it
/// always notifies him, and with an instance chosen that instance is told when it falls due too. Opened from the
/// sidebar's Reminders row (the iPhone's chat switcher and due strip) and from a reminder's notification.
struct RemindersScreen: View {
    let client: APIClient
    /// The reminder a notification tap named: shown highlighted.
    var focus: String? = nil
    var close: () -> Void
    @State private var store: RemindersStore?
    @State private var composing = false

    var body: some View {
        NavigationStack {
            Group {
                if let store { RemindersList(store: store, focus: focus) } else { ProgressView() }
            }
            .navigationTitle("Reminders")
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Close", action: close) }
                ToolbarItem(placement: .primaryAction) {
                    Button { composing = true } label: { Label("New reminder", systemImage: "plus") }
                }
            }
            .sheet(isPresented: $composing) {
                if let store {
                    NewReminderForm(store: store) { composing = false }
                }
            }
        }
        #if os(macOS)
        .frame(minWidth: 480, idealWidth: 560, minHeight: 420, idealHeight: 560)
        #endif
        .task {
            let store = self.store ?? RemindersStore(client: client)
            self.store = store
            while !Task.isCancelled {   // a reminder falls due or an instance sets one while this is open
                await store.refresh()
                try? await Task.sleep(for: .seconds(10))
            }
        }
    }
}

private struct RemindersList: View {
    let store: RemindersStore
    let focus: String?

    var body: some View {
        List {
            if let error = store.error {
                Label(error.message, systemImage: "exclamationmark.triangle")
                    .font(.footnote).foregroundStyle(Color.warning)
            }
            if store.loaded && store.reminders.isEmpty {
                Text(store.enabled.isEmpty
                     ? "No reminders. An instance sets them once you switch Reminders on in its Access settings; New sets one of yours."
                     : "No reminders yet. \(store.enabled.joined(separator: ", ")) may set them; New sets one of yours.")
                    .foregroundStyle(Color.textSecondary)
            }
            section("Due", store.due)
            section("Upcoming", store.upcoming)
            section("Done", store.finished)
        }
        #if os(iOS)
        .listStyle(.insetGrouped)
        #endif
        .refreshable { await store.refresh() }
    }

    @ViewBuilder
    private func section(_ title: String, _ rows: [Reminder]) -> some View {
        if !rows.isEmpty {
            Section(title) {
                ForEach(rows) { reminder in
                    ReminderRow(reminder: reminder, store: store, focused: reminder.id == focus)
                }
            }
        }
    }
}

private struct ReminderRow: View {
    let reminder: Reminder
    let store: RemindersStore
    let focused: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            HStack(alignment: .firstTextBaseline) {
                Image(systemName: icon).foregroundStyle(tint)
                Text(reminder.title).font(.body.weight(reminder.due ? .semibold : .regular))
                    .strikethrough(reminder.status == "cancelled")
                Spacer(minLength: Design.Space.s8)
                if store.working.contains(reminder.id) { ProgressView().controlSize(.small) }
            }
            if let body = reminder.body, !body.isEmpty {
                Text(body).font(.callout).foregroundStyle(Color.textSecondary).lineLimit(4)
            }
            Text(detail).font(.caption).foregroundStyle(Color.textSecondary)
            actions
        }
        .padding(.vertical, Design.Space.s4)
        .listRowBackground(focused ? Color.brand.opacity(0.12) : nil)
        .accessibilityElement(children: .contain)
    }

    private var icon: String {
        switch reminder.status {
        case "done": "checkmark.circle.fill"
        case "cancelled": "xmark.circle"
        case "snoozed": "moon.zzz"
        default: reminder.due ? "bell.badge.fill" : "bell"
        }
    }

    private var tint: Color {
        reminder.due ? Color.danger : reminder.active ? Color.brand : Color.textSecondary
    }

    private var detail: String {
        let who = reminder.instance ?? "You"
        let made = reminder.createdBy == "operator" ? "set by you" : "set by \(reminder.instance ?? "an instance")"
        let when = reminder.fireAt.formatted(date: .abbreviated, time: .shortened)
        if !reminder.active {
            let at = (reminder.completedAt ?? reminder.fireAt).formatted(date: .abbreviated, time: .shortened)
            let by = reminder.completedBy == "operator" ? "you" : (reminder.completedBy ?? "?")
            return "\(who) · \(reminder.status) by \(by), \(at)" + (reminder.note.map { ": \($0)" } ?? "")
        }
        return "\(who) · \(reminder.status == "snoozed" ? "snoozed until" : "due") \(when) · \(made)"
            + (reminder.notifyOperator ? " · notifies you" : " · tells only \(reminder.instance ?? "you")")
    }

    @ViewBuilder
    private var actions: some View {
        HStack(spacing: Design.Space.s12) {
            if reminder.active {
                Button("Done", systemImage: "checkmark") { act(.complete) }
                Menu {
                    Button("15 minutes") { act(.snooze, .fifteen) }
                    Button("1 hour") { act(.snooze, .hour) }
                    Button("3 hours") { act(.snooze, .threeHours) }
                    Button("Tomorrow 9:00") { act(.snooze, .tomorrow) }
                } label: { Label("Snooze", systemImage: "moon.zzz") }
                Button("Cancel", systemImage: "xmark", role: .destructive) { act(.cancel) }
            } else {
                Button("Reopen", systemImage: "arrow.uturn.backward") { act(.reopen) }
            }
        }
        .buttonStyle(.borderless)
        .labelStyle(.titleAndIcon)
        .font(.caption)
        .disabled(store.working.contains(reminder.id))
    }

    private func act(_ act: ReminderAction.Act, _ snooze: ReminderAction.Snooze? = nil) {
        Task { await store.act(reminder, act, snooze: snooze) }
    }
}

private struct NewReminderForm: View {
    let store: RemindersStore
    var done: () -> Void
    @Environment(InstancesStore.self) private var instances
    @State private var title = ""
    @State private var detail = ""
    @State private var due = Calendar.current.date(byAdding: .hour, value: 1, to: .now) ?? .now
    @State private var instance = ""
    @State private var saving = false

    var body: some View {
        NavigationStack {
            Form {
                TextField("Title", text: $title)
                TextField("Details", text: $detail, axis: .vertical).lineLimit(2...5)
                DatePicker("Due", selection: $due, in: Date.now...)
                Picker("Tell an instance too", selection: $instance) {
                    Text("No").tag("")
                    ForEach(instances.instances.map(\.name), id: \.self) { Text($0).tag($0) }
                }
                if let error = store.error {
                    Text(error.message).font(.footnote).foregroundStyle(Color.warning)
                }
            }
            .navigationTitle("New reminder")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel", action: done) }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Save") {
                        saving = true
                        Task {
                            let made = await store.create(NewReminder(title: title, due: due, body: detail,
                                                                      instance: instance.isEmpty ? nil : instance))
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
