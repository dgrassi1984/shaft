import AppKit
import CoreGraphics
import Observation
import SHAFTKit
import UserNotifications

@MainActor
final class CoworkMacSystem: NSObject, CoworkSystem, NSSoundDelegate {
    private lazy var synth = SystemReadAloudSynth(coworkPlayback: true)
    private lazy var player = ReadAloudPlayer(synth: synth, stallTimeout: 30)
    nonisolated static let notificationPrefix = "cowork-"
    private let requests = UNUserNotificationCenter.current()
    private let isRecording: () -> Bool
    private var cue: NSSound?
    private var cueFinished: (@MainActor () -> Void)?

    init(isRecording: @escaping () -> Bool) { self.isRecording = isRecording }

    var recordingMeeting: Bool { isRecording() }
    var microphoneUser: String? { MeetingCallDetector.otherMicrophoneUser() }

    var screenLocked: Bool {
        let session = CGSessionCopyCurrentDictionary() as? [String: Any]
        return session?["CGSSessionScreenIsLocked"] as? Bool == true
    }

    func makeDictation(language: VoiceLanguage) async throws -> (any TranscriptSource, VoiceAudioGraph) {
        try await VoiceSetup.makeDictation(language: language)
    }

    func playDone(onFinish: @escaping @MainActor () -> Void) {
        guard !silent, let sound = NSSound(named: "Tink")?.copy() as? NSSound else { onFinish(); return }
        cue = sound
        cueFinished = onFinish
        sound.delegate = self
        if !sound.play() { finishCue(ObjectIdentifier(sound)) }
    }

    nonisolated func sound(_ sound: NSSound, didFinishPlaying finishedPlaying: Bool) {
        let id = ObjectIdentifier(sound)
        Task { @MainActor [weak self] in self?.finishCue(id) }
    }

    private func finishCue(_ id: ObjectIdentifier) {
        guard let cue, ObjectIdentifier(cue) == id else { return }
        let finish = cueFinished
        cue.delegate = nil
        self.cue = nil
        cueFinished = nil
        finish?()
    }

    func speak(id: String, body: String, voice: String?, language: VoiceLanguage, client: APIClient,
               waitToPlay: @escaping @MainActor () async -> Bool, onFinish: @escaping @MainActor (Bool) -> Void) {
        guard !silent else { onFinish(false); return }
        synth.coworkPlaybackGate = waitToPlay
        player.toggle(id: id, markdown: body, voiceIdentifier: voice, language: language, client: client)
        if player.playing == nil { onFinish(false); return }
        withObservationTracking {
            _ = player.playing
        } onChange: { [weak self] in
            Task { @MainActor in onFinish(self?.synth.coworkSpoke == true) }
        }
    }

    func stopOutput() {
        cue?.delegate = nil
        cue?.stop()
        cue = nil
        cueFinished = nil
        player.stop()
    }

    func notify(id: String, target: ChatTarget, line: String) {
        let content = UNMutableNotificationContent()
        content.title = VoiceSetup.spokenName(target.instance)
        content.body = line
        content.userInfo["instance"] = target.instance
        if let cid = target.cid { content.userInfo["cid"] = cid }
        let request = UNNotificationRequest(identifier: Self.notificationPrefix + id,
                                            content: content, trigger: nil)
        requests.add(request, withCompletionHandler: nil)
    }

    private var silent: Bool {
        #if DEBUG
        ProcessInfo.processInfo.environment["SHAFT_DEV_VOICE_SILENT"] == "1"
        #else
        false
        #endif
    }
}
