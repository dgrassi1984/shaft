#if os(iOS)
import SHAFTKit
import SwiftUI

/// The one-minute echo try, reached only from an instance's Voice settings.
struct EchoTrialView: View {
    @State private var trial: EchoTrial
    private let language: VoiceLanguage
    @Environment(\.dismiss) private var dismiss
    @Environment(\.scenePhase) private var scenePhase
    private static let awakeReason = "echo.trial"

    init(client: APIClient, instance: String) {
        let language = VoicePreferences.language(for: instance)
        self.language = language
        _trial = State(initialValue: EchoTrial(client: client, instance: instance, language: language))
    }

    private var waitWord: String { language == .en ? "Wait" : "Aspetta" }

    var body: some View {
        NavigationStack {
            List {
                Section {
                    Label("Put the iPhone on a table in a quiet room, with nothing connected to it.", systemImage: "1.circle")
                    Label("Set the volume to about 70%.", systemImage: "2.circle")
                    Label("Tap Start and stay silent while the same text is read three times.", systemImage: "3.circle")
                    Label("The fourth time, say “\(waitWord)” once, halfway through. The voice goes on: that is expected.",
                          systemImage: "4.circle")
                    Label("Listen for clicks or gaps in the voice: you are asked at the end.", systemImage: "5.circle")
                } footer: {
                    Text("About a minute. Only numbers are saved, on your SHAFT server: no recording and no words. Nothing is sent to the instance.")
                }
                Section {
                    status
                    if trial.isRunning {
                        Button("Stop", role: .destructive) { trial.stop() }.disabled(trial.phase == .saving)
                    } else {
                        Button("Start") { trial.run { try await VoiceSetup.prepareTrial(language: language) } }
                    }
                }
                if case .done = trial.phase {
                    Section("Did the voice click or break up?") {
                        if let clicks = trial.clicks {
                            Text(clicks ? "Yes" : "No")
                        } else {
                            Button("Yes") { trial.answer(clicks: true) }
                            Button("No") { trial.answer(clicks: false) }
                        }
                    }
                }
                if !trial.results.isEmpty {
                    Section("Results") { ForEach(trial.results) { row($0) } }
                }
            }
            .scrollContentBackground(.hidden)
            .background(Color.canvas)
            .navigationTitle("Echo check")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Done") { dismiss() } } }
        }
        .uxScreen("voice.echo")
        .onChange(of: trial.isRunning) { _, running in
            running ? ScreenAwake.shared.hold(Self.awakeReason) : ScreenAwake.shared.release(Self.awakeReason)
        }
        .onChange(of: scenePhase) { _, phase in if phase == .background { trial.stop() } }
        .onDisappear {
            trial.stop()
            ScreenAwake.shared.release(Self.awakeReason)
        }
    }

    @ViewBuilder private var status: some View {
        switch trial.phase {
        case .ready: EmptyView()
        case .preparing: ProgressView("Getting ready…")
        case .running(.normal): Text("1 of 4 · Stay silent").font(.headline)
        case .running(.noGain): Text("2 of 4 · Stay silent").font(.headline)
        case .running(.quieter): Text("3 of 4 · Stay silent (more quietly)").font(.headline)
        case .running(.wait): Text("4 of 4 · Say “\(waitWord)” halfway through").font(.headline)
        case .saving: ProgressView("Saving the numbers…")
        case .done(saved: true): Label("Done. The numbers are saved.", systemImage: "checkmark.circle")
        case .done(saved: false):
            Text("Done, but the numbers could not be saved. Take a screenshot of the results.").foregroundStyle(Color.warning)
        case .failed(let message): Text(message).foregroundStyle(Color.warning)
        }
    }

    private func row(_ result: EchoTrial.Result) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            Text(title(result.step)).font(.headline)
            Text("Its own words heard: \(result.own) of \(result.said) · other words: \(result.words - result.own)")
            Text("Echo: \(percent(result.share)), at most \(percent(result.highest))")
            if result.cancelling != true {
                Text(result.cancelling == false ? "Echo cancellation was off" : "Echo cancellation: not known")
                    .foregroundStyle(Color.warning)
            }
            if result.step == .wait { Text(result.waited ? "“\(waitWord)” was heard" : "“\(waitWord)” was not heard") }
        }
        .font(.footnote)
    }

    private func title(_ step: EchoTrial.Step) -> String {
        switch step {
        case .normal: "As it is now"
        case .noGain: "Without automatic gain"
        case .quieter: "More quietly"
        case .wait: "With you speaking"
        }
    }

    private func percent(_ share: Double?) -> String {
        share.map { $0.formatted(.percent.precision(.fractionLength(0))) } ?? "not measured"
    }
}
#endif
