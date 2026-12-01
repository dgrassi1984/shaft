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

    // A touch needs 44 pt on iOS (HIG, Buttons): Stop sits beside the status, and a near miss must not open Meetings
    // while the recording goes on. A pointer is precise: 30 pt on the Mac, as its toolbar's buttons. Minimums, so Dynamic Type grows it.
    #if os(iOS)
    private static let height: CGFloat = 44
    private static let stopWidth: CGFloat = 44
    #else
    private static let height: CGFloat = 30
    private static let stopWidth: CGFloat = 32
    #endif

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
                        .fixedSize(horizontal: true, vertical: false)
                }
                .padding(.leading, 12)
                .padding(.trailing, 8)
                .frame(minHeight: Self.height)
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
                    .frame(minWidth: Self.stopWidth, minHeight: Self.height)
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
