import SwiftUI

/// The bar across the top of the window while this device records a meeting: solid red (amber while the recording is
/// paused by an interruption), what is recording, the time since it started, and Stop. It shows wherever the app is
/// except Meetings, which holds the same controls, so a recording is never out of sight while the app is open (HIG,
/// Privacy: make it clear when you record). The time is a timer text, which redraws itself: no TimelineView or timer
/// of ours, and nothing animates while it shows.
struct RecordingBar: View {
    let title: String
    let since: Date
    var paused = false
    let open: () -> Void
    let stop: () -> Void

    var body: some View {
        HStack(spacing: Design.Space.s8) {
            Button(action: open) {
                HStack(spacing: Design.Space.s8) {
                    Image(systemName: paused ? "pause.circle.fill" : "record.circle.fill")
                        .imageScale(.large)
                    Text(title).fontWeight(.semibold)
                    Text(since, style: .timer)
                        .monospacedDigit()
                    Spacer(minLength: 0)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(paused ? "\(title), paused" : title)
            .accessibilityValue(Text(since, style: .timer))
            .accessibilityHint("Opens Meetings")
            Button(action: stop) {
                Label("Stop", systemImage: "stop.fill")
                    .fontWeight(.semibold)
                    .padding(.horizontal, Design.Space.s12)
                    .padding(.vertical, 4)
                    .background(Capsule().fill(Color.onRecording.opacity(0.22)))
            }
            .buttonStyle(.plain)
            .accessibilityLabel("Stop recording")
        }
        .font(.callout)
        .foregroundStyle(Color.onRecording)
        .padding(.vertical, Design.Space.s8)
        .padding(.horizontal, Design.Space.s12)
        .frame(maxWidth: .infinity)
        .background(paused ? Color.recordingPaused : Color.recording)
    }
}
