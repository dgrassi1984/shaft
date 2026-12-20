import SHAFTKit
import SwiftUI

struct VoiceAndScreenStepView: View {
    @State private var microphone = VoicePermissions.microphone()
    @State private var speech = VoicePermissions.speechRecognition()
    @State private var askingMicrophone = false
    @State private var askingSpeech = false
    @State private var modelProblem: VoiceStartProblem?
    @State private var modelChecked = false
    @State private var downloadError: String?
    @State private var downloading = false

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s16) {
            Text("Voice and screen").font(.largeTitle.bold()).foregroundStyle(Color.textPrimary)
            AccessNote("Optional: each one can be allowed now or later, when you first use it.")
            VStack(alignment: .leading, spacing: Design.Space.s8) {
                Text("Microphone").font(.headline)
                AccessNote("To talk with your instance and to dictate messages.")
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
                italianModel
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
        .task { await checkItalianModel() }
        .task {
            while !Task.isCancelled {
                microphone = VoicePermissions.microphone()
                speech = VoicePermissions.speechRecognition()
                do { try await Task.sleep(for: .seconds(1)) } catch { return }
            }
        }
    }

    @ViewBuilder
    private var italianModel: some View {
        let download = VoiceModelDownload.shared
        if download.language == .it, let fraction = download.fraction {
            ProgressView("Downloading the Italian speech model…", value: fraction)
        } else if modelChecked, modelProblem == nil {
            AccessNote("The Italian speech model is installed.")
        } else if let modelProblem {
            Text(modelProblem.message).font(.footnote).foregroundStyle(Color.textSecondary)
            if modelProblem.fix == .downloadModel(.it) {
                Button("Download Italian speech model") {
                    downloadError = nil
                    downloading = true
                    Task {
                        do {
                            try await VoiceSetup.downloadModel(.it)
                            await checkItalianModel()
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

    private func checkItalianModel() async {
        do {
            try await VoiceSetup.checkModel(.it)
            modelProblem = nil
        } catch {
            modelProblem = error as? VoiceStartProblem ?? VoiceStartProblem(message: error.localizedDescription, fix: nil)
        }
        modelChecked = true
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
