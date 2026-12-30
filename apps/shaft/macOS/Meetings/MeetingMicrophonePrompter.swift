import AppKit
import SHAFTKit
import SwiftUI

/// Shows `MeetingRecorder.microphoneAlert` in a floating panel over the call, as the suggestions and the end-of-meeting
/// question are, without taking the keyboard (a paused recording was said only in Meetings).
@MainActor
final class MeetingMicrophonePrompter {
    private let recorder: MeetingRecorder
    private var shown: MeetingMicrophoneAlert?
    private var leaving: Task<Void, Never>?
    /// Below the end-of-meeting question, which can be up at the same time.
    private lazy var panel = MeetingPromptPanel(drop: 190) { [recorder] in
        NSHostingView(rootView: MeetingMicrophoneAlertView(recorder: recorder))
    }

    init(recorder: MeetingRecorder) { self.recorder = recorder }

    func start() { follow() }

    private func follow() {
        let alert = withObservationTracking { recorder.microphoneAlert } onChange: { [weak self] in
            Task { @MainActor in self?.follow() }
        }
        guard alert != shown else { return }
        shown = alert
        leaving?.cancel()
        guard let alert else { return panel.close() }
        // After this pass, so the panel is measured with the new words.
        Task { @MainActor [weak self] in if self?.shown == alert, self?.recorder.microphoneAlert == alert { self?.panel.present() } }
        if let stay = alert.staysFor {
            leaving = Task { [weak self] in
                try? await Task.sleep(for: stay)
                guard !Task.isCancelled, self?.shown == alert else { return }
                self?.recorder.dismissMicrophoneAlert()
            }
        }
    }
}

struct MeetingMicrophoneAlertView: View {
    let recorder: MeetingRecorder

    var body: some View {
        let alert = recorder.microphoneAlert
        HStack(alignment: .top, spacing: 12) {
            Image(systemName: symbol(alert))
                .font(.system(size: 26))
                .foregroundStyle(tint(alert))
                .frame(width: 30)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 4) {
                Text(alert?.headline ?? "").font(.headline).fixedSize(horizontal: false, vertical: true)
                Text(alert?.detail ?? "")
                    .font(.subheadline)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                HStack(spacing: 8) {
                    MeetingMicrophoneMenu(recorder: recorder).labelsHidden().accessibilityLabel("Microphone")
                    Spacer(minLength: 0)
                    Button("OK") { recorder.dismissMicrophoneAlert() }.keyboardShortcut(.cancelAction)
                }
                .padding(.top, 6)
            }
        }
        .padding(14)
        .frame(width: 360, alignment: .leading)
        .glassEffect(.regular, in: RoundedRectangle(cornerRadius: Design.Radius.chip, style: .continuous))
        .accessibilityElement(children: .contain)
        .accessibilityLabel(alert?.headline ?? "")
    }

    private func symbol(_ alert: MeetingMicrophoneAlert?) -> String {
        switch alert {
        case .switched, nil: "mic.circle.fill"
        case .paused: "pause.circle.fill"
        case .silent, .refused: "mic.slash.circle.fill"
        }
    }

    private func tint(_ alert: MeetingMicrophoneAlert?) -> Color {
        switch alert {
        case .switched, nil: .brand
        case .paused: .danger
        case .silent, .refused: .warning
        }
    }
}
