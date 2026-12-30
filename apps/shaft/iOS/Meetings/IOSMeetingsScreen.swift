import SHAFTKit
import SwiftUI

/// The iPhone's and iPad's meetings, with Record above the list: in the iPad's detail pane (`.pane`) or pushed over the
/// phone's chat (`.stack`).
struct IOSMeetingsScreen: View {
    let client: APIClient
    let recorder: IOSMeetingRecorder
    let model: AppModel
    let layout: MeetingsLayout

    var body: some View {
        MeetingsBrowser(client: client, layout: layout, refreshID: recorder.lastSent,
                        clipPlaybackAllowed: recorder.started == nil && !recorder.starting,
                        instances: model.session?.store, requested: model.openMeeting, opened: { id in if model.openMeeting == id { model.openMeeting = nil } },
                        stopRecording: recorder.started != nil ? { recorder.stop() } : nil) {
            // Above the list, in its column: as an inset over the whole view it covered the list's first rows and the
            // navigation title (2026-11-26, iPhone).
            controls
        }
    }

    private var controls: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            if let started = recorder.started {
                TimelineView(.periodic(from: started, by: 1)) { context in
                    Label(meetingClock(context.date.timeIntervalSince(started)),
                          systemImage: recorder.interrupted ? "pause.circle.fill" : "record.circle.fill")
                        .monospacedDigit()
                        .fontWeight(.semibold)
                        .foregroundStyle(recorder.interrupted ? Color.warning : Color.danger)
                        .accessibilityLabel("Recording elapsed time")
                        .accessibilityValue(meetingClock(context.date.timeIntervalSince(started)))
                }
                if recorder.interrupted { Text("Recording paused by an audio interruption.") }
                microphone
                if !recorder.interrupted, let problem = recorder.inputChoiceProblem {       // it says the recording goes on
                    Text(problem).font(.callout).foregroundStyle(Color.danger)
                }
                if let question = recorder.question {
                    MeetingEndQuestionView(question: question, keep: { recorder.keepRecording() },
                                           stop: { recorder.stop() })
                }
                // A dead or covered microphone shows as a still bar (review 2026-11-27: it looked like a quiet room).
                TimelineView(.periodic(from: .now, by: 0.2)) { _ in
                    ProgressView(value: Double(recorder.level))
                        .tint(Color.brand)
                        .accessibilityLabel("Microphone level")
                }
                Button("Stop", systemImage: "stop.fill") { recorder.stop() }
                    .buttonStyle(.borderedProminent)
                    .tint(Color.danger)
            } else {
                Text("Tell the people in the meeting that you are recording. This device records its own microphone "
                     + "only: a call on it is heard as the room hears it, record a call on the Mac.")
                    .font(.callout)
                    .foregroundStyle(Color.textSecondary)
                Button("Record", systemImage: "mic.fill") {
                    ReadAloudRequests.shared.stop()
                    Task { await recorder.start() }
                }
                .buttonStyle(.borderedProminent)
                .disabled(recorder.starting)
            }
            if let stopped = recorder.stoppedBecause {
                Text(stopped.said)
                    .font(.callout)
                    .foregroundStyle(Color.textSecondary)
            }
            if let problem = recorder.problem {
                Text(problem).font(.callout).foregroundStyle(Color.danger)
            }
            ForEach(recorder.damagedRecordings, id: \.self) { file in
                // Kept on the device, never sent: shareable (to the Mac, Files) and deletable (review 2026-11-27).
                VStack(alignment: .leading, spacing: Design.Space.s4) {
                    Text("Recording damaged. File kept: \(file.lastPathComponent)")
                        .font(.callout).foregroundStyle(Color.danger)
                    HStack {
                        ShareLink("Share", item: file)
                        Button("Delete", role: .destructive) { recorder.deleteDamaged(file) }
                    }
                    .font(.callout)
                }
            }
            if let uploader = recorder.uploader {
                if case .uploading(let progress) = uploader.state {
                    ProgressView(value: progress) {
                        Text(uploader.waiting ? "Upload interrupted. Trying again…" : "Uploading recording…")
                    } currentValueLabel: {
                        Text(MeetingPresentation.uploadPercentText(progress))
                    }
                } else {
                    ProgressView(uploader.waiting ? "Upload interrupted. Trying again…" : "Preparing or finishing upload…")
                }
            } else if let problem = recorder.uploadProblem {
                Text(problem).font(.callout).foregroundStyle(Color.danger)
            } else if recorder.lastSent != nil {
                Text("Recording uploaded.").font(.callout).foregroundStyle(Color.textSecondary)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(Design.Space.s16)
    }

    @ViewBuilder private var microphone: some View {
        let name = recorder.currentInput?.name ?? "Microphone"
        if recorder.inputs.count > 1 {
            Menu {
                ForEach(recorder.inputs) { input in
                    Button {
                        recorder.chooseInput(input.id)
                    } label: {
                        if input.id == recorder.currentInput?.id {
                            Label(input.name, systemImage: "checkmark")
                        } else {
                            Text(input.name)
                        }
                    }
                }
            } label: {
                Label(name, systemImage: "chevron.up.chevron.down")
                    .touchTarget()
            }
            .font(.callout)
            .tint(Color.brand)
            .disabled(recorder.interrupted)
            .accessibilityLabel("Microphone")
            .accessibilityValue(name)
        } else {
            Text(name).font(.callout).foregroundStyle(Color.textSecondary)
        }
    }
}
