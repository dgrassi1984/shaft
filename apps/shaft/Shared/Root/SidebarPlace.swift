import SwiftUI

/// What the main window's detail pane shows. A sidebar row is a destination (HIG, Sidebars and Split views): choosing a
/// chat, Meetings or Reminders shows it in the same pane, where a sheet or a window of its own used to cover the chat.
enum SidebarPlace: Hashable {
    case chat
    case meetings
    case reminders
}

/// The sidebar's Meetings row: while this device records, a red mark and the time since the recording started, so the
/// recording is in sight from any chat.
struct MeetingsRow: View {
    var recordingSince: Date?
    var open: () -> Void

    var body: some View {
        Button(action: open) {
            HStack {
                Label("Meetings", systemImage: "waveform")
                Spacer()
                if let recordingSince {
                    HStack(spacing: 4) {
                        Image(systemName: "record.circle.fill").foregroundStyle(Color.danger)
                        // A timer text redraws itself: no TimelineView in a list row.
                        Text(recordingSince, style: .timer)
                            .font(.caption.monospacedDigit())
                            .foregroundStyle(Color.danger)
                    }
                    .accessibilityElement(children: .ignore)
                    .accessibilityLabel("Recording")
                }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}
