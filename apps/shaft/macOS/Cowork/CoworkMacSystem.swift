import AppKit
import AVFoundation
import CoreGraphics
import Observation
import SHAFTKit
import UserNotifications

@MainActor
final class CoworkMacSystem: NSObject, CoworkSystem, NSSoundDelegate {
    private lazy var synth = SystemReadAloudSynth(coworkPlayback: true)
    private lazy var player = ReadAloudPlayer(synth: synth, stallTimeout: 30)
    var onUtterance: (@MainActor (CoworkPlaybackEvent) -> Void)? {
        get { synth.onCoworkUtterance }
        set { synth.onCoworkUtterance = newValue }
    }
    private var reading = UUID()
    nonisolated static let notificationPrefix = "cowork-"
    private let requests = UNUserNotificationCenter.current()
    private let isRecording: () -> Bool
    private let microphoneUsers = BackgroundReading { MeetingCallDetector.otherMicrophoneUser() }
    /// Another app took the microphone or let it go.
    var onMicrophoneUser: (@MainActor () -> Void)? {
        get { microphoneUsers.onChange }
        set { microphoneUsers.onChange = newValue }
    }
    private var waitingTick: NSSound?
    private var cue: NSSound?
    private var cueFinished: (@MainActor () -> Void)?

    init(isRecording: @escaping () -> Bool) { self.isRecording = isRecording }

    var recordingMeeting: Bool { isRecording() }
    var microphoneUser: String? {
        #if DEBUG
        // A dev run fed recorded files never opens the microphone: another app using it (the operator's own SHAFT
        // in Co-work, his dictation) does not concern it.
        if ProcessInfo.processInfo.environment["SHAFT_DEV_VOICE_FILES"]?.isEmpty == false { return nil }
        #endif
        return microphoneUsers.value(at: VoiceClock.now())
    }

    func microphoneUserNow() -> String? {
        #if DEBUG
        if ProcessInfo.processInfo.environment["SHAFT_DEV_VOICE_FILES"]?.isEmpty == false { return nil }   // as above
        #endif
        return microphoneUsers.now(at: VoiceClock.now())
    }

    var screenLocked: Bool {
        #if DEBUG
        if ProcessInfo.processInfo.environment["SHAFT_DEV_VOICE_FILES"]?.isEmpty == false { return false }   // as above
        #endif
        let session = CGSessionCopyCurrentDictionary() as? [String: Any]
        return session?["CGSSessionScreenIsLocked"] as? Bool == true
    }

    func prepareDictation(language: VoiceLanguage) async throws {
        try await VoiceSetup.prepareDictation(language: language)
    }

    func refuse(_ message: String) {
        stopWaitingTick()
        NSLog("SHAFT Co-work: Talk key refused: %@", message)
        refusals.append(message)
        guard !silent else { return }
        hud.showRefusal(message)
        if let sound = NSSound(named: "Basso")?.copy() as? NSSound {
            sound.volume = 0.6
            ackSound = sound
            sound.play()
        }
    }

    private(set) var refusals: [String] = []

    func makeDictation(language: VoiceLanguage, mayPrompt: Bool,
                       onAudio: (@Sendable (AVAudioPCMBuffer) -> Void)?) async throws -> (any TranscriptSource, VoiceAudioGraph) {
        try await VoiceSetup.makeDictation(language: language, onAudio: onAudio, mayPrompt: mayPrompt)
    }

    private lazy var hud = CoworkHUD()
    private var ackSound: NSSound?

    func acknowledge(_ cue: CoworkCue, instance: String, text: String) {
        stopWaitingTick()
        if !silent, let sound = NSSound(named: cue == .heard ? "Pop" : "Bottle")?.copy() as? NSSound {
            sound.volume = 0.6
            ackSound = sound                    // kept until it has played
            sound.play()
        }
        cues.append(cue)
        if !silent { hud.show(cue, instance: instance, text: text) }   // a silent dev run shows nothing on screen
    }

