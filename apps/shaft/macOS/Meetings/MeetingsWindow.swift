import AppKit
import SHAFTKit
import SwiftUI

/// The Mac's meetings: in the main window's detail pane (`.pane`, chosen from the sidebar), or in a window of their own
/// (`.window`, the Meetings row's Open in New Window). Recording starts from the toolbar's Record menu, which says to
/// tell the people in the meeting before its choices; what a recording is doing shows above the list only while there
/// is something to show (HIG: toolbars hold a view's main actions; keep a recording in sight).
struct MeetingsWindow: View {
    static let windowID = "meetings"

    let client: APIClient
    let recorder: MeetingRecorder
    let model: AppModel
    var layout: MeetingsLayout = .window
    var openInTab: ((Meeting) -> Void)? = nil

    var body: some View {
        MeetingsBrowser(client: client, layout: layout, refreshID: recorder.phase,
                        instances: model.session?.store,
                        openInTab: openInTab) {
            MeetingRecordStatus(recorder: recorder)
        }
        .environment(recorder)
        .toolbar {
            if layout == .window {
                ToolbarItem(placement: .primaryAction) {
                    MeetingRecordButton(recorder: recorder)
                }
            }
        }
        .frame(minWidth: layout == .window ? 760 : nil, minHeight: layout == .window ? 460 : nil)
    }
}

/// Record (a menu: the line about telling the people in the meeting, online or in person, the microphone), or Stop
/// while recording: the same actions as the Meeting menu. Recording starts only from the operator's own click.
struct MeetingRecordButton: View {
    let recorder: MeetingRecorder

    var body: some View {
        if recorder.isRecording {
            Button("Stop Recording", systemImage: "stop.fill") { Task { await recorder.stop() } }
                .tint(Color.danger)
                .help("Stop recording and send it to SHAFT")
        } else {
            Menu {
                Section("Tell the people in the meeting that you are recording.") {
                    Button("Record Online Meeting", systemImage: "video") { Task { await recorder.start(online: true) } }
                    Button("Record In-Person Meeting", systemImage: "person.2") {
                        Task { await recorder.start(online: false) }
                    }
                }
                Divider()
                MeetingMicrophoneMenu(recorder: recorder)
            } label: {
                Label("Record", systemImage: "record.circle")
            }
            .help("Record a meeting")
        }
    }
}

