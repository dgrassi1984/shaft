import AVFoundation
import Observation
import SHAFTKit
import SwiftUI

/// Choose and preview this device's voices. Only an explicit Preview tap produces audio.
///
/// `embedded`: shown inside another screen (the voice screen's first-time choice) rather than as its own sheet: no
/// navigation bar, title or Done of its own, and choosing never dismisses — `dismiss` there is the voice screen's
/// own, and closed voice mode as the voice was chosen (M3, iPhone Simulator). The host acts on `onChosen`.
struct VoicePicker: View {
    let client: APIClient
    let instance: String
    let language: VoiceLanguage
    var embedded = false
    var onChosen: (VoicesResponse) -> Void = { _ in }
    @Environment(\.dismiss) private var dismiss
    @State private var installed: [VoicesResponse.AvailableVoice] = []
    /// What the server's own voices speak in this language.
    @State private var server: [VoicesResponse.AvailableVoice] = []
    @State private var current: String?
    @State private var serverRead = ReadState()
    @State private var installedRead = ReadState()
    @State private var voiceKey: [String] = []
    @State private var errors: [String: String] = [:]
    @State private var saving = false
    @State private var preview = VoicePreview()

    var body: some View {
        Group {
            if embedded {
                list
            } else {
                NavigationStack {
                    list
                        .navigationTitle("Choose a voice for \(instance)")
                        .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Done") { dismiss() } } }
                }
            }
        }
        .uxScreen("voice.picker")
        .task(id: [instance, language.rawValue]) {
            let key = [instance, language.rawValue]
            if voiceKey != key {
                voiceKey = key
                current = nil
                installed = []
                server = []
                installedRead.reset()
                serverRead.reset()
            }
            async let remote: Void = load()
            let voices = await InstalledVoices.report().filter {
                $0.language.lowercased() == language.rawValue || $0.language.lowercased().hasPrefix(language.rawValue + "-")
            }
            if !Task.isCancelled {
                installed = voices
                installedRead.succeed()
            }
            await remote
        }
        .onDisappear { preview.stop() }
    }

    private var list: some View {
            List {
                LoadWarnings(serverRead.failure) { await load() }
                let read = ReadState.all([serverRead, installedRead])
                let hasRows = !installed.isEmpty || !server.isEmpty
                if read.isPending(hasRows: hasRows) {
                    LoadPending("Loading voices…")
                } else if read.isUpdating(hasRows: hasRows) {
                    LoadUpdating()
                }
                if !server.isEmpty {
                    Section {
                        ForEach(server, id: \.identifier) { row($0) }
                    } header: {
                        Text("From your SHAFT server")
                    } footer: {
                        Text("The server's Mac speaks, the same on every device. A voice of this device stands in when it cannot. The first preview can take some seconds.")
                    }
                }
                ForEach(["premium", "enhanced", "default"], id: \.self) { quality in
                    let voices = installed.filter { $0.quality == quality }
                    if !voices.isEmpty {
                        Section(quality.capitalized) {
                            ForEach(voices, id: \.identifier) { row($0) }
                        }
                    }
                }
                if read.isEmpty(hasRows: hasRows) {
                    Text("No voices for this language are installed.").foregroundStyle(Color.textSecondary)
                }
                Section {} footer: {
                    #if os(iOS)
                    Text("Install more voices in Settings → Accessibility → Spoken Content → Voices.")
                    #else
                    Text("Install more voices in System Settings → Accessibility → Spoken Content.")
                    #endif
                }
            }
            .buttonStyle(.borderless)
            .scrollContentBackground(.hidden)
            .background(Color.canvas)
    }

