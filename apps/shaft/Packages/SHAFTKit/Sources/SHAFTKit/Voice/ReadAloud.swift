import AVFoundation
import Foundation
import NaturalLanguage
import Observation

public enum ReadAloudLanguage {
    public static func detect(_ text: String) -> VoiceLanguage? {
        guard !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return nil }
        let recognizer = NLLanguageRecognizer()
        recognizer.languageConstraints = [.english, .italian]
        recognizer.processString(text)
        switch recognizer.dominantLanguage {
        case .english: return .en
        case .italian: return .it
        default: return nil
        }
    }
}

/// One batch in order, with one completion after every utterance finishes or is cancelled. `onProgress` comes when
/// speech starts and again as each word is spoken: the player's sign that the reading is really going on.
@MainActor
public protocol ReadAloudSynth: AnyObject {
    /// How fast the next reading goes (§17), 1 normal: in a voice of this device and in one of the server's alike.
    var speed: Double { get set }
    func speak(_ utterances: [String], voice: AVSpeechSynthesisVoice?,
               onProgress: @escaping @MainActor () -> Void,
               onFinish: @escaping @MainActor () -> Void)
    /// The same in a voice of the server's, with `voice` for what it cannot say (nil: that stays unsaid).
    func speak(_ utterances: [String], server: ServerSpeech, voice: AVSpeechSynthesisVoice?,
               onProgress: @escaping @MainActor () -> Void,
               onFinish: @escaping @MainActor () -> Void)
    /// Play a WAV. Progress gives its duration once playback starts. Completion is false on playback failure.
    func play(_ audio: Data, onProgress: @escaping @MainActor (TimeInterval) -> Void,
              onFinish: @escaping @MainActor (Bool) -> Void)
    func stop()
}

@MainActor
public final class SystemReadAloudSynth: NSObject, ReadAloudSynth, AVSpeechSynthesizerDelegate {
    /// A callback already queued when its player stops still carries that clip's identity.
    private final class ClipDelegate: NSObject, AVAudioPlayerDelegate {
        let id = UUID()
        let complete: @MainActor @Sendable (UUID, Bool) -> Void

        init(complete: @escaping @MainActor @Sendable (UUID, Bool) -> Void) {
            self.complete = complete
        }

        nonisolated func audioPlayerDidFinishPlaying(_ player: AVAudioPlayer, successfully flag: Bool) {
            Task { @MainActor [id, complete] in complete(id, flag) }
        }

        nonisolated func audioPlayerDecodeErrorDidOccur(_ player: AVAudioPlayer, error: (any Error)?) {
            audioPlayerDidFinishPlaying(player, successfully: false)
        }
    }

    private var synthesizer = AVSpeechSynthesizer()
    private var pending: [AVSpeechUtterance] = []
    public var speed: Double = VoiceSpeed.normal
    /// A reading in a voice of the server's: what plays it, and how many utterances it has left.
    private var output: EngineSpeechOutput?
    private var graph: VoiceAudioGraph?
    private var left = 0
    /// The server could not speak part of the last reading.
    public private(set) var serverFailed = false
    private var onProgress: (@MainActor () -> Void)?
    private var onFinish: (@MainActor () -> Void)?
    private var clip: AVAudioPlayer?
    private var clipDelegate: ClipDelegate?
    private var onClipFinish: (@MainActor (Bool) -> Void)?
    #if os(macOS)
    private var coworkPlayback = false
    private var readingAloud = false
    private var coworkAdmission: Task<Void, Never>?
    public var coworkPlaybackGate: (@MainActor () async -> Bool)?
    public var onCoworkUtterance: (@MainActor (CoworkPlaybackEvent) -> Void)?
    private var nextCoworkUtteranceID = 0
    private var coworkDeviceUtterances: [ObjectIdentifier: Int] = [:]
    private var coworkServerUtterances: Set<Int> = []

