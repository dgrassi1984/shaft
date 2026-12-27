import SHAFTKit
import SwiftUI

/// The device's notification permission and the server's rules for when messages wait.
struct NotificationsPane: View {
    let session: SHAFTSession
    let client: APIClient
    @Environment(AppModel.self) private var model
    @State private var push: PushStatus?
    @State private var pushProblem: String?
    @State private var timing = NotificationSettings()

    private static let clock: Calendar = {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(secondsFromGMT: 0)!
        return calendar
    }()

    var body: some View {
        Group {
            Section {
                if let push {
                    LabeledContent("Push", value: push.on ? "on (\(push.env ?? "?"))" : "off")
                }
                let notes = PushStatus.notes(push, loadProblem: nil, registered: session.pushStatus)
                ForEach(notes, id: \.self) { note in
                    Text(note).font(.footnote).foregroundStyle(Color.textSecondary)
                }
                if push == nil && pushProblem == nil && session.isPaired && !session.isDemo {
                    LoadPending("Checking push notifications…")
                }
                LoadWarnings(pushProblem) { await loadPush() }
                if let error = model.pushError, error != pushProblem, !notes.contains(error) {
                    Text(error).font(.footnote).foregroundStyle(Color.warning)
                }
                NotificationPermissionRow(model: model)
                if timing.hours == nil {
                    if timing.read.isPending(hasRows: false), session.isPaired, !session.isDemo {
                        LoadPending("Loading notification rules…")
                    }
                    feedback
                }
            } footer: {
                Text("Each instance chooses which of its messages notify you. Allow notifications on this device to receive them.")
                    .foregroundStyle(Color.textSecondary)
            }
            .listRowBackground(Color.elevated)

            if let hours = timing.hours {
                Section {
                    holdRow(hours.hold)
                    quietRow(hours.quiet)
                    if let warning = hours.warning {
                        Text(warning).font(.footnote).foregroundStyle(Color.warning)
                    }
                    numberRow("Most notifications a day", setting: hours.budget, zero: "No limit") {
                        Text("\($0) per instance")
                    }
                    digestRow(hours.digest)
                    Text("If the summary time falls during quiet hours, SHAFT sends it when they end.")
                        .font(.footnote).foregroundStyle(Color.textSecondary)
                    numberRow("Group messages on the same topic for", setting: hours.topic, zero: "Off") {
                        $0 == 1 ? Text("1 hour") : Text("\($0) hours")
                    }
                    feedback
                } header: {
                    Text("When messages wait")
                } footer: {
                    Text("Urgent messages arrive right away, replies in open conversations bypass quiet hours and the daily limit, and replies within two hours of your message bypass quiet hours. Daily summaries cover all instances.")
                        .foregroundStyle(Color.textSecondary)
                }
                .listRowBackground(Color.elevated)
            }
        }
        .settingsForm()
        .task { await loadPush() }
        .task {
            guard session.isPaired, !session.isDemo else { return }
            await timing.load(client)
        }
    }

    private func loadPush() async {
        guard session.isPaired, !session.isDemo else { return }
        do {
            let answer = try await client.pushStatus()
            guard !Task.isCancelled else { return }
            push = answer
            pushProblem = nil
        } catch {
            if !Task.isCancelled, let failure = APIError.from(error) { pushProblem = failure.message }
        }
    }

    private func holdRow(_ setting: SupervisorSetting) -> some View {
        settingRow(setting) {
            if let hold = NotificationHours.whole(timing.value(of: setting)) {
                Toggle("Hold messages that are not urgent", isOn: Binding(
                    get: { hold != 0 },
                    set: { timing.change(setting, to: $0 ? "1" : "0", using: client) }
                ))
            } else {
                rawValue("Hold messages that are not urgent", setting.value)
            }
        }
    }