    private func row(_ voice: VoicesResponse.AvailableVoice) -> some View {
        let previewing = preview.identifier == voice.identifier
        return VStack(alignment: .leading, spacing: Design.Space.s4) {
            HStack {
                VStack(alignment: .leading, spacing: Design.Space.s4) {
                    Text(voice.name)
                    Text(voice.language).font(.caption).foregroundStyle(Color.textSecondary)
                    if voice.emotion == true {
                        Text("Expresses emotion").font(.caption).foregroundStyle(Color.textSecondary)
                    }
                    if current == voice.identifier {
                        Label("In use", systemImage: "checkmark").font(.caption)
                    }
                }
                Spacer()
                Button {
                    preview.toggle(voice, language: language, speed: client.cachedSpeed(instance), client: client)
                } label: {
                    Text(previewing ? "Stop preview" : "Preview").quietHitArea()
                }
                .accessibilityLabel(previewing ? "Stop preview of \(voice.name)" : "Preview \(voice.name)")
                Button { choose(voice) } label: { Text("Choose").quietHitArea() }
                    .disabled(!serverRead.answered || saving)
                    .accessibilityLabel("Choose \(voice.name)")
            }
            if let error = errors[voice.identifier] {
                Text(error).font(.footnote).foregroundStyle(Color.warning)
            } else if preview.failed == voice.identifier {
                Text("The server could not speak just now. Try again in a moment.")
                    .font(.footnote).foregroundStyle(Color.warning)
            }
        }
    }

    private func load() async {
        let key = [instance, language.rawValue]
        do {
            let answer = try await client.voices(instance)
            guard !Task.isCancelled, voiceKey == key else { return }
            current = answer.voices[language.rawValue].flatMap { $0 }?.identifier
            server = (answer.available["server"] ?? []).filter { $0.language.hasPrefix(language.rawValue) }
            serverRead.succeed()
        } catch {
            if !Task.isCancelled, voiceKey == key { serverRead.fail(error) }
        }
    }

    private func choose(_ voice: VoicesResponse.AvailableVoice) {
        saving = true
        errors[voice.identifier] = nil
        preview.stop()
        Task {
            defer { saving = false }
            do {
                let answer = try await client.setVoice(instance, language: language.rawValue, identifier: voice.identifier)
                onChosen(answer)
                if !embedded { dismiss() }
            } catch { errors[voice.identifier] = APIError.from(error)?.message }
        }
    }
}

/// Retain the synthesizer and clear the preview state when a sample finishes naturally.
@MainActor
@Observable
private final class VoicePreview: NSObject, AVSpeechSynthesizerDelegate {
    private let synthesizer = AVSpeechSynthesizer()
    private let serverSynth = SystemReadAloudSynth()
    private(set) var identifier: String?
    /// The voice the server could not preview.
    private(set) var failed: String?

    override init() {
        super.init()
        synthesizer.delegate = self
    }

    func toggle(_ voice: VoicesResponse.AvailableVoice, language: VoiceLanguage, speed: Double, client: APIClient) {
        let stopping = identifier == voice.identifier
        stop()
        guard !stopping else { return }
        let sample = language == .en ? "Hello. This is the voice I will use." : "Ciao. Questa è la voce che userò."
        if let server = ServerSpeech(client: client, voice: voice.identifier) {
            identifier = voice.identifier
            serverSynth.speed = speed
            serverSynth.speak([sample], server: server, voice: nil, onProgress: {}, onFinish: { [weak self] in
                guard let self, self.identifier == voice.identifier else { return }
                self.identifier = nil
                if self.serverSynth.serverFailed { self.failed = voice.identifier }
            })
            return
        }
        guard let installedVoice = AVSpeechSynthesisVoice(identifier: voice.identifier) else { return }
        let utterance = AVSpeechUtterance(string: sample)
        utterance.voice = installedVoice
        utterance.rate = VoiceSpeed.utteranceRate(speed)
        identifier = voice.identifier
        synthesizer.speak(utterance)
    }

    func stop() {
        identifier = nil
        failed = nil
        synthesizer.stopSpeaking(at: .immediate)
        serverSynth.stop()
    }

    nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didFinish utterance: AVSpeechUtterance) {
        Task { @MainActor [weak self] in
            guard let self, !self.synthesizer.isSpeaking, self.identifier?.hasPrefix("server:") != true else { return }
            self.identifier = nil
        }
    }
}
