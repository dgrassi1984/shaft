import AVFoundation
import os

/// The sound of a conversation on the watch: one engine records and plays, because only then does the system take what
/// it plays out of what it records (echo cancellation). The sound breaks off for many reasons, most of them ordinary;
/// WatchSoundRecovery says what to do, and this opens it again by itself when it can.
@MainActor
final class WatchVoiceAudio {
    enum Event {
        /// It broke off and is being opened again.
        case broke
        case back
        /// It waits for Resume: another app or a call took it, or (with the error's code) it does not stay open.
        case taken, failed(code: Int)
    }

    /// The microphone's sound since the last call: 16 kHz mono PCM16.
    var onSound: ((Data) -> Void)?
    var onEvent: ((Event) -> Void)?
    var onReport: ((WatchSoundReport) -> Void)?

    nonisolated static let micRate = 16_000.0
    private static let speechFormat = AVAudioFormat(standardFormatWithSampleRate: 24_000, channels: 1)!
    private static let log = Logger(subsystem: "SHAFT", category: "conversation")
    private enum Phase { case closed, opening, open, paused }

    private(set) var recovery: WatchSoundRecovery
    private let session = AVAudioSession.sharedInstance()
    private var phase = Phase.closed
    private var engine: AVAudioEngine?
    private var player = AVAudioPlayerNode()
    /// The engine was made with echo cancellation.
    private var cancelsEcho = false
    private var openedAt = ContinuousClock.now
    private var opening: Task<Bool, Never>?
    private var listening: Task<Void, Never>?
    /// When the microphone last gave something.
    private var soundAt: ContinuousClock.Instant?
    private var heardSound = false
    private var silence: Task<Void, Never>?
    private var observers: [any NSObjectProtocol] = []
    private var engineObserver: (any NSObjectProtocol)?
    private var before: (AVAudioSession.Category, AVAudioSession.Mode, AVAudioSession.CategoryOptions)?
    private let synthesizer = AVSpeechSynthesizer()
    /// What waits for the sentence being played to end, and which one it is.
    private var sentenceDone: CheckedContinuation<SentenceEnd, Never>?
    private var sentence = 0
    private var held = false

    private enum SentenceEnd { case played, stopped, broke }

    /// `recovery` is what the conversation before learned about this watch.
    init(recovery: WatchSoundRecovery) { self.recovery = recovery }

    private var running: Bool { phase == .open && engine?.isRunning == true }

    /// Open the sound, or open it again after a pause; false when it stays closed.
    func start() async -> Bool {
        guard phase == .closed || phase == .paused else { return phase == .open }
        if phase == .closed {
            before = (session.category, session.mode, session.categoryOptions)
            observe()
        }
        recovery.again()
        reopen(after: 0)
        // Lost again meanwhile, it may be on its next opening.
        while phase == .opening, let opening { _ = await opening.value }
        return phase == .open
    }

    /// The microphone is off when this returns.
    func stop() {
        phase = .closed
        opening?.cancel()
        opening = nil
        observers.forEach(NotificationCenter.default.removeObserver)
        observers = []
        stopSpeech()
        dropEngine()
        if let (category, mode, options) = before {
            before = nil
            try? session.setActive(false, options: .notifyOthersOnDeactivation)
            try? session.setCategory(category, mode: mode, options: options)
        }
    }

    // MARK: - Losses