    private func coworkUtteranceID() -> Int {
        nextCoworkUtteranceID += 1
        return nextCoworkUtteranceID
    }
    public private(set) var coworkSpoke = false
    public private(set) var coworkCompleted = false

    public func resetCoworkResult() {
        coworkSpoke = false
        coworkCompleted = false
    }

    public convenience init(coworkPlayback: Bool) {
        self.init()
        self.coworkPlayback = coworkPlayback
    }
    #endif
    #if os(iOS)
    private var ownsSession = false
    private var teardown: UUID?
    /// The audio session is switched on and off here, never on the main thread: `setActive` can block for a while
    /// (the system logs it as a hang risk). One serial queue keeps the order: a reading's switch-off always lands
    /// before the next reading's switch-on, so a late switch-off can't cut the next reading short.
    private static let sessionQueue = DispatchQueue(label: "shaft.read-aloud.audio-session")
    /// The reading whose session is being switched on: a stop meanwhile changes it, and that reading never starts.
    private var starting: UUID?
    #endif

    public override init() {
        super.init()
        synthesizer.delegate = self
        #if os(iOS)
        NotificationCenter.default.addObserver(self, selector: #selector(interrupted(_:)),
                                               name: AVAudioSession.interruptionNotification, object: nil)
        NotificationCenter.default.addObserver(self, selector: #selector(servicesRestarted(_:)),
                                               name: AVAudioSession.mediaServicesWereResetNotification, object: nil)
        #endif
    }

    #if os(iOS)
    isolated deinit {
        NotificationCenter.default.removeObserver(self)
        if ownsSession {
            synthesizer.stopSpeaking(at: .immediate)
            clip?.stop()
            Self.deactivateSession { IOSAudioUse.shared.release(.readAloud) }
        }
    }

    @objc private nonisolated func interrupted(_ notification: Notification) {
        guard let raw = notification.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt,
              AVAudioSession.InterruptionType(rawValue: raw) == .began else { return }
        Task { @MainActor [weak self] in
            guard let self else { return }
            if self.clip != nil {                    // cut short by a call or an alarm: a failure only if never heard
                self.finish(clipSucceeded: self.starting == nil)
            } else if !self.pending.isEmpty || self.output != nil {
                self.stop()
            }
        }
    }

    /// The system restarted its audio services: what was read is cut short as by a call.
    @objc private nonisolated func servicesRestarted(_ notification: Notification) {
        Task { @MainActor [weak self] in
            guard let self else { return }
            // Let go of first: a call on what died with the services may never return, and this is the main thread.
            let wasReading = !pending.isEmpty || output != nil, hadClip = clip != nil
            let output = output, graph = graph
            self.output = nil
            self.graph = nil
            clip = nil
            DispatchQueue.global(qos: .utility).async {      // not the session's queue: the next reading needs it
                output?.stopAll()
                graph?.stop()
            }
            synthesizer = AVSpeechSynthesizer()
            synthesizer.delegate = self
            if hadClip { finish(clipSucceeded: starting == nil) } else if wasReading { stop() }
        }
    }
    #endif

    public func speak(_ utterances: [String], voice: AVSpeechSynthesisVoice?,
                      onProgress: @escaping @MainActor () -> Void,
                      onFinish: @escaping @MainActor () -> Void) {
        stop()
        #if os(macOS)
        resetCoworkResult()
        #endif
        self.onProgress = onProgress
        self.onFinish = onFinish
        guard !utterances.isEmpty else { finish(); return }
        let batch = utterances.map { text in
            let utterance = AVSpeechUtterance(text, spokenBy: voice)
            utterance.rate = VoiceSpeed.utteranceRate(speed)
            return utterance
        }
        pending = batch
        start()
    }

