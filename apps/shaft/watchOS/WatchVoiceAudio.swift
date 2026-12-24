import AVFoundation

/// The sound of a conversation on the watch: one engine records and plays, because only then does the system take what
/// it plays out of what it records (echo cancellation).
@MainActor
final class WatchVoiceAudio {
    /// The microphone's sound since the last call: 16 kHz mono PCM16.
    var onSound: ((Data) -> Void)?
    /// The sound broke off: another app or a call took it, or the route changed.
    var onLost: ((_ interrupted: Bool) -> Void)?

    nonisolated static let micRate = 16_000.0
    private static let speechFormat = AVAudioFormat(standardFormatWithSampleRate: 24_000, channels: 1)!
    private let session = AVAudioSession.sharedInstance()
    private var engine: AVAudioEngine?
    private let player = AVAudioPlayerNode()
    private var listening: Task<Void, Never>?
    private var observers: [Task<Void, Never>] = []
    private var before: (AVAudioSession.Category, AVAudioSession.Mode, AVAudioSession.CategoryOptions)?
    private let synthesizer = AVSpeechSynthesizer()
    /// What waits for the sentence being played to end, and which one it is.
    private var sentenceDone: CheckedContinuation<Bool, Never>?
    private var sentence = 0
    private var held = false

    var running: Bool { engine?.isRunning == true }

    func start() async throws {
        guard engine == nil else { return }
        before = (session.category, session.mode, session.categoryOptions)
        do {
            try session.setCategory(.playAndRecord, mode: .voiceChat, options: [.allowBluetoothHFP])
            try session.setActive(true)
            try startEngine()
        } catch {
            stop()
            throw error
        }
        observers = [
            Task { [weak self] in
                for await note in NotificationCenter.default.notifications(named: AVAudioSession.interruptionNotification)
                    .map({ $0.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt }) {
                    guard let self else { return }
                    if note == AVAudioSession.InterruptionType.began.rawValue { self.lost(interrupted: true) }
                }
            },
            Task { [weak self] in
                for await _ in NotificationCenter.default.notifications(named: .AVAudioEngineConfigurationChange).map({ _ in () }) {
                    guard let self else { return }
                    // The engine stops itself on a new route: begin again on it.
                    guard self.engine != nil, !self.running else { continue }
                    self.stopEngine()
                    do {
                        try self.startEngine()
                        self.lost(interrupted: false)
                    } catch {
                        self.lost(interrupted: true)
                    }
                }
            },
        ]
    }

    private func lost(interrupted: Bool) {
        endSentence(false)
        onLost?(interrupted)
    }

    private func startEngine() throws {
        let engine = AVAudioEngine()
        self.engine = engine
        // Both ends go through it, and only while the engine is stopped.
        try engine.inputNode.setVoiceProcessingEnabled(true)
        engine.attach(player)
        engine.connect(player, to: engine.mainMixerNode, format: Self.speechFormat)
        let format = engine.inputNode.outputFormat(forBus: 0)
        guard format.sampleRate > 0, format.channelCount > 0, let tap = MicrophoneTap(rate: format.sampleRate) else {
            throw CocoaError(.featureUnsupported)
        }
        let sound = tap.sound
        engine.inputNode.installTap(onBus: 0, bufferSize: AVAudioFrameCount(format.sampleRate / 20), format: format) {
            @Sendable buffer, _ in tap.take(buffer)
        }
        listening = Task { [weak self] in
            for await data in sound {
                guard !Task.isCancelled else { return }
                self?.onSound?(data)
            }
        }
        engine.prepare()
        try engine.start()
    }

    private func stopEngine() {
        listening?.cancel()
        listening = nil
        guard let engine else { return }
        engine.inputNode.removeTap(onBus: 0)
        player.stop()
        engine.stop()
        engine.detach(player)
        self.engine = nil
    }

    /// The microphone is off when this returns.
    func stop() {
        observers.forEach { $0.cancel() }
        observers = []
        stopSpeech()
        stopEngine()
        if let (category, mode, options) = before {
            before = nil
            try? session.setActive(false, options: .notifyOthersOnDeactivation)
            try? session.setCategory(category, mode: mode, options: options)
        }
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
        guard !samples.isEmpty, !Task.isCancelled, running,
              let buffer = AVAudioPCMBuffer(pcmFormat: Self.speechFormat, frameCapacity: AVAudioFrameCount(samples.count)),
              let out = buffer.floatChannelData?[0] else { return false }
        for index in samples.indices { out[index] = samples[index] }
        buffer.frameLength = AVAudioFrameCount(samples.count)
        endSentence(false)
        sentence += 1
        let id = sentence
        player.scheduleBuffer(buffer, completionCallbackType: .dataPlayedBack) { @Sendable [weak self] _ in
            Task { @MainActor in if self?.sentence == id { self?.endSentence(true) } }
        }
        if !held { player.play() }
        return await withCheckedContinuation { sentenceDone = $0 }
    }

    private func endSentence(_ played: Bool) {
        let done = sentenceDone
        sentenceDone = nil
        done?.resume(returning: played)
    }

    /// Keep the speech where it is, or go on from there.
    func hold(_ on: Bool) {
        held = on
        guard running else { return }
        if on { player.pause() } else { player.play() }
    }

    func stopSpeech() {
        held = false
        sentence += 1
        synthesizer.stopSpeaking(at: .immediate)
        if engine != nil { player.stop() }
        endSentence(false)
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
