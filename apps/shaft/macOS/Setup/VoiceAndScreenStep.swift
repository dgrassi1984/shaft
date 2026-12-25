import SHAFTKit
import SwiftUI

struct VoiceAndScreenStepView: View {
    @AppStorage(SidebarCowork.storageKey) private var coworkToday = false
    @State private var microphone = VoicePermissions.microphone()
    @State private var speech = VoicePermissions.speechRecognition()
    @State private var askingMicrophone = false
    @State private var askingSpeech = false

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s16) {
            Text("Voice and screen").font(.largeTitle.bold()).foregroundStyle(Color.textPrimary)
            AccessNote("Optional: each one can be allowed now or later, when you first use it.")
            VStack(alignment: .leading, spacing: Design.Space.s8) {
                Text("Microphone").font(.headline)
                AccessNote("To talk with your instance, use Co-work and dictate messages.")
                Text(status(microphone)).font(.callout)
                Button("Allow microphone") {
                    askingMicrophone = true
                    Task {
                        _ = await VoicePermissions.requestMicrophone()
                        microphone = VoicePermissions.microphone()
                        askingMicrophone = false
                    }
                }
                .disabled(askingMicrophone || microphone != .notDetermined)
                Toggle(SidebarCowork.title, isOn: $coworkToday)
                AccessNote(SidebarCowork.detail)
            }
            VStack(alignment: .leading, spacing: Design.Space.s8) {
                Text("Speech recognition").font(.headline)
                AccessNote("Turn what you say into text on this Mac.")
                Text(status(speech)).font(.callout)
                Button("Allow speech recognition") {
                    askingSpeech = true
                    Task {
                        speech = await VoicePermissions.requestSpeechRecognition()
                        askingSpeech = false
                    }
                }
                .disabled(askingSpeech || speech != .notDetermined)
                SpeechModelRow(language: .en)
                SpeechModelRow(language: .it)
            }
            VStack(alignment: .leading, spacing: Design.Space.s8) {
                Text("Screen Recording").font(.headline)
                AccessNote("So your instance can look at the window in front or your screen when you ask, as in \"do you see anything wrong here?\". Turn it on per instance in Access.")
                ScreenRecordingPermissionRows()
            }
            VStack(alignment: .leading, spacing: Design.Space.s8) {
                Text("Share menu", tableName: "ShareMenu").font(.headline)
                ShareMenuToggle.explanation.font(.footnote).foregroundStyle(Color.textSecondary)
                ShareMenuToggle()
            }
        }
        .task {
            while !Task.isCancelled {
                microphone = VoicePermissions.microphone()
                speech = VoicePermissions.speechRecognition()
                do { try await Task.sleep(for: .seconds(1)) } catch { return }
            }
        }
    }

    private func status(_ status: VoicePermissions.Status) -> LocalizedStringKey {
        switch status {
        case .granted: "Allowed"
        case .denied: "Permission denied"
        case .restricted: "Restricted by macOS"
        case .notDetermined: "Permission not yet requested"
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