    public func play(_ audio: Data, onProgress: @escaping @MainActor (TimeInterval) -> Void,
                     onFinish: @escaping @MainActor (Bool) -> Void) {
        stop()
        onClipFinish = onFinish
        guard let player = try? AVAudioPlayer(data: audio, fileTypeHint: "com.microsoft.waveform-audio") else {
            finish(clipSucceeded: false)
            return
        }
        let delegate = ClipDelegate { [weak self] id, succeeded in
            guard let self, self.clipDelegate?.id == id else { return }
            self.finish(clipSucceeded: succeeded)
        }
        clip = player
        clipDelegate = delegate
        player.delegate = delegate
        let duration = player.duration
        self.onProgress = { onProgress(duration) }
        start()
    }

    public func speak(_ utterances: [String], server: ServerSpeech, voice: AVSpeechSynthesisVoice?,
                      onProgress: @escaping @MainActor () -> Void,
                      onFinish: @escaping @MainActor () -> Void) {
        stop()
        #if os(macOS)
        resetCoworkResult()
        #endif
        self.onProgress = onProgress
        self.onFinish = onFinish
        guard !utterances.isEmpty else { finish(); return }
        let graph = VoiceAudioGraph(playbackOnly: true)
        graph.speechRate = speed                       // the stand-in plays through the same graph: no utterance rate there
        // With no voice of this device to stand in, longer still: an engine not used for a while takes a while to load.
        let output = EngineSpeechOutput(graph: graph, server: server, standIn: voice,
                                        patience: voice == nil ? 45 : ServerSpeech.patience)
        output.onServerFailure = { [weak self, weak output] in
            Task { @MainActor in if let self, self.output === output { self.serverFailed = true } }
        }
        serverFailed = false
        self.graph = graph
        self.output = output
        left = utterances.count
        self.texts = utterances
        output.onPlayed = { [weak self, weak output] in
            Task { @MainActor in if let self, self.output === output { self.onProgress?() } }
        }
        #if os(macOS)
        if coworkPlayback, coworkPlaybackGate != nil {
            do { try graph.start() } catch { finish(); return }
            output.hold(true)
            output.onFirstBuffer = { [weak self, weak output] in
                Task { @MainActor in
                    guard let self, let output, self.output === output else { return }
                    self.admitCoworkPlayback { output.hold(false) }
                }
            }
        }
        #endif
        start()
    }

    /// The texts a reading in a server voice starts with, once the audio session is ready.
    private var texts: [String] = []

    private func begin() {
        if let clip {
            guard clip.play() else { finish(clipSucceeded: false); return }
            onProgress?()
            return
        }
        guard let output else {
            #if os(macOS)
            if coworkPlayback, coworkPlaybackGate != nil {
                admitCoworkPlayback { [weak self] in self?.speakPending() }
                return
            }
            #endif
            speakPending()
            return
        }
        for (index, text) in texts.enumerated() {
            #if os(macOS)
            let id = coworkPlayback ? coworkUtteranceID() : index
            let onStart: @Sendable (Int) -> Void = { [weak self, weak output] id in
                let at = VoiceClock.now()
                DispatchQueue.main.async { [weak self, weak output] in
                    guard let self, let output, self.output === output, self.coworkPlayback else { return }
                    self.coworkServerUtterances.insert(id)
                    self.onCoworkUtterance?(.started(id: id, text: text, at: at))
                }
            }
            #else
            let id = index
            let onStart: @Sendable (Int) -> Void = { _ in }
            #endif
            output.speak(id: id, text: text, onStart: onStart, onFinish: { [weak self, weak output] id in
                #if os(macOS)
                let at = VoiceClock.now()
                #endif
                DispatchQueue.main.async { [weak self, weak output] in
                    guard let self, let output, self.output === output else { return }
                    #if os(macOS)
                    if self.coworkServerUtterances.remove(id) != nil {
                        self.onCoworkUtterance?(.finished(id: id, at: at))
                    }
                    #endif
                    self.left -= 1
                    if self.left == 0 {
                        #if os(macOS)
                        self.coworkCompleted = !self.serverFailed && output.hasPlayedBuffer
                        #endif
                        self.finish()
                    }
                }
            })
        }
    }