    private func observe() {
        let center = NotificationCenter.default
        func on(_ name: Notification.Name, _ act: @escaping @MainActor @Sendable (WatchVoiceAudio, Notification) -> Void) {
            observers.append(center.addObserver(forName: name, object: nil, queue: .main) { [weak self] note in
                nonisolated(unsafe) let note = note
                MainActor.assumeIsolated { if let self { act(self, note) } }
            })
        }
        on(AVAudioSession.mediaServicesWereResetNotification) { audio, _ in audio.lost(.reset) }
        if #available(watchOS 27, *) {
            on(AVAudioSession.didBecomeInactiveNotification) { audio, note in
                // Our own switching off is no interruption.
                let context = note.userInfo?[AVAudioSession.deactivationContextKey] as? AVAudioSession.DeactivationContext
                guard context?.source == .system else { return }
                audio.lost(.interrupted, code: Int(context?.interruptionContext?.reason.rawValue ?? 0))
            }
            on(AVAudioSession.resumptionRecommendationNotification) { audio, note in
                let context = note.userInfo?[AVAudioSession.resumptionContextKey] as? AVAudioSession.ResumptionContext
                if context?.recommendation == .shouldResume { audio.interruptionEnded() }
            }
        } else {
            on(AVAudioSession.interruptionNotification) { audio, note in
                let type = (note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt)
                    .flatMap(AVAudioSession.InterruptionType.init(rawValue:))
                switch type {
                case .began:
                    audio.lost(.interrupted, code: Int(note.userInfo?[AVAudioSessionInterruptionReasonKey] as? UInt ?? 0))
                case .ended:
                    let options = AVAudioSession.InterruptionOptions(
                        rawValue: note.userInfo?[AVAudioSessionInterruptionOptionKey] as? UInt ?? 0)
                    if options.contains(.shouldResume) { audio.interruptionEnded() }
                default: break
                }
            }
        }
    }

    /// The call is over: the conversation goes on without a touch.
    private func interruptionEnded() {
        guard phase == .paused else { return }
        recovery.again()
        phase = .opening
        onEvent?(.broke)
        goOn(after: WatchSoundRecovery.handover)
    }

    private func lost(_ loss: WatchSoundRecovery.Loss, code: Int = 0) {
        // While it is being opened only another app's taking it, or a reset, says something new.
        guard phase == .open || phase == .opening && (loss == .interrupted || loss == .reset) else { return }
        // A silent engine was open only as long as it gave sound, or its looks alone would make it one that stayed open.
        let until = loss == .silent ? soundAt ?? openedAt : .now
        let open = phase == .open ? openedAt.duration(to: until) / .seconds(1) : 0
        let step = recovery.lost(loss, open: open)
        report(loss, code: code, open: open, paused: step == .pause)
        opening?.cancel()
        opening = nil
        silence?.cancel()
        // An engine that only stopped is kept. Turning echo cancellation on stops a new engine a tenth of a second after
        // its start: made anew for each stop, it never stays open (2026-12-25, some eight openings a second and no sound).
        if loss == .stopped { rest() } else { dropEngine() }
        endSentence(.broke)
        switch step {
        case .pause:
            phase = .paused
            if loss == .interrupted {
                onEvent?(.taken)
            } else {
                letGo()
                onEvent?(.failed(code: code))
            }
        case .open(let wait):
            phase = .opening
            onEvent?(.broke)
            goOn(after: wait)
        }
    }

    private func goOn(after wait: TimeInterval) {
        let opened = reopen(after: wait)
        Task { [weak self] in
            if await opened.value, let self, self.phase == .open { self.onEvent?(.back) }
        }
    }

    private func report(_ loss: WatchSoundRecovery.Loss, code: Int, open: TimeInterval, paused: Bool) {
        let report = WatchSoundReport(loss: loss, code: code, openMs: Int(open * 1000), tries: recovery.tries,
                                      echoCancelled: cancelsEcho, rate: Int(session.sampleRate), paused: paused)
        Self.log.notice("""
            sound \(loss.rawValue, privacy: .public), code \(code), open \(report.openMs) ms, try \(report.tries), \
            echo cancelled \(report.echoCancelled), \(report.rate) Hz, paused \(paused)
            """)
        onReport?(report)
    }

    /// The sound is not ours while it waits for Resume.
    private func letGo() {
        dropEngine()
        try? session.setActive(false, options: .notifyOthersOnDeactivation)
    }

    // MARK: - Opening

    /// Until it is open, or WatchSoundRecovery gives up.
    @discardableResult
    private func reopen(after wait: TimeInterval) -> Task<Bool, Never> {
        opening?.cancel()
        phase = .opening
        let task = Task { [weak self] in
            var wait = wait
            while true {
                if wait > 0 { try? await Task.sleep(for: .seconds(wait)) }
                guard let self, !Task.isCancelled, self.phase == .opening else { return false }
                do {
                    try self.open()
                    self.phase = .open
                    self.openedAt = .now
                    self.soundAt = nil
                    self.watchForSilence()
                    return true
                } catch {
                    let code = (error as NSError).code
                    self.dropEngine()
                    let step = self.recovery.lost(.failed)
                    self.report(.failed, code: code, open: 0, paused: step == .pause)
                    switch step {
                    case .open(let next): wait = next
                    case .pause:
                        self.phase = .paused
                        self.letGo()
                        self.onEvent?(.failed(code: code))
                        return false
                    }
                }
            }
        }
        opening = task
        return task
    }

    private func open() throws {
        let cancel = recovery.echoCancelled
        if engine != nil, cancelsEcho != cancel { dropEngine() }
        let mode: AVAudioSession.Mode = cancel ? .voiceChat : .default
        if session.category != .playAndRecord || session.mode != mode {
            try session.setCategory(.playAndRecord, mode: mode, options: [.allowBluetoothHFP])
        }
        try session.setActive(true)
        let engine = try self.engine ?? makeEngine(cancelsEcho: cancel)
        var format = engine.inputNode.outputFormat(forBus: 0)
        guard format.sampleRate > 0, format.channelCount > 0 else { throw CocoaError(.featureUnsupported) }
        if cancel {
            // Both sides must have one rate, or the engine does not start (-10875); left to itself the mixer takes one
            // of its own. The same on every start, as the route may have moved it (VoiceAudioGraph does so too).
            let channels = engine.outputNode.inputFormat(forBus: 0).channelCount
            engine.connect(engine.mainMixerNode, to: engine.outputNode,
                           format: AVAudioFormat(standardFormatWithSampleRate: format.sampleRate,
                                                 channels: channels > 0 ? channels : 1))
            format = engine.inputNode.outputFormat(forBus: 0)            // connecting may have moved it
        }
        guard format.channelCount > 0, let tap = MicrophoneTap(rate: format.sampleRate) else {
            throw CocoaError(.featureUnsupported)
        }
        let sound = tap.sound
        engine.inputNode.removeTap(onBus: 0)
        engine.inputNode.installTap(onBus: 0, bufferSize: AVAudioFrameCount(format.sampleRate / 20), format: format) {
            @Sendable buffer, _ in tap.take(buffer)
        }
        listening?.cancel()
        listening = Task { [weak self] in
            for await data in sound {
                guard !Task.isCancelled else { return }
                self?.heardSound = true
                self?.soundAt = .now
                self?.onSound?(data)
            }
        }
        engine.prepare()
        try engine.start()
    }

    private func makeEngine(cancelsEcho cancel: Bool) throws -> AVAudioEngine {
        let engine = AVAudioEngine()
        self.engine = engine
        cancelsEcho = cancel
        player = AVAudioPlayerNode()
        // Both ends go through it, and only while the engine is stopped.
        if cancel { try engine.inputNode.setVoiceProcessingEnabled(true) }
        engine.attach(player)
        engine.connect(player, to: engine.mainMixerNode, format: Self.speechFormat)
        // This engine's changes only, and from before its first start. Told on a queue of the engine's own, which must
        // not wait for what is done about it.
        engineObserver = NotificationCenter.default.addObserver(forName: .AVAudioEngineConfigurationChange,
                                                                object: engine, queue: nil) { @Sendable [weak self] _ in
            Task { @MainActor in
                // One that runs on has followed the change; one that only says so is caught by its silence.
                guard let self, self.engine?.isRunning == false else { return }
                self.lost(.stopped)
            }
        }
        return engine
    }

    /// An engine may say it runs and give nothing: two looks in a row without a sound, and it is opened again.
    private func watchForSilence() {
        silence?.cancel()
        heardSound = false
        silence = Task { [weak self] in
            var quiet = 0
            while true {
                do { try await Task.sleep(for: .seconds(1.5)) } catch { return }
                guard let self, self.phase == .open else { return }
                quiet = self.heardSound ? 0 : quiet + 1
                self.heardSound = false
                if quiet >= 2 { self.lost(.silent); return }
            }
        }
    }

    /// Nothing is recorded or played; the engine stays, to start again.
    private func rest() {
        listening?.cancel()
        listening = nil
        engine?.inputNode.removeTap(onBus: 0)
        player.stop()
        engine?.stop()
    }

    private func dropEngine() {
        silence?.cancel()
        silence = nil
        if let engineObserver { NotificationCenter.default.removeObserver(engineObserver) }
        engineObserver = nil
        guard let engine else { return }
        listening?.cancel()
        listening = nil
        engine.inputNode.removeTap(onBus: 0)
        if player.engine != nil { player.stop() }
        engine.stop()
        self.engine = nil
    }

    // MARK: - Speech

    /// Play one sentence in the server voice to its end; false when it could not be.
    func play(_ clip: Data, speed: Double) async -> Bool {
        let file = FileManager.default.temporaryDirectory.appending(path: "voice-\(UUID().uuidString).m4a")
        defer { try? FileManager.default.removeItem(at: file) }
        guard (try? clip.write(to: file)) != nil, let audio = try? AVAudioFile(forReading: file), audio.length > 0,
              let buffer = AVAudioPCMBuffer(pcmFormat: audio.processingFormat, frameCapacity: AVAudioFrameCount(audio.length)),
              (try? audio.read(into: buffer)) != nil else { return false }
        let collector = SpeechCollector(to: Self.speechFormat)
        collector.add(buffer)
        return await play(collector.finish(), speed: speed)
    }

    /// Say one sentence in a voice of the watch's own; false when it could not be.
    func say(_ text: String, voice: AVSpeechSynthesisVoice?, speed: Double) async -> Bool {
        let utterance = AVSpeechUtterance(text, spokenBy: voice)
        utterance.rate = VoiceSpeed.utteranceRate(speed)
        let collector = SpeechCollector(to: Self.speechFormat)
        let (ended, end) = AsyncStream.makeStream(of: Void.self)
        synthesizer.write(utterance) { @Sendable buffer in
            guard let pcm = buffer as? AVAudioPCMBuffer, pcm.frameLength > 0 else { end.finish(); return }
            collector.add(pcm)
            end.yield()
        }
        // A synthesizer that goes quiet never says it ended.
        func stall() -> Task<Void, Never> {
            Task {
                do { try await Task.sleep(for: .seconds(8)) } catch { return }
                end.finish()
            }
        }
        var quiet = stall()
        for await _ in ended {
            quiet.cancel()
            quiet = stall()
        }
        quiet.cancel()
        return await play(collector.finish(), speed: 1)
    }

    private func play(_ samples: [Float], speed: Double) async -> Bool {
        let samples = TimeStretch.stretch(samples, speed: speed, rate: Self.speechFormat.sampleRate)
        guard !samples.isEmpty,
              let buffer = AVAudioPCMBuffer(pcmFormat: Self.speechFormat, frameCapacity: AVAudioFrameCount(samples.count)),
              let out = buffer.floatChannelData?[0] else { return false }
        for index in samples.indices { out[index] = samples[index] }
        buffer.frameLength = AVAudioFrameCount(samples.count)
        // A sentence the sound broke off in is said again from its start, once it is back: as often as it comes back.
        while true {
            while phase == .opening, let opening { _ = await opening.value }
            guard !Task.isCancelled, running else { return false }
            switch await playOnce(buffer) {
            case .played: return true
            case .stopped: return false
            case .broke: continue
            }
        }
    }

    private func playOnce(_ buffer: AVAudioPCMBuffer) async -> SentenceEnd {
        endSentence(.stopped)
        sentence += 1
        let id = sentence
        player.scheduleBuffer(buffer, completionCallbackType: .dataPlayedBack) { @Sendable [weak self] _ in
            Task { @MainActor in
                guard let self, self.sentence == id else { return }
                // An engine that stops gives back what it had not played too, perhaps before it says that it stopped.
                if self.running { self.endSentence(.played) } else { self.lost(.stopped) }
            }
        }
        if !held { player.play() }
        return await withCheckedContinuation { sentenceDone = $0 }
    }

    private func endSentence(_ end: SentenceEnd) {
        sentence += 1                                // a late callback of this one says nothing
        let done = sentenceDone
        sentenceDone = nil
        done?.resume(returning: end)
    }

    /// Keep the speech where it is, or go on from there.
    func hold(_ on: Bool) {
        held = on
        guard running else { return }
        if on { player.pause() } else { player.play() }
    }

    func stopSpeech() {
        held = false
        synthesizer.stopSpeaking(at: .immediate)
        if engine != nil { player.stop() }
        endSentence(.stopped)
    }
}

