import SwiftUI

/// A compact capsule centered below the header, with a red mark and elapsed time (amber when paused) and a Stop button.
/// Tapping the status opens Meetings, which has its own recording controls. SwiftUI's timer text updates on its own,
/// so the pill needs no timer or animation.
struct RecordingPill: View {
    let title: String
    let since: Date
    var paused = false
    let open: () -> Void
    let stop: () -> Void

    var body: some View {
        HStack(spacing: 0) {
            Button(action: open) {
                HStack(spacing: 6) {
                    Image(systemName: paused ? "pause.circle.fill" : "record.circle.fill")
                        .foregroundStyle(paused ? Color.warning : Color.danger)
                    Text(paused ? "Paused" : "Recording")
                        .fontWeight(.medium)
                        .foregroundStyle(Color.textPrimary)
                    Text(since, style: .timer)
                        .monospacedDigit()
                        .foregroundStyle(paused ? Color.warning : Color.danger)
                        .fixedSize()
                }
                .padding(.leading, 12)
                .padding(.trailing, 8)
                .frame(height: 30)
                .contentShape(Capsule())
            }
            .buttonStyle(.plain)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(title)
            .accessibilityValue(Text(since, style: .timer))
            .accessibilityHint("Opens Meetings")
            .help(title)

            Rectangle()
                .fill(Color.hairline)
                .frame(width: 1, height: 16)

            Button(action: stop) {
                Image(systemName: "stop.fill")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(Color.danger)
                    .frame(width: 32, height: 30)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel("Stop recording")
            .help("Stop recording")
        }
        .font(.callout)
        .glassSurface(in: Capsule())
        .frame(maxWidth: .infinity)
        .padding(.top, 6)
        .padding(.bottom, 4)
    }
}
