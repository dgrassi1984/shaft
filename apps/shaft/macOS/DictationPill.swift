import SwiftUI

/// Dictation that goes on while its chat is not on show: a compact capsule below the header, as a recording's
/// (RecordingPill). Its name opens the chat it writes to; Stop ends it, the words kept in that chat's draft. `failed`:
/// it could not start, and that chat's alert says why.
struct DictationPill: View {
    let chat: String
    let failed: Bool
    var refining: Bool = false
    let open: () -> Void
    let stop: () -> Void

    var body: some View {
        HStack(spacing: 0) {
            Button(action: open) {
                HStack(spacing: 6) {
                    if failed {
                        Image(systemName: "exclamationmark.triangle.fill")
                            .foregroundStyle(Color.warning)
                    } else if refining {
                        ProgressView().controlSize(.small)
                    } else {
                        Image(systemName: "waveform")
                            .foregroundStyle(Color.brand)
                    }
                    Text(failed ? "Dictation could not start"
                         : refining ? "Refining for \(chat)…"
                         : "Dictating to \(chat)")
                        .fontWeight(.medium)
                        .foregroundStyle(refining && !failed ? Color.textSecondary : Color.textPrimary)
                        .lineLimit(1)
                }
                .padding(.leading, 12)
                .padding(.trailing, 8)
                .frame(minHeight: 30)
                .contentShape(Capsule())
            }
            .buttonStyle(.plain)
            .accessibilityHint("Opens that chat")
            .help(chat)

            Rectangle()
                .fill(Color.hairline)
                .frame(width: 1, height: 16)

            Button(action: stop) {
                Image(systemName: failed || refining ? "xmark" : "stop.fill")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(refining && !failed ? Color.textSecondary : Color.brand)
                    .frame(minWidth: 32, minHeight: 30)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel(failed ? "Dismiss" : refining ? "Cancel refining" : "Stop dictation")
            .help(failed ? "Dismiss" : refining ? "Cancel refining" : "Stop dictation")
        }
        .font(.callout)
        .glassSurface(in: Capsule())
        .frame(maxWidth: 420)                            // a long thread title is cut, not the capsule spread
        .frame(maxWidth: .infinity)
        .padding(.top, 6)
        .padding(.bottom, 4)
    }
}