/// The microphone's buffers, on the audio thread, as 16 kHz PCM16.
private final class MicrophoneTap: @unchecked Sendable {
    let sound: AsyncStream<Data>
    private let out: AsyncStream<Data>.Continuation
    private let converter: PCMStreamConverter

    init?(rate: Double) {
        guard let mono = AVAudioFormat(standardFormatWithSampleRate: rate, channels: 1),
              let to = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: WatchVoiceAudio.micRate, channels: 1,
                                     interleaved: true),
              let converter = PCMStreamConverter(from: mono, to: to) else { return nil }
        self.converter = converter
        (sound, out) = AsyncStream.makeStream(of: Data.self)
    }

    deinit { out.finish() }

    func take(_ buffer: AVAudioPCMBuffer) {
        // Voice processing may hand over more channels than one; the first is the voice.
        guard buffer.frameLength > 0, let first = buffer.floatChannelData?[0],
              let mono = AVAudioPCMBuffer(pcmFormat: converter.from, frameCapacity: buffer.frameLength),
              let copy = mono.floatChannelData?[0] else { return }
        for index in 0..<Int(buffer.frameLength) { copy[index] = first[index * buffer.stride] }
        mono.frameLength = buffer.frameLength
        guard let pcm = converter.convert(mono), let samples = pcm.int16ChannelData?[0] else { return }
        out.yield(Data(bytes: samples, count: Int(pcm.frameLength) * 2))
    }
}

/// One sentence's sound, gathered in the player's format. The synthesizer calls from its own thread.
private final class SpeechCollector: @unchecked Sendable {
    private let lock = NSLock()
    private let to: AVAudioFormat
    private var converter: PCMStreamConverter?
    private var samples: [Float] = []

    init(to: AVAudioFormat) { self.to = to }

    func add(_ buffer: AVAudioPCMBuffer) {
        lock.withLock {
            if converter == nil { converter = PCMStreamConverter(from: buffer.format, to: to) }
            append(converter?.convert(buffer))
        }
    }

    func finish() -> [Float] {
        lock.withLock {
            append(converter?.flush())
            converter = nil
            return samples
        }
    }

    private func append(_ buffer: AVAudioPCMBuffer?) {
        guard let buffer, let data = buffer.floatChannelData?[0] else { return }
        samples.append(contentsOf: UnsafeBufferPointer(start: data, count: Int(buffer.frameLength)))
    }
}