/// Above the list, only while it says something: the recording under way (what, since when, from which microphone,
/// microphone level, computer audio level when online, Stop), the upload, a failed send, what the last recording
/// could not keep, unreadable recordings. Idle and well, it takes no room.
/// The timer keeps the same width when the recording reaches an hour.
struct MeetingRecordStatus: View {
    let recorder: MeetingRecorder
    @Environment(MeetingEndPrompter.self) private var ending
    @Environment(\.openURL) private var openURL
    @State private var confirmDeleteDamaged = false

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            switch recorder.phase {
            case .recording(let started, let online):
                card(tint: recorder.isPaused ? .warning : .danger) {
                    HStack(spacing: Design.Space.s8) {
                        Image(systemName: recorder.isPaused ? "pause.circle.fill" : "record.circle.fill")
                            .foregroundStyle(recorder.isPaused ? Color.warning : Color.danger)
                        Text(recorder.isPaused ? "Recording is paused" : online ? "Recording the call" : "Recording in person").fontWeight(.semibold)
                        Spacer(minLength: Design.Space.s8)
                        SteadyTimerText(since: started)
                    }
                    if let from = recorder.recordingFrom {
                        Menu {
                            MeetingMicrophoneMenu(recorder: recorder).pickerStyle(.inline)
                        } label: {
                            Label("From \(from)", systemImage: "mic").lineLimit(1)
                        }
                        .menuStyle(.borderlessButton)
                        .font(.caption)
                        .foregroundStyle(Color.textSecondary)
                        .help("Change the microphone. The recording goes on.")
                        .accessibilityLabel("Microphone")
                        .accessibilityValue(from)
                    }
                    HStack(spacing: Design.Space.s8) {
                        TimelineView(.periodic(from: .now, by: 0.2)) { _ in
                            VStack(spacing: Design.Space.s4) {
                                meter(recorder.level, icon: "mic.fill", label: "Microphone")
                                if online {
                                    meter(recorder.systemLevel, icon: "speaker.wave.2.fill", label: "Computer audio")
                                }
                            }
                        }
                        Button("Stop", systemImage: "stop.fill") { Task { await recorder.stop() } }
                            .buttonStyle(.borderedProminent)
                            .tint(Color.danger)
                            .controlSize(.small)
                    }
                    if let notice = recorder.inputNotice { Text(notice).font(.caption).foregroundStyle(Color.warning) }
                    if let question = ending.question {
                        VStack(alignment: .leading, spacing: Design.Space.s4) {
                            Text(question.headline).fontWeight(.semibold)
                            Text(question.detail).font(.caption).foregroundStyle(Color.textSecondary)
                            Button(question.keepTitle) { ending.keep() }.controlSize(.small)
                        }
                    }
                    if let warning = recorder.warning { Text(warning).font(.caption).foregroundStyle(Color.danger) }
                    if recorder.hasSystemAudioWarning, let url = MacPermission.systemAudio.settingsURL {
                        Button("Open System Settings") { openURL(url) }.controlSize(.small)
                    }
                }
            case .uploading:
                card(tint: .brand) {
                    HStack(spacing: Design.Space.s8) {
                        if let uploader = recorder.uploader, uploader.totalBytes > 0 {
                            ProgressView(uploader.waiting ? "Upload interrupted. Trying again…" : "Sending to SHAFT…",
                                         value: Double(uploader.bytesSent),
                                         total: Double(uploader.totalBytes))
                        } else {
                            ProgressView("Sending to SHAFT…")
                        }
                        Button("Stop Sending") { recorder.cancelUpload() }.controlSize(.small)
                    }
                }
            case .failed(let message):
                card(tint: .danger) {
                    Label(message, systemImage: "exclamationmark.triangle.fill").foregroundStyle(Color.danger)
                    Button("Send Again") { Task { await recorder.sendPending() } }.controlSize(.small)
                }
            case .idle, .sent:
                EmptyView()
            }
            if !recorder.isRecording {
                if let reason = recorder.stoppedBecause {
                    card(tint: .brand) { Label(reason.said, systemImage: "stop.circle") }
                }
                // What the last recording could not keep stays said after it was sent (review 2026-11-27).
                if let warning = recorder.warning {
                    card(tint: .warning) {
                        Label(warning, systemImage: "exclamationmark.triangle.fill")
                    }
                }
                if !recorder.damaged.isEmpty { damaged }
            }
        }
        .font(.callout)
        .padding(.horizontal, Design.Space.s8)
        .padding(.top, hasContent ? Design.Space.s8 : 0)
    }

    private func meter(_ level: Float, icon: String, label: String) -> some View {
        HStack(spacing: Design.Space.s4) {
            Image(systemName: icon)
                .font(.caption)
                .foregroundStyle(Color.textSecondary)
                .frame(width: 14)
                .help(label)
            ProgressView(value: Double(level))
                .tint(Color.danger)
                .accessibilityLabel("\(label) level")
        }
    }

    private var hasContent: Bool {
        switch recorder.phase {
        case .recording, .uploading, .failed: true
        case .idle, .sent: recorder.warning != nil || !recorder.damaged.isEmpty
        }
    }

    private var damaged: some View {
        card(tint: .warning) {
            Text("\(recorder.damaged.count) recording\(recorder.damaged.count == 1 ? " holds" : "s hold") no readable "
                 + "audio and \(recorder.damaged.count == 1 ? "was" : "were") not sent.")
            HStack {
                Button("Show in Finder") { NSWorkspace.shared.activateFileViewerSelecting(recorder.damaged) }
                Button("Delete…", role: .destructive) { confirmDeleteDamaged = true }
            }
            .controlSize(.small)
        }
        .confirmationDialog(recorder.damaged.count == 1 ? "Delete the unreadable recording?"
                                                        : "Delete \(recorder.damaged.count) unreadable recordings?",
                            isPresented: $confirmDeleteDamaged, titleVisibility: .visible) {
            Button("Move to Trash", role: .destructive) { recorder.trashDamaged() }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("They hold no audio SHAFT can read and were never sent. They go to the Trash.")
        }
    }

    private func card<Content: View>(tint: Color, @ViewBuilder _ content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s8, content: content)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(Design.Space.s12)
            .background(tint.opacity(0.10), in: RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous)
                .strokeBorder(tint.opacity(0.30), lineWidth: 0.5))
    }
}