    func endListening() {
        cues.append(.ended)
        hud.hideNow()
    }

    /// The confirmations given so far (a dev run's driver reads them: `cowork state`).
    private(set) var cues: [CoworkCue] = []
    /// The replies it began to say, by id (a silent dev run says nothing, but the driver sees that it would have).
    private(set) var spoken: [String] = []
    /// The sentences a silent dev run would have said as they were written.
    private(set) var sentences: [String] = []

    func playWaitingTick(at now: TimeInterval) -> Bool {
        guard !silent else {
            cues.append(.waiting)
            return true
        }
        guard ackSound?.isPlaying != true, cue?.isPlaying != true else { return false }
        if waitingTick == nil { waitingTick = GeneratedVoiceSounds.waitingTickWAV().flatMap { NSSound(data: $0) } }
        guard let waitingTick else { return false }
        waitingTick.volume = 0.12
        guard waitingTick.play() else { return false }
        cues.append(.waiting)
        return true
    }

    func stopWaitingTick() {
        if waitingTick?.isPlaying == true { waitingTick?.stop() }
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

    func speak(id: String, body: String, voice: String?, speed: Double, language: VoiceLanguage, client: APIClient,
               waitToPlay: @escaping @MainActor () async -> Bool, onFinish: @escaping @MainActor (Bool) -> Void) {
        spoken.append(id)
        let token = UUID()
        reading = token
        guard !silent else { onFinish(false); return }
        synth.coworkPlaybackGate = waitToPlay
        synth.resetCoworkResult()
        player.toggle(id: id, markdown: body, voiceIdentifier: voice, language: language, speed: speed, client: client)
        if player.playing == nil { onFinish(false); return }
        withObservationTracking {
            _ = player.playing
        } onChange: { [weak self] in
            Task { @MainActor in
                guard let self, self.reading == token else { return }
                onFinish(self.synth.coworkSpoke)
            }
        }
    }

    func speakSentence(id: String, body: String, voice: String?, speed: Double, language: VoiceLanguage,
                       client: APIClient, waitToPlay: @escaping @MainActor () async -> Bool,
                       onFinish: @escaping @MainActor (Bool, Bool) -> Void) {
        spoken.append(id)
        let token = UUID()
        reading = token
        guard !silent else {                     // a dev run: all but the sound, so its driver sees the whole way
            Task {
                let admitted = await waitToPlay()
                guard reading == token else { return }
                if admitted { sentences.append(body) }
                onFinish(admitted, admitted)
            }
            return
        }
        synth.coworkPlaybackGate = waitToPlay
        synth.resetCoworkResult()
        player.readSentence(id: id, text: body, voiceIdentifier: voice, language: language, speed: speed, client: client)
        if player.playing == nil { onFinish(false, false); return }
        withObservationTracking {
            _ = player.playing
        } onChange: { [weak self] in
            Task { @MainActor in
                guard let self, self.reading == token else { return }
                onFinish(self.synth.coworkSpoke, self.synth.coworkCompleted)
            }
        }
    }

    var sentenceWasHeard: Bool { synth.coworkSpoke }

    func followReply(client: APIClient, target: ChatTarget) -> AsyncThrowingStream<ChatStreamEvent, Error> {
        client.followReply(target.instance, cid: target.cid)
    }

    func stopOutput() {
        reading = UUID()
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

    func notifyUnsent() {
        let content = UNMutableNotificationContent()
        content.title = "Co-work"
        content.body = "You have unsent requests in the Co-work menu."
        requests.add(UNNotificationRequest(identifier: "unsent-cowork", content: content, trigger: nil),
                     withCompletionHandler: nil)
    }

    private var silent: Bool {
        #if DEBUG
        ProcessInfo.processInfo.environment["SHAFT_DEV_VOICE_SILENT"] == "1"
        #else
        false
        #endif
    }
}