    private func speakPending() {
        for utterance in pending { synthesizer.speak(utterance) }
    }

    #if os(macOS)
    private func admitCoworkPlayback(_ play: @escaping @MainActor () -> Void) {
        guard let gate = coworkPlaybackGate else { return }
        coworkAdmission = Task { [weak self] in
            let allowed = await gate()
            guard !Task.isCancelled, let self else { return }
            self.coworkAdmission = nil
            if allowed { play() } else { self.finish() }
        }
    }
    #endif

    private func start() {
        #if os(iOS)
        guard ownsSession || IOSAudioUse.shared.claim(.readAloud) else { finish(clipSucceeded: false); return }
        ownsSession = true
        teardown = nil
        let reading = UUID()
        starting = reading
        Self.sessionQueue.async {
            let ready: Bool
            do {
                let session = AVAudioSession.sharedInstance()
                try session.setCategory(.playback, mode: .spokenAudio, options: [.duckOthers])
                try session.setActive(true)
                ready = true
            } catch {
                ready = false
            }
            Task { @MainActor in self.sessionReady(ready, for: reading) }
        }
        #else
        #if os(macOS)
        if !coworkPlayback {
            IOSAudioUse.shared.beginReadingAloud()
            readingAloud = true
        }
        #endif
        begin()
        #endif
    }

    #if os(iOS)
    private func sessionReady(_ ready: Bool, for reading: UUID) {
        guard starting == reading else { return }
        starting = nil
        guard ready else { finish(clipSucceeded: false); return }
        begin()
    }

    private func deactivateSession() {
        guard ownsSession, teardown == nil else { return }
        let token = UUID()
        teardown = token
        Self.deactivateSession {
            guard self.teardown == token else { return }
            self.teardown = nil
            self.ownsSession = false
            IOSAudioUse.shared.release(.readAloud)
        }
    }

    private static func deactivateSession(then complete: @escaping @MainActor @Sendable () -> Void) {
        sessionQueue.async {
            try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
            Task { @MainActor in complete() }
        }
    }
    #endif

    public func stop() {
        synthesizer.stopSpeaking(at: .immediate)
        finish()
    }

