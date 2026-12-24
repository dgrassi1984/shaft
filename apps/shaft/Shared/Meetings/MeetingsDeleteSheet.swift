import SHAFTKit
import SwiftUI

/// Confirm deleting one meeting or several chosen together. The audio only (the default for meetings chosen in the
/// list: it is most of the room a meeting takes, and the transcript stays readable by the operator and the instances),
/// or the whole meeting: the server then also takes back the notes instances were sent about it (meetings_delete.py).
/// Old meetings swept up by age (`whole`) start at the whole meeting with its voices. Either cannot be undone, so it
/// is always asked (HIG, Alerts: an uncommon delete that cannot be undone).
struct MeetingsDeleteSheet: View {
    let meetings: [Meeting]
    let store: MeetingsStore
    var done: () -> Void
    @State private var audioOnly: Bool
    @State private var forgetVoices: Bool

    init(meetings: [Meeting], store: MeetingsStore, whole: Bool = false, done: @escaping () -> Void) {
        self.meetings = meetings
        self.store = store
        self.done = done
        _audioOnly = State(initialValue: !whole)
        _forgetVoices = State(initialValue: whole)
    }

    /// The meetings whose audio can go now: finished, and still holding it.
    private var withAudio: [Meeting] {
        meetings.filter { $0.audioDeleted == nil && ["ready", "failed"].contains($0.state) }
    }

    private var title: String {
        meetings.count == 1 ? "Delete “\(meetings[0].displayTitle)”?" : "Delete \(meetings.count) meetings?"
    }

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s16) {
            Text(title).font(.headline)
            if !withAudio.isEmpty {
                Picker("Delete", selection: $audioOnly) {
                    Text("Audio only").tag(true)
                    Text("Whole meeting").tag(false)
                }
                .pickerStyle(.segmented)
                .labelsHidden()
            }
            Text(explanation)
                .fixedSize(horizontal: false, vertical: true)
            if !deletingAudio {
                Toggle(meetings.count == 1 ? "Also forget voices learned in this meeting"
                                           : "Also forget voices learned in these meetings", isOn: $forgetVoices)
            }
            Text("This cannot be undone.").foregroundStyle(Color.textSecondary)
            HStack {
                Spacer()
                Button("Cancel", role: .cancel, action: done)
                    .keyboardShortcut(.cancelAction)
                Button(deletingAudio ? "Delete Audio" : "Delete", role: .destructive) {
                    let audio = deletingAudio
                    let ids = (audio ? withAudio : meetings).map(\.id)
                    let forget = forgetVoices
                    done()
                    Task {
                        if audio {
                            await store.deleteAudio(ids)
                        } else {
                            await store.delete(ids, forgetVoices: forget)
                        }
                    }
                }
                .keyboardShortcut(.defaultAction)
            }
        }
        .uxScreen("meetings.delete")
        .padding(Design.Space.gutter)
        #if os(macOS)
        .frame(width: 440)
        #else
        .frame(maxWidth: 440, maxHeight: .infinity, alignment: .top)
        .presentationSizing(.fitted)          // an iPad's sheet as tall as what it says
        .presentationDetents([.medium, .large])
        #endif
    }

    private var deletingAudio: Bool { audioOnly && !withAudio.isEmpty }

    private var explanation: String {
        guard deletingAudio else {
            return (meetings.count == 1
                ? "Deletes the recording, the transcript and everything made from them, and takes back the notes "
                  + "instances were sent about it."
                : "Deletes their recordings, transcripts and everything made from them, and takes back the notes "
                  + "instances were sent about them.")
                + " What an instance wrote down itself stays."
        }
        var text = withAudio.count == 1
            ? "Deletes the recording and keeps the transcript. The meeting can no longer be processed again, and its "
              + "speakers' clips no longer play."
            : "Deletes \(withAudio.count) recordings and keeps their transcripts. They can no longer be processed "
              + "again, and their speakers' clips no longer play."
        let left = meetings.count - withAudio.count
        if left > 0 {
            text += " \(left) of the chosen \(left == 1 ? "has" : "have") no audio to delete and \(left == 1 ? "stays" : "stay") as \(left == 1 ? "it is" : "they are")."
        }
        return text
    }
}
