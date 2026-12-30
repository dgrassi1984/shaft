import AppKit
import Observation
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
            Button(session.enabled ? "Turn Off Co-work   \(session.shortcuts.toggleDisplay)"
                                   : "Turn On Co-work   \(session.shortcuts.toggleDisplay)") { session.toggle() }
            Text(session.status)
            if !queue.isEmpty {
                Menu("Queue") {
                    ForEach(queue) { request in
                        let words = request.text.split(whereSeparator: \.isWhitespace).prefix(7).joined(separator: " ")
                        Text("\(words) · \(queueStatus(request.state))")
                    }
                }
            }
            if session.unsentStorageError {
                Text("Could not save unsent requests.")
            }
            if !session.notSent.isEmpty {
                Menu("Not sent") {
                    ForEach(session.notSent) { item in
                        let words = item.text.split(whereSeparator: \.isWhitespace).prefix(7).joined(separator: " ")
                        Menu("\(words) · \(item.started.formatted(date: .abbreviated, time: .shortened))") {
                            Button("Send") { session.retry(item) }
                                .disabled(!session.canRetry(item))
                            Button("Discard") { session.discard(item) }
                        }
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
    @State private var recorder = CoworkShortcutRecorder()
    @State private var downloading = false
    @State private var downloadError: String?
    @Environment(\.openURL) private var openURL

    private var name: String { VoiceSetup.spokenName(session.instance.isEmpty ? "your instance" : session.instance) }

    var body: some View {
        Group {
            Section {
                Toggle("Enable Co-work", isOn: Binding(get: { session.enabled }, set: { session.setEnabled($0) }))
                if session.enabled {
                    Text(session.status).font(.footnote)
                        .foregroundStyle(session.startError == nil ? Color.textSecondary : Color.danger)
                    if let problem = session.startError {
                        if session.state != .paused(.error(problem.message)) {
                            Text(problem.message).font(.footnote).foregroundStyle(Color.danger)
                        }
                        startFix(problem)
                    }
                }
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
                     ? "Say \(name) and speak as long as you like, pauses included: the request is sent when you press \(session.shortcuts.sendDisplay) or say \"\(name), go\" (\"\(name), vai\")."
                     : "The microphone opens when you press \(session.shortcuts.holdDisplay). Wait for the sound, then speak. Hold it and let go to send, or tap it once to start and again to send. No name needed.")
                    .font(.footnote).foregroundStyle(Color.textSecondary)
                Toggle("Voice Replies", isOn: $session.voiceReplies)
                Toggle("Waiting sound", isOn: $session.waitingSound)
                Text("Play a soft tick while waiting for the first sound of a reply.")
                    .font(.footnote).foregroundStyle(Color.textSecondary)
                NotificationPermissionRow(model: model)
            } header: {
                Text("Co-work")
            } footer: {
                Text("While it is on, SHAFT listens on this Mac and sends only what you say to \(VoiceSetup.spokenName(session.instance.isEmpty ? "your instance" : session.instance)) by name, right after a spoken reply, or while you hold the shortcut. Everything else stays on this Mac and is never saved. It pauses when other processes use the microphone (except Siri, Voice Control and Sound Recognition services), a meeting is recorded or the screen is locked.")
                    .font(.footnote).foregroundStyle(Color.textSecondary)
            }
            Section {
                ForEach(CoworkShortcutAction.allCases) { action in
                    VStack(alignment: .leading, spacing: Design.Space.s4) {
                        LabeledContent(action.title) {
                            CoworkShortcutRecorderButton(
                                label: session.shortcuts.displayString(for: action),
                                isRecording: session.shortcuts.recordingAction == action
                            ) {
                                recorder.toggle(action, shortcuts: session.shortcuts)
                            }
                        }
                        if action == .hold, !session.enabled {
                            Text("Works while Co-work is on.").font(.footnote).foregroundStyle(Color.textSecondary)
                        }
                        if let message = recorder.validationErrors[action] ?? session.shortcuts.registrationErrors[action] {
                            Text(message)
                                .font(.footnote)
                                .foregroundStyle(Color.danger)
                        }
                    }
                }
                LabeledContent("Cancel While Talking") {
                    HStack(spacing: Design.Space.s8) {
                        Text("Fixed")
                            .font(.footnote)
                            .foregroundStyle(Color.textSecondary)
                        Text("Esc")
                            .font(.callout.monospacedDigit())
                            .foregroundStyle(Color.textSecondary)
                    }
                }
                LabeledContent("Clear Manual Request in SHAFT") {
                    HStack(spacing: Design.Space.s8) {
                        Text("Fixed")
                            .font(.footnote)
                            .foregroundStyle(Color.textSecondary)
                        Text("Esc")
                            .font(.callout.monospacedDigit())
                            .foregroundStyle(Color.textSecondary)
                    }
                }
                Button("Restore Defaults") {
                    recorder.stop(shortcuts: session.shortcuts)
                    recorder.validationErrors.removeAll()
                    session.shortcuts.restoreDefaults()
                }
                .disabled(session.shortcuts.isDefault)
            } header: {
                Text("Shortcuts")
            } footer: {
                Text("Click a shortcut to change it; press Esc to cancel. The Talk shortcut works in every mode. Hold it and let go to send, or tap it once to start and again to send. No name needed. Press Esc while it listens to cancel without sending. A short sound and a note at the top of the screen confirm when \(name) hears its name and when your request is sent.")
                    .font(.footnote).foregroundStyle(Color.textSecondary)
            }
        }
        .settingsForm()
        .onAppear { session.shortcuts.checkSymbolicHotKeys() }
        .onChange(of: session.language) { _, _ in downloadError = nil }
        .task { if store.instances.isEmpty { await store.refresh() } }
        .onDisappear { recorder.stop(shortcuts: session.shortcuts) }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didResignActiveNotification)) { _ in
            recorder.stop(shortcuts: session.shortcuts)
        }
    }

    @ViewBuilder
    private func startFix(_ problem: VoiceStartProblem) -> some View {
        switch problem.fix {
        case .openSettings(let settings):
            Button("Open Settings") { if let url = settings.url { openURL(url) } }
            Button("Try again") { session.prepareDictation() }
        case .downloadModel(let language):
            let download = VoiceModelDownload.shared
            if download.language == language, let fraction = download.fraction {
                ProgressView("Downloading the \(VoiceLabels.language(language)) speech model…", value: fraction)
            } else {
                Button("Download \(VoiceLabels.language(language)) speech model") {
                    downloading = true
                    downloadError = nil
                    Task {
                        do {
                            try await VoiceSetup.downloadModel(language)
                            // Only while the missing model is still what stops it: a start of its own may have come first.
                            if session.startError?.fix == .downloadModel(language), !session.canCancelTalk {
                                session.prepareDictation()
                            }
                        } catch {
                            if session.language == language { downloadError = error.localizedDescription }
                        }
                        downloading = false
                    }
                }
                .disabled(downloading || download.language != nil)
            }
            if let downloadError { Text(downloadError).font(.footnote).foregroundStyle(Color.warning) }
        case nil:
            Button("Try again") { session.prepareDictation() }
        }
    }
}