    public nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer,
                                             didStart utterance: AVSpeechUtterance) {
        let id = ObjectIdentifier(utterance)
        #if os(macOS)
        let at = VoiceClock.now()
        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            if self.coworkPlayback, let utterance = self.pending.first(where: { ObjectIdentifier($0) == id }) {
                let speechID = self.coworkUtteranceID()
                self.coworkDeviceUtterances[id] = speechID
                self.onCoworkUtterance?(.started(id: speechID, text: utterance.speechString, at: at))
            }
            self.progressed(id)
        }
        #else
        Task { @MainActor [weak self] in self?.progressed(id) }
        #endif
    }

    public nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer,
                                             willSpeakRangeOfSpeechString characterRange: NSRange,
                                             utterance: AVSpeechUtterance) {
        let id = ObjectIdentifier(utterance)
        Task { @MainActor [weak self] in self?.progressed(id) }
    }

    private func progressed(_ id: ObjectIdentifier) {
        guard pending.contains(where: { ObjectIdentifier($0) == id }) else { return }
        #if os(macOS)
        if coworkPlayback { coworkSpoke = true }
        #endif
        onProgress?()
    }

    public nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer,
                                             didFinish utterance: AVSpeechUtterance) {
        let id = ObjectIdentifier(utterance)
        #if os(macOS)
        let at = VoiceClock.now()
        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            if let speechID = self.coworkDeviceUtterances.removeValue(forKey: id) {
                self.onCoworkUtterance?(.finished(id: speechID, at: at))
            }
            self.completed(id, spoken: true)
        }
        #else
        Task { @MainActor [weak self] in self?.completed(id, spoken: true) }
        #endif
    }

    public nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer,
                                             didCancel utterance: AVSpeechUtterance) {
        let id = ObjectIdentifier(utterance)
        #if os(macOS)
        DispatchQueue.main.async { [weak self] in self?.completed(id, spoken: false) }
        #else
        Task { @MainActor [weak self] in self?.completed(id, spoken: false) }
        #endif
    }

    private func completed(_ id: ObjectIdentifier, spoken: Bool) {
        guard let index = pending.firstIndex(where: { ObjectIdentifier($0) == id }) else { return }
        #if os(macOS)
        coworkDeviceUtterances.removeValue(forKey: id)
        if coworkPlayback, spoken { coworkSpoke = true }
        #endif
        pending.remove(at: index)
        guard pending.isEmpty else { return }
        #if os(macOS)
        coworkCompleted = spoken
        #endif
        finish()
    }

    private func finish(clipSucceeded: Bool = true) {
        pending.removeAll()
        texts.removeAll()
        clip?.delegate = nil
        clip?.stop()
        clip = nil
        clipDelegate = nil
        #if os(macOS)
        coworkDeviceUtterances.removeAll()
        coworkServerUtterances.removeAll()
        if coworkPlayback, output?.hasPlayedBuffer == true { coworkSpoke = true }
        #endif
        output?.stopAll()
        output = nil
        if let graph {           // stopping an engine can block
            self.graph = nil
            #if os(iOS)
            Self.sessionQueue.async { graph.stop() }
            #else
            DispatchQueue.global(qos: .userInitiated).async { graph.stop() }
            #endif
        }
        onProgress = nil
        #if os(macOS)
        coworkAdmission?.cancel()
        coworkAdmission = nil
        if readingAloud {
            readingAloud = false
            IOSAudioUse.shared.endReadingAloud()
        }
        #endif
        #if os(iOS)
        starting = nil
        deactivateSession()
        #endif
        let completion = onFinish
        let clipCompletion = onClipFinish
        onFinish = nil
        onClipFinish = nil
        completion?()
        clipCompletion?(clipSucceeded)
    }
}

@MainActor
@Observable
public final class ReadAloudPlayer {
    public static let shared = ReadAloudPlayer()
    public private(set) var playing: String?
    private let synth: any ReadAloudSynth
    /// A reading with no sign of speech (no start, no spoken word) for this long is over: the ■ goes back to ▶. Speech
    /// that can't play (no audio device, a refused audio queue) may start and then never finish; the button must not
    /// say a message is being read when nothing is heard.
    private let stallTimeout: TimeInterval
    private let wait: @MainActor (TimeInterval) async throws -> Void
    /// `stallTimeout` for this reading.
    @ObservationIgnored private var stall: TimeInterval
    @ObservationIgnored private var watchdog: Task<Void, Never>?
    private var generation = 0

    public init(synth: any ReadAloudSynth = SystemReadAloudSynth(), stallTimeout: TimeInterval = 5,
                wait: @escaping @MainActor (TimeInterval) async throws -> Void = { try await Task.sleep(for: .seconds($0)) }) {
        self.synth = synth
        self.stallTimeout = stallTimeout
        self.wait = wait
        stall = stallTimeout
    }

    public func toggle(id: String, audio: Data, onFailure: @escaping @MainActor () -> Void = {}) {
        let wasPlaying = playing == id
        stop()
        guard !wasPlaying else { return }
        let mine = generation
        playing = id
        stall = stallTimeout
        armWatchdog(for: mine, onStall: onFailure)
        synth.play(audio, onProgress: { [weak self] duration in
            guard let self, self.generation == mine, self.playing == id else { return }
            self.stall = duration + self.stallTimeout
            self.armWatchdog(for: mine, onStall: onFailure)
        }, onFinish: { [weak self] succeeded in
            guard let self, self.generation == mine, self.playing == id else { return }
            self.watchdog?.cancel()
            self.watchdog = nil
            self.playing = nil
            if !succeeded { onFailure() }
        })
    }

