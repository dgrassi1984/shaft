import AppKit
import SHAFTKit
import SwiftUI

/// The menu bar extra's menu, and the Meeting menu's items: record online or in person, stop, and what happened to the
/// last recording. Recording always starts from the operator's own click; the line about telling the people in the
/// meeting is shown before every start.
struct MeetingMenuItems: View {
    let recorder: MeetingRecorder
    /// Meetings in the main window's detail pane, the window brought forward.
    let show: () -> Void
    /// Meetings in a window of their own.
    let openWindow: () -> Void

    var body: some View {
        Button("Show Meetings", action: show)
            .keyboardShortcut("m", modifiers: [.option, .command])
        Button("Open Meetings in New Window", action: openWindow)
        Divider()

        switch recorder.phase {
        case .recording(let started, let online):
            Text(recorder.isPaused ? "Recording is paused" : online ? "Recording the call" : "Recording in person")
            Text("Since \(started.formatted(date: .omitted, time: .shortened))")
            if let from = recorder.recordingFrom { Text("From \(from)") }
            if let notice = recorder.inputNotice { Text(notice) }
            if let warning = recorder.warning { Text(warning) }
            MeetingMicrophoneMenu(recorder: recorder)
            Divider()
            Button("Stop Recording") { Task { await recorder.stop() } }
                .keyboardShortcut("r", modifiers: [.command, .shift])
        default:
            Text("Tell the people in the meeting that you are recording.")
            Button("Record Online Meeting") { Task { await recorder.start(online: true) } }
                .keyboardShortcut("r", modifiers: [.command, .shift])
            Button("Record In-Person Meeting") { Task { await recorder.start(online: false) } }
            MeetingMicrophoneMenu(recorder: recorder)
            status
            if let reason = recorder.stoppedBecause { Text(reason.said) }
            if let warning = recorder.warning { Text(warning) }
            if !recorder.damaged.isEmpty {
                Button("Show \(recorder.damaged.count) Unreadable Recording\(recorder.damaged.count == 1 ? "" : "s") in Finder") {
                    NSWorkspace.shared.activateFileViewerSelecting(recorder.damaged)
                }
            }
        }
    }

    @ViewBuilder private var status: some View {
        switch recorder.phase {
        case .uploading:
            Divider()
            if let uploader = recorder.uploader, uploader.totalBytes > 0 {
                Text((uploader.waiting ? "Upload interrupted. Trying again… " : "Sending to SHAFT… ")
                     + "\(Int(100 * Double(uploader.bytesSent) / Double(uploader.totalBytes)))%")
            } else {
                Text("Sending to SHAFT…")
            }
            Button("Stop Sending") { recorder.cancelUpload() }
        case .sent:
            Divider()
            Text("Sent to SHAFT: the transcript follows.")
        case .failed(let message):
            Divider()
            Text(message)
            Button("Send Again") { Task { await recorder.sendPending() } }
        default:
            EmptyView()
        }
    }
}

/// The menu bar icon: while recording, a red dot and the time recorded, the one colored item a menu bar extra keeps
/// (a template image takes the menu bar's own color, which says nothing about recording).
struct MeetingMenuLabel: View {
    let recorder: MeetingRecorder
    /// Co-work is listening: an ear beside the icon (a recording's dot and time take its place).
    var coworkListening = false
    /// A Co-work confirmation shown for a moment: the ear fills when the name is heard, a check when a request is sent.
    var coworkFlash: CoworkCue? = nil

    var body: some View {
        if recorder.isRecording {
            // A TimelineView in a MenuBarExtra label rerenders the status item in a loop, pegging the main thread and growing memory without bound.
            Label {
                Text(Duration.seconds(recorder.recordedSeconds).formatted(.time(pattern: .minuteSecond)))
            } icon: {
                Image(nsImage: recorder.isPaused ? Self.pausedMark : Self.recordingDot)
            }
                .labelStyle(.titleAndIcon)
                .monospacedDigit()
                .accessibilityLabel(recorder.isPaused ? "The SHAFT meeting recording is paused" : "SHAFT is recording a meeting")
        } else if coworkListening {
            Label {
                Text(Image(systemName: coworkFlash == .sent ? "checkmark.circle.fill"
                                       : coworkFlash == .heard ? "ear.fill" : "ear"))
            } icon: {
                Image(systemName: "waveform.circle")
            }
                .labelStyle(.titleAndIcon)
                .accessibilityLabel("SHAFT meetings and Co-work")
        } else {
            Image(systemName: "waveform.circle")
                .accessibilityLabel("SHAFT meetings")
        }
    }

    /// Made once: red in both appearances, never a template, so the menu bar does not repaint it in its own color.
    static let recordingDot = mark("circle.fill", .systemRed, "Recording")
    /// Nothing is being recorded: not the red dot (it said Recording while nothing was recorded).
    static let pausedMark = mark("pause.circle.fill", .systemOrange, "Paused")

    private static func mark(_ symbol: String, _ color: NSColor, _ description: String) -> NSImage {
        let configuration = NSImage.SymbolConfiguration(pointSize: 13, weight: .regular)
            .applying(NSImage.SymbolConfiguration(paletteColors: [color]))
        let image = NSImage(systemSymbolName: symbol, accessibilityDescription: description)?
            .withSymbolConfiguration(configuration) ?? NSImage()
        image.isTemplate = false
        return image
    }
}

/// The Meeting menu's Microphone submenu: System Default or one connected input, kept for the next recordings
/// (online and in person). While recording it changes the microphone of that recording only, without stopping it.
struct MeetingMicrophoneMenu: View {
    let recorder: MeetingRecorder

    var body: some View {
        Picker("Microphone", selection: Binding(get: { recorder.selectedMicrophone ?? "" },
                                                set: { recorder.selectMicrophone($0.isEmpty ? nil : $0) })) {
            Text(recorder.defaultMicrophoneName.map { "System Default (\($0))" } ?? "System Default").tag("")
            ForEach(recorder.microphoneEntries) { mic in Text(mic.name).tag(mic.uid) }
        }
        .pickerStyle(.menu)
    }
}