private struct CoworkShortcutRecorderButton: View {
    let label: String
    let isRecording: Bool
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Text(isRecording ? "Type shortcut…" : label)
                .font(.callout.monospacedDigit())
                .foregroundStyle(isRecording ? Color.brand : Color.textPrimary)
                .padding(.horizontal, Design.Space.s12)
                .padding(.vertical, Design.Space.s4)
                .background(Color.elevated, in: RoundedRectangle(cornerRadius: Design.Radius.pill, style: .continuous))
                .overlay(
                    RoundedRectangle(cornerRadius: Design.Radius.pill, style: .continuous)
                        .strokeBorder(isRecording ? Color.brand : Color.hairline)
                )
        }
        .buttonStyle(.plain)
        .accessibilityLabel(isRecording ? "Type shortcut" : label)
        .accessibilityHint(isRecording ? "Press the new shortcut, or Escape to cancel." : "Click to change shortcut.")
    }
}

@MainActor @Observable
private final class CoworkShortcutRecorder {
    var validationErrors: [CoworkShortcutAction: String] = [:]
    @ObservationIgnored nonisolated(unsafe) private var monitor: Any?

    deinit {
        if let monitor { NSEvent.removeMonitor(monitor) }
    }

    func toggle(_ action: CoworkShortcutAction, shortcuts: CoworkShortcuts) {
        if shortcuts.recordingAction == action {
            stop(shortcuts: shortcuts)
            return
        }
        if let previous = shortcuts.recordingAction {
            validationErrors.removeValue(forKey: previous)
        }
        validationErrors.removeValue(forKey: action)
        shortcuts.recordingAction = action
        guard monitor == nil else { return }
        monitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self, weak shortcuts] event in
            nonisolated(unsafe) let keyEvent = event
            let taken = MainActor.assumeIsolated { () -> Bool in
                guard let self, let shortcuts else { return false }
                return self.handle(keyEvent, shortcuts: shortcuts)
            }
            return taken ? nil : event
        }
    }

    func stop(shortcuts: CoworkShortcuts) {
        if let action = shortcuts.recordingAction {
            validationErrors.removeValue(forKey: action)
        }
        shortcuts.recordingAction = nil
        if let monitor {
            NSEvent.removeMonitor(monitor)
            self.monitor = nil
        }
    }

    private func handle(_ event: NSEvent, shortcuts: CoworkShortcuts) -> Bool {
        guard let action = shortcuts.recordingAction else { return false }
        if event.isARepeat { return true }
        let keyCode = UInt32(event.keyCode)
        let modifiers = Self.carbonModifiers(from: event.modifierFlags)
        if keyCode == CoworkShortcut.escapeKeyCode && modifiers == 0 {
            stop(shortcuts: shortcuts)
            return true
        }
        let candidate = CoworkShortcut(keyCode: keyCode, modifiers: modifiers)
        if let error = shortcuts.update(candidate, for: action) {
            validationErrors[action] = error.message
            return true
        }
        validationErrors.removeValue(forKey: action)
        stop(shortcuts: shortcuts)
        return true
    }

    private static func carbonModifiers(from flags: NSEvent.ModifierFlags) -> UInt32 {
        var mask: UInt32 = 0
        if flags.contains(.control) { mask |= CoworkShortcut.control }
        if flags.contains(.option) { mask |= CoworkShortcut.option }
        if flags.contains(.shift) { mask |= CoworkShortcut.shift }
        if flags.contains(.command) { mask |= CoworkShortcut.command }
        return mask
    }
}

extension EnvironmentValues {
    @Entry var coworkSession: CoworkSession? = nil
}
