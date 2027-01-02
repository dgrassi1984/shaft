import SHAFTKit
import SwiftUI

/// Settings → Commands on macOS: controls, emergency kill switch, and the local list of commands run on this Mac.
struct MacCommandsPane: View {
    let host: MacCommandHost
    let store: InstancesStore
    @State private var stoppingAll = false

    var body: some View {
        Group {
            MacCommandsForm(host: host, store: store)
            if host.isOn || !host.running.isEmpty || host.availability == .available {
                stopEverythingSection
            }
            if host.availability == .available || !host.runs.isEmpty {
                runsSection
            }
        }
        .settingsForm()
    }

    private var stopEverythingSection: some View {
        Section {
            Button(role: .destructive) {
                guard !stoppingAll else { return }
                stoppingAll = true
                Task {
                    defer { stoppingAll = false }
                    await host.stopEverything()
                }
            } label: {
                HStack(spacing: Design.Space.s8) {
                    if stoppingAll { ProgressView().controlSize(.small) }
                    Text("Stop Everything")
                }
            }
            .buttonStyle(.borderedProminent)
            .tint(Color.danger)
            .disabled(stoppingAll || (!host.isOn && host.running.isEmpty))
        } footer: {
            Text("""
                Ends every command and turns this off. A program that detached itself completely or that macOS \
                started for it can go on. If SHAFT is force quit, a command can run until you open it again.
                """)
                .foregroundStyle(Color.textSecondary)
        }
        .listRowBackground(Color.elevated)
    }

    private var runsSection: some View {
        Section("Commands run on this Mac") {
            if host.runs.isEmpty {
                Text("No commands run yet.")
                    .foregroundStyle(Color.textSecondary)
            } else {
                ForEach(host.runs) { run in
                    MacCommandRunRow(run: run) { host.stop(run.id) }
                }
                Button("Clear List") { host.clearHistory() }
                    .foregroundStyle(Color.brand)
                    .rowTextButton()
            }
        }
        .listRowBackground(Color.elevated)
    }
}

private struct MacCommandRunRow: View {
    let run: MacCommandHost.Run
    let stop: () -> Void
    @State private var showInput = false

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            HStack(alignment: .top, spacing: Design.Space.s8) {
                SSHVerbatim(run.command)
                    .foregroundStyle(Color.textPrimary)
                    .frame(maxWidth: .infinity, alignment: .leading)
                if run.state == .running {
                    Button("Stop", role: .destructive, action: stop)
                        .buttonStyle(.bordered)
                }
            }
            if !run.input.isEmpty {
                DisclosureGroup("Input", isExpanded: $showInput) {
                    if showInput {
                        if run.input.count > 1000 {
                            ScrollView {
                                SSHVerbatim(run.input)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                            }
                            .frame(height: 180)
                        } else {
                            SSHVerbatim(run.input)
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }
                    }
                }
                .font(.footnote)
            }
            Group {
                Text(verbatim: run.instance)
                Text(run.started.formatted(date: .abbreviated, time: .shortened))
                Text(run.mode == .ask ? "You approved it" : "Ran freely")
                Text(stateLabel(run.state))
                if let exit = run.exit { Text("Exit code \(exit)") }
                if let seconds = run.seconds {
                    Text("\(seconds.formatted(.number.precision(.fractionLength(0...2)))) seconds")
                }
            }
            .font(.footnote)
            .foregroundStyle(Color.textSecondary)
        }
        .padding(.vertical, Design.Space.s4)
    }

    private func stateLabel(_ state: MacCommandHost.Run.State) -> LocalizedStringKey {
        switch state {
        case .running: "Running"
        case .done: "Completed"
        case .stopped: "Stopped"
        case .timedOut: "Timed out"
        case .tooMuchOutput: "Too much output"
        case .failed: "Failed"
        case .interrupted: "Interrupted"
        }
    }
}