    private func quietRow(_ setting: SupervisorSetting) -> some View {
        settingRow(setting) {
            if let quiet = NotificationHours.Quiet(timing.value(of: setting)) {
                let enabledValue = NotificationHours.Quiet.enabledValue(serverDefault: setting.default)
                Toggle("Quiet hours", isOn: Binding(
                    get: { quiet != .off },
                    set: { on in
                        if !on { timing.change(setting, to: "", using: client) }
                        else if let enabledValue { timing.change(setting, to: enabledValue, using: client) }
                    }
                ))
                .disabled(quiet == .off && enabledValue == nil)
                if case let .hours(from, to) = quiet {
                    hourPicker("From", hour: from, excluding: to) {
                        timing.change(setting, to: NotificationHours.Quiet.hours(from: $0, to: to).value, using: client)
                    }
                    hourPicker("To", hour: to, excluding: from) {
                        timing.change(setting, to: NotificationHours.Quiet.hours(from: from, to: $0).value, using: client)
                    }
                } else if enabledValue == nil {
                    rawValue("Default quiet hours", setting.default)
                }
            } else {
                rawValue("Quiet hours", setting.value)
            }
        }
    }

    private func hourPicker(_ title: LocalizedStringKey, hour: Int, excluding other: Int,
                            set: @escaping (Int) -> Void) -> some View {
        Picker(title, selection: Binding(get: { hour }, set: set)) {
            ForEach(0..<24) { choice in
                if choice != other { Text(NotificationHours.time(choice * 60)).tag(choice) }
            }
        }
        .pickerStyle(.menu)
    }

    private func digestRow(_ setting: SupervisorSetting) -> some View {
        settingRow(setting) {
            if let minutes = NotificationHours.digestMinutes(timing.value(of: setting)) {
                // A fixed clock keeps the server's wall time independent of this device's time zone and DST.
                DatePicker("Daily summary at", selection: Binding(
                    get: { Date(timeIntervalSinceReferenceDate: Double(minutes * 60)) },
                    set: { date in
                        let minutes = Self.clock.component(.hour, from: date) * 60
                            + Self.clock.component(.minute, from: date)
                        timing.change(setting, to: NotificationHours.time(minutes), using: client, delay: .milliseconds(400))
                    }
                ), displayedComponents: .hourAndMinute)
                .environment(\.calendar, Self.clock)
                .environment(\.timeZone, Self.clock.timeZone)
            } else {
                rawValue("Daily summary at", setting.value)
            }
        }
    }

    private func numberRow(_ title: LocalizedStringKey, setting: SupervisorSetting, zero: LocalizedStringKey,
                           label: (Int) -> Text) -> some View {
        settingRow(setting) {
            if let number = NotificationHours.whole(timing.value(of: setting)) {
                Stepper(value: Binding(
                    get: { NotificationHours.whole(timing.value(of: setting)) ?? number },
                    set: { timing.change(setting, to: String($0), using: client, delay: .milliseconds(400)) }
                ), in: 0...Int.max) {
                    LabeledContent(title) { number == 0 ? Text(zero) : label(number) }
                }
            } else {
                rawValue(title, setting.value)
            }
        }
    }

    private func settingRow<Control: View>(_ setting: SupervisorSetting, @ViewBuilder control: () -> Control) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            control().disabled(!timing.canEdit(setting))
            if !setting.notLive.isEmpty {
                let services = setting.notLive.joined(separator: ", ")
                Text("Restart \(services) to apply this setting.")
                    .font(.caption)
                    .foregroundStyle(Color.warning)
            }
            if !setting.web {
                Text("Set from a terminal only").font(.caption).foregroundStyle(Color.textSecondary)
            }
            if setting.env != nil {
                Text("Set in the server's environment").font(.caption).foregroundStyle(Color.textSecondary)
            }
        }
    }

    @ViewBuilder
    private func rawValue(_ title: LocalizedStringKey, _ value: String) -> some View {
        LabeledContent(title) { Text(value.isEmpty ? "“”" : value) }
        Text("See this setting in Settings → Supervisor.")
            .font(.caption)
            .foregroundStyle(Color.textSecondary)
    }

    @ViewBuilder private var feedback: some View {
        if timing.saving { ProgressView("Saving…") }
        if let said = timing.said {
            Text(said).font(.footnote).foregroundStyle(Color.textSecondary)
        }
        if let error = timing.changeError {
            Text(error).font(.footnote).foregroundStyle(Color.warning)
        }
        if !timing.saving {
            LoadWarnings(timing.loadError) { await timing.load(client) }
        }
    }
}
