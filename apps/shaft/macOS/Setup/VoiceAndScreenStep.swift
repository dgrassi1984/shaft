import SHAFTKit
import SwiftUI

struct VoiceAndScreenStepView: View {
    let instance: String?
    let isPaired: Bool
    @Environment(AppModel.self) private var model
    @Environment(\.coworkSession) private var cowork
    @AppStorage(SidebarCowork.storageKey) private var coworkToday = false
    @AppStorage(MeetingPrompter.calendarKey) private var suggestCalendar = false
    @AppStorage(MeetingPrompter.callsKey) private var suggestCalls = false

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s16) {
            Text("Permissions and voice").font(.largeTitle.bold()).foregroundStyle(Color.textPrimary)
            AccessNote("Everything here is optional. You can change these choices later in Settings.")
            MacPermissionRows(permissions: [.notifications, .microphone, .speech, .screen, .systemAudio], app: model)
            AccessNote("To let an instance look at your screen when you ask, turn it on in that instance’s Settings → Access.")
            VStack(alignment: .leading, spacing: Design.Space.s8) {
                Text("Speech models").font(.headline)
                SpeechModelRow(language: .en)
                SpeechModelRow(language: .it)
            }
            VStack(alignment: .leading, spacing: Design.Space.s8) {
                Text("Co-work").font(.headline)
                if isPaired, let cowork, let instance {
                    Toggle("Enable Co-work", isOn: Binding(get: { cowork.enabled }, set: { on in
                        if on { cowork.instance = instance }
                        cowork.setEnabled(on)
                    }))
                    AccessNote("While Co-work is on, SHAFT listens on this Mac for your instance’s name or the talk shortcut.")
                } else {
                    AccessNote("After setup, you can turn on listening in Settings → Co-work.")
                }
                Toggle(SidebarCowork.title, isOn: $coworkToday)
                AccessNote(SidebarCowork.detail)
            }
            VStack(alignment: .leading, spacing: Design.Space.s8) {
                Text("Suggest recording").font(.headline)
                Toggle("Before calendar meetings", isOn: $suggestCalendar)
                Toggle("When a call starts", isOn: $suggestCalls)
                AccessNote("SHAFT offers to record. Recording starts when you click Record.")
            }
            VStack(alignment: .leading, spacing: Design.Space.s8) {
                Text("Share menu", tableName: "ShareMenu").font(.headline)
                ShareMenuToggle.explanation.font(.footnote).foregroundStyle(Color.textSecondary)
                ShareMenuToggle()
            }
        }
    }
}

private struct SpeechModelRow: View {
    let language: VoiceLanguage
    @State private var modelProblem: VoiceStartProblem?
    @State private var modelChecked = false
    @State private var downloadError: String?
    @State private var downloading = false

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            let download = VoiceModelDownload.shared
            if download.language == language, let fraction = download.fraction {
                ProgressView("Downloading the \(VoiceLabels.language(language)) speech model…", value: fraction)
            } else if modelChecked, modelProblem == nil {
                AccessNote("The \(VoiceLabels.language(language)) speech model is installed.")
            } else if let modelProblem {
                Text(modelProblem.message).font(.footnote).foregroundStyle(Color.textSecondary)
                if modelProblem.fix == .downloadModel(language) {
                    Button("Download \(VoiceLabels.language(language)) speech model") {
                        downloadError = nil
                        downloading = true
                        Task {
                            do {
                                try await VoiceSetup.downloadModel(language)
                                await checkModel()
                            } catch {
                                downloadError = error.localizedDescription
                            }
                            downloading = false
                        }
                    }
                    .disabled(downloading || download.language != nil)
                }
            }
            if let downloadError { Text(downloadError).foregroundStyle(Color.warning) }
        }
        .task { await checkModel() }
    }

    private func checkModel() async {
        do {
            try await VoiceSetup.checkModel(language)
            modelProblem = nil
        } catch {
            modelProblem = error as? VoiceStartProblem ?? VoiceStartProblem(message: error.localizedDescription, fix: nil)
        }
        modelChecked = true
    }
}