    /// Read `markdown` in `language` with the voice `voiceIdentifier`, its closest installed stand-in,
    /// or the system voice for `language`. The caller passes the instance's voice mode settings so messages
    /// are read in the same voice, and the `client` a voice of the server's is asked through.
    public func toggle(id: String, markdown: String, voiceIdentifier: String?, language: VoiceLanguage,
                       speed: Double = VoiceSpeed.normal, client: APIClient? = nil) {
        let wasPlaying = playing == id
        stop()
        guard !wasPlaying else { return }
        var chunker = SpeechChunker(language: language)
        var prefix = SpokenDeliveryPrefix()
        let utterances = chunker.feed(prefix.feed(markdown, final: true)) + chunker.finish()
        read(id: id, utterances: utterances, voiceIdentifier: voiceIdentifier, language: language, speed: speed, client: client)
    }

    /// The caller already chunked the streamed markdown.
    public func readSentence(id: String, text: String, voiceIdentifier: String?, language: VoiceLanguage,
                             speed: Double, client: APIClient) {
        stop()
        read(id: id, utterances: [text], voiceIdentifier: voiceIdentifier, language: language, speed: speed, client: client)
    }

    private func read(id: String, utterances: [String], voiceIdentifier: String?, language: VoiceLanguage,
                      speed: Double, client: APIClient?) {
        guard !utterances.isEmpty else { return }
        synth.speed = VoiceSpeed.clamped(speed)
        let installed = voiceIdentifier.flatMap { AVSpeechSynthesisVoice(identifier: $0) }
        let mine = generation
        playing = id
        let server = ServerSpeech(client: client, voice: voiceIdentifier)
        stall = server == nil ? stallTimeout : stallTimeout * 4      // the player gives up on the server by itself
        armWatchdog(for: mine)
        if let server {
            Task { [weak self] in
                let standIn = await VoiceStandIn.best(language)
                guard let self, self.generation == mine else { return }
                self.speak(utterances, server: server, voice: standIn, mine: mine)
            }
        } else if let voiceIdentifier, installed == nil, VoiceStandIn.locale(of: voiceIdentifier) != nil {
            Task { [weak self] in
                let candidate = await VoiceStandIn.resolve(identifier: voiceIdentifier)
                guard let self, self.generation == mine else { return }
                let standIn = candidate.flatMap { AVSpeechSynthesisVoice(identifier: $0.identifier) }
                self.speak(utterances, voice: standIn ?? AVSpeechSynthesisVoice(language: language.bcp47), mine: mine)
            }
        } else {
            speak(utterances, voice: installed ?? AVSpeechSynthesisVoice(language: language.bcp47), mine: mine)
        }
    }

    private func speak(_ utterances: [String], server: ServerSpeech? = nil, voice: AVSpeechSynthesisVoice?, mine: Int) {
        let onProgress: @MainActor () -> Void = { [weak self] in
            guard let self, self.generation == mine else { return }
            self.armWatchdog(for: mine)
        }
        let onFinish: @MainActor () -> Void = { [weak self] in
            guard let self, self.generation == mine else { return }
            self.watchdog?.cancel()
            self.watchdog = nil
            self.playing = nil
        }
        if let server {
            synth.speak(utterances, server: server, voice: voice, onProgress: onProgress, onFinish: onFinish)
        } else {
            synth.speak(utterances, voice: voice, onProgress: onProgress, onFinish: onFinish)
        }
    }

    /// (Re)start the stall countdown for `mine`: playback must make progress or finish before it expires.
    private func armWatchdog(for mine: Int, onStall: (@MainActor () -> Void)? = nil) {
        watchdog?.cancel()
        watchdog = Task { [weak self, stall, wait] in
            do { try await wait(stall) } catch { return }
            guard !Task.isCancelled, let self, self.generation == mine else { return }
            self.stop()
            onStall?()
        }
    }

    public func stop() {
        generation += 1
        watchdog?.cancel()
        watchdog = nil
        playing = nil
        synth.stop()
    }
}
