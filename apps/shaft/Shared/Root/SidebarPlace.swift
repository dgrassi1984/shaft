import SHAFTKit
import SwiftUI

/// What the main window's detail pane shows. A sidebar row is a destination (HIG, Sidebars and Split views): choosing a
/// chat, Meetings or Reminders shows it in the same pane, where a sheet or a window of its own used to cover the chat.
enum SidebarPlace: Hashable {
    case chat
    case meetings
    case reminders
    case approvals
    case contacts
    case waiting
    case unread
    case calendar
}

/// The sidebar's Meetings row: while this device records, a red mark and the time since the recording started, so the
/// recording is in sight from any chat; while the server transcribes a meeting, a spinner (with the count past one); and
/// the transcribed meetings no account holds yet, a count to file.
/// The timer updates on its own and keeps the same width at the hour.
struct MeetingsRow: View {
    var recordingSince: Date?
    /// The server's marks (the chat list's `meetings`); nil from a server before them.
    var counts: MeetingCounts? = nil
    var open: () -> Void

    var body: some View {
        Button(action: open) {
            HStack {
                Label("Meetings", systemImage: "waveform")
                Spacer()
                if let recordingSince {
                    HStack(spacing: 4) {
                        Image(systemName: "record.circle.fill").foregroundStyle(Color.danger)
                        SteadyTimerText(since: recordingSince)
                            .font(.caption)
                            .foregroundStyle(Color.danger)
                    }
                    .accessibilityElement(children: .ignore)
                    .accessibilityLabel("Recording")
                }
                if let processing = counts?.processing, processing > 0 {
                    HStack(spacing: 4) {
                        ProgressView().controlSize(.mini)
                        if processing > 1 {
                            Text("\(processing)").font(.caption.monospacedDigit()).foregroundStyle(Color.textSecondary)
                        }
                    }
                    .accessibilityElement(children: .ignore)
                    .accessibilityLabel(processing == 1 ? "1 meeting processing" : "\(processing) meetings processing")
                    .help(processing == 1 ? "A meeting is being transcribed" : "\(processing) meetings are being transcribed")
                }
                if let unfiled = counts?.unfiled, unfiled > 0 {
                    Text("\(unfiled)")
                        .font(.caption.weight(.semibold).monospacedDigit())
                        .foregroundStyle(Color.onAccent)
                        .padding(.horizontal, 6).padding(.vertical, 1)
                        .background(Capsule().fill(Color.brand))
                        .accessibilityLabel(unfiled == 1 ? "1 meeting to file" : "\(unfiled) meetings to file")
                        .help(unfiled == 1 ? "A meeting has no account yet" : "\(unfiled) meetings have no account yet")
                }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}
