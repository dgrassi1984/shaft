import SHAFTKit
import SwiftUI

struct CoworkMenuItems: View {
    @Bindable var session: CoworkSession
    let open: (ChatTarget) -> Void

    private var queue: [CoworkQueue.Request] {
        session.queue.active + session.queue.finished.filter {
            if case .failed = $0.state { return true }
            return false
        }
    }

    var body: some View {
        Section("Co-work") {
            Button(session.enabled ? "Turn Off Co-work   \(CoworkHotKeys.toggleShortcut)"
                                   : "Turn On Co-work   \(CoworkHotKeys.toggleShortcut)") { session.toggle() }
            Text(session.status)
            if !queue.isEmpty {
                Menu("Queue") {
                    ForEach(queue) { request in
                        let words = request.text.split(whereSeparator: \.isWhitespace).prefix(7).joined(separator: " ")
                        Text("\(words) · \(queueStatus(request.state))")
                    }
                }
            }
            if !session.answers.isEmpty {
                Menu("Recent Answers") {
                    ForEach(session.answers.reversed()) { answer in
                        Button(answer.line.isEmpty ? "Open Answer" : answer.line) { open(answer.target) }
                    }
                }
            }
            Picker("Mode", selection: $session.mode) {
                ForEach(CoworkSession.Mode.allCases, id: \.self) { Text($0.title).tag($0) }
            }
            Toggle("Voice Replies", isOn: $session.voiceReplies)
            if session.enabled {
                Menu("Pause Co-work") {
                    Button("For 15 Minutes") { session.pauseListening(until: Date().addingTimeInterval(900)) }
                    Button("For 1 Hour") { session.pauseListening(until: Date().addingTimeInterval(3600)) }
                    Button("Until Tomorrow") {
                        let calendar = Calendar.current
                        let tomorrow = calendar.date(byAdding: .day, value: 1, to: calendar.startOfDay(for: Date()))
                        session.pauseListening(until: tomorrow)
                    }
                    if session.pauseUntil != nil {
                        Button("Resume Now") { session.pauseListening(until: nil) }
                    }
                }
            }
        }
    }

    private func queueStatus(_ state: CoworkQueue.State) -> String {
        switch state {
        case .sending: "Sending"
        case .queued: "Queued"
        case .working: "Working"
        case .done: "Delivered"
        case .failed(let reason): "Failed: \(reason)"
        }
    }
}

struct CoworkSettingsPane: View {
    @Bindable var session: CoworkSession
    let store: InstancesStore
    @Environment(AppModel.self) private var model

    private var name: String { VoiceSetup.spokenName(session.instance.isEmpty ? "your instance" : session.instance) }

    var body: some View {
        Group {
            Section {
                Toggle("Enable Co-work", isOn: Binding(get: { session.enabled }, set: { session.setEnabled($0) }))
                Picker("Instance", selection: $session.instance) {
                    if session.instance.isEmpty { Text("First Paired Instance").tag("") }
                    else if !store.instances.contains(where: { $0.name == session.instance }) {
                        Text(VoiceSetup.spokenName(session.instance)).tag(session.instance)
                    }
                    ForEach(store.instances) { Text(VoiceSetup.spokenName($0.name)).tag($0.name) }
                }
                Picker("Language", selection: $session.language) {
                    Text("English").tag(VoiceLanguage.en)
                    Text("Italian").tag(VoiceLanguage.it)
                }
                Picker("Mode", selection: $session.mode) {
                    ForEach(CoworkSession.Mode.allCases, id: \.self) { Text($0.title).tag($0) }
                }
                // What each mode does, in place: "in Manual do I have to hold the key?" (Daniele, 2026-12-14). No.
                Text(session.mode == .auto
                     ? "Say \(name) and speak: the request is sent when you pause."
                     : session.mode == .manual
                     ? "Say \(name) and speak as long as you like, pauses included: the request is sent when you press \(CoworkHotKeys.sendShortcut) or say \"\(name), go\" (\"\(name), vai\")."
                     : "The microphone stays off. Hold \(CoworkHotKeys.holdShortcut), wait for the sound, speak, and let go: what you said is sent, no name needed.")
                    .font(.footnote).foregroundStyle(Color.textSecondary)
                Toggle("Voice Replies", isOn: $session.voiceReplies)
                NotificationPermissionRow(model: model)
            } header: {
                Text("Co-work")
            } footer: {
                Text("While it is on, SHAFT listens on this Mac and sends only what you say to \(VoiceSetup.spokenName(session.instance.isEmpty ? "your instance" : session.instance)) by name, right after a spoken reply, or while you hold the shortcut. Everything else stays on this Mac and is never saved. It pauses whenever another app uses the microphone, a meeting is recorded or the screen is locked.")
                    .font(.footnote).foregroundStyle(Color.textSecondary)
            }
            Section {
                LabeledContent("Toggle Co-work", value: CoworkHotKeys.toggleShortcut)
                LabeledContent("Hold to Talk", value: CoworkHotKeys.holdShortcut)
                LabeledContent("Send Now in Manual Mode", value: CoworkHotKeys.sendShortcut)
                LabeledContent("Clear Manual Request in SHAFT", value: "Esc")
            } header: {
                Text("Shortcuts")
            } footer: {
                Text("Hold to Talk works in both modes and never needs the name: what you say while you hold it is sent when you let go. A short sound and a note at the top of the screen confirm when \(name) hears its name and when your request is sent.")
                    .font(.footnote).foregroundStyle(Color.textSecondary)
            }
        }
        .settingsForm()
        .task { if store.instances.isEmpty { await store.refresh() } }
    }
}

extension EnvironmentValues {
    @Entry var coworkSession: CoworkSession? = nil
}
