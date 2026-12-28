import AVFoundation
import Foundation
import Speech

// Hearing: the on-device transcriber fed from the microphone (MicTranscriber), or from recorded
// files played into it at real time (FileTranscriber, the Debug test hook). Both go through the same pipeline, so a
// test run hears exactly as a live one does, minus the microphone.

/// One SpeechAnalyzer with a SpeechTranscriber for a language, fed PCM buffers of any format as they come. Results,
/// volatile and final, go to `onResult` with the VoiceClock time they arrived. Delivery ends before
/// `finish` or `stop` returns.
final class TranscriberPipeline: @unchecked Sendable {
    let analyzerFormat: AVAudioFormat
    private let analyzer: SpeechAnalyzer
    private let input: AsyncStream<AnalyzerInput>.Continuation
    private let onAudio: (@Sendable (AVAudioPCMBuffer) -> Void)?
    private let manner: MannerListener
    private let lock = NSLock()
    private var converter: PCMStreamConverter?
    private var resultsTask: Task<Void, Never>?
    private var finishing = false
    private var stopped = false
    /// When the first audio fed began, on VoiceClock: the zero of the results' audio ranges.
    private var audioStart: TimeInterval?
    private var meter = VoiceActivityMeter()
    private let bodySounds = BodySoundListener()
    /// Seconds of audio given to the analyzer so far: its results count time so.
    private var fed: TimeInterval = 0

    private init(analyzer: SpeechAnalyzer, analyzerFormat: AVAudioFormat,
                 input: AsyncStream<AnalyzerInput>.Continuation, manner: MannerListener,
                 onAudio: (@Sendable (AVAudioPCMBuffer) -> Void)? = nil) {
        self.analyzer = analyzer
        self.analyzerFormat = analyzerFormat
        self.input = input
        self.manner = manner
        self.onAudio = onAudio
    }

    /// Start hearing in `language`. Throws, naming the language, when its model is not installed: the model is a
    /// system download the operator starts, never this code.
    static func start(language: VoiceLanguage, manner: MannerListener, onFailure: @escaping @Sendable (String) -> Void,
                      onAudio: (@Sendable (AVAudioPCMBuffer) -> Void)? = nil,
                      onResult: @escaping @Sendable (TranscriptEvent) -> Void) async throws -> TranscriberPipeline {
        guard SpeechTranscriber.isAvailable else { throw VoiceAudioError.transcriberUnavailable }
        guard await isInstalled(language) else { throw VoiceAudioError.transcriberModelMissing(language) }
        // Fast results: measured on generated speech (M2), the first volatile result came 0.6 s after the speech
        // began with them and 3.5 s without (after a 2.8 s sentence had ended), too late for barge-in.
        let transcriber = SpeechTranscriber(locale: Locale(identifier: language.localeIdentifier),
                                            transcriptionOptions: [],
                                            reportingOptions: [.volatileResults, .fastResults],
                                            attributeOptions: [.audioTimeRange, .transcriptionConfidence])
        guard let format = await SpeechAnalyzer.bestAvailableAudioFormat(compatibleWith: [transcriber]) else {
            throw VoiceAudioError.noAnalyzerFormat
        }
        let analyzer = SpeechAnalyzer(modules: [transcriber])
        let (stream, continuation) = AsyncStream<AnalyzerInput>.makeStream()
        let pipeline = TranscriberPipeline(analyzer: analyzer, analyzerFormat: format, input: continuation,
                                           manner: manner, onAudio: onAudio)
        try await analyzer.prepareToAnalyze(in: format)
        try await analyzer.start(inputSequence: stream)
        pipeline.resultsTask = Task { [weak pipeline] in
            do {
                for try await result in transcriber.results {
                    let text = String(result.text.characters)
                    // An empty result says nothing was heard; passing it on would read as the operator talking.
                    if text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { continue }
                    guard let pipeline, !pipeline.isStopped else { return }
                    let event = TranscriptEvent(text: text, isFinal: result.isFinal, at: VoiceClock.now(),
                                                audio: pipeline.audio(of: result.range),
                                                words: result.isFinal ? pipeline.words(of: result.text) : [],
                                                confidence: result.isFinal
                                                    ? result.text.runs.compactMap(\.transcriptionConfidence).max() : nil)
                    pipeline.lock.withLock {
                        if !pipeline.stopped { onResult(event) }
                    }
                }
                pipeline?.reportFailure("Speech recognition ended.", onFailure)
            } catch {
                pipeline?.reportFailure(error.localizedDescription, onFailure)
            }
        }
        return pipeline
    }

    /// Whether `language`'s transcriber model is installed on this device.
    static func isInstalled(_ language: VoiceLanguage) async -> Bool {
        let wanted = Locale(identifier: language.localeIdentifier).identifier(.bcp47).lowercased()
        return await SpeechTranscriber.installedLocales.contains { $0.identifier(.bcp47).lowercased() == wanted }
    }

    private var isStopped: Bool { lock.withLock { stopped } }

    private func reportFailure(_ message: String, _ onFailure: @Sendable (String) -> Void) {
        lock.withLock {
            if !Task.isCancelled && !stopped && !finishing { onFailure(message) }
        }
    }

    /// The pieces of a final result with when each was said; none unless all say it.
    private func words(of text: AttributedString) -> [TranscriptEvent.Word] {
        let words = text.runs.map { run in
            run.audioTimeRange.flatMap { audio(of: $0) }.map {
                TranscriptEvent.Word(text: String(text[run.range].characters), said: $0)
            }
        }
        return words.contains(nil) ? [] : words.compactMap { $0 }
    }

    private func audio(of range: CMTimeRange) -> ClosedRange<TimeInterval>? {
        guard let zero = lock.withLock({ audioStart }), range.start.isNumeric, range.end.isNumeric,
              range.start <= range.end else { return nil }
        return (zero + range.start.seconds)...(zero + range.end.seconds)
    }

    /// Feed one buffer of audio, in any PCM format (converted to the analyzer's). Call from one thread at a time.
    ///
    /// The analyzer decides when a result is final; nothing here asks it to finalize early. Asking it to (M2: after
    /// 0.5 s of quiet) dropped words when you paused mid-sentence — "Wait, what about…" came back as ". what
    /// about…" (M3, the Mac app and VoiceAudioTests). A final that comes late is VoiceTurn's to handle.
    func feed(_ buffer: AVAudioPCMBuffer) {
        var heard: (AVAudioPCMBuffer, TimeInterval)?
        var place: (at: TimeInterval, zero: TimeInterval)?
        let tap: (@Sendable (AVAudioPCMBuffer) -> Void)? = lock.withLock {
            guard !stopped, !finishing else { return nil }
            if audioStart == nil {
                audioStart = VoiceClock.now() - Double(buffer.frameLength) / buffer.format.sampleRate
            }
            if converter == nil || converter?.from != buffer.format {
                converter = PCMStreamConverter(from: buffer.format, to: analyzerFormat)
            }
            if let converted = converter?.convert(buffer) {
                let now = VoiceClock.now()
                meter.hear(converted, endingAt: now)
                heard = (converted, now)
                place = audioStart.map { (fed, $0) }
                fed += Double(converted.frameLength) / converted.format.sampleRate
                input.yield(AnalyzerInput(buffer: converted))
            }
            return onAudio
        }
        if let heard { manner.hear(heard.0, endingAt: heard.1) }    // after the transcriber has it: it never waits for this
        if let heard, let place { bodySounds.hear(heard.0, at: place.at, zero: place.zero) }
        tap?(buffer)
    }

    var voicedUntil: TimeInterval? { lock.withLock { meter.voicedUntil } }
    var recentLevel: Float { lock.withLock { meter.recentLevel } }
    func sounds(after time: TimeInterval) -> [HeardSound] { bodySounds.sounds(after: time) }

    /// End the input and drain the final results. Cancel analysis and result delivery if the drain takes 3 seconds.
    func finish() async {
        let began = lock.withLock {
            guard !stopped, !finishing else { return false }
            finishing = true
            if let tail = converter?.flush() { input.yield(AnalyzerInput(buffer: tail)) }
            input.finish()
            return true
        }
        guard began else { return }
        bodySounds.stop()

        let watchdog = Task {
            try? await Task.sleep(for: .seconds(3))
            if !Task.isCancelled { await self.stop() }
        }
        try? await analyzer.finalizeAndFinishThroughEndOfInput()
        await resultsTask?.value
        watchdog.cancel()
        lock.withLock { stopped = true }
    }

    /// Stop hearing now: input ends, the analysis is cancelled, and no result is delivered after this returns.
    func stop() async {
        let task: Task<Void, Never>? = lock.withLock {
            if stopped { return nil }
            stopped = true
            return resultsTask
        }
        guard let task else { return }
        bodySounds.stop()
        input.finish()
        task.cancel()
        await analyzer.cancelAndFinishNow()
    }
}

/// The microphone, through the graph's voice-processing input (echo cancellation), into the on-device transcriber.
/// Needs the microphone permission (VoicePermissions); a silent graph refuses it.
public final class MicTranscriber: RecoverableTranscriptSource, @unchecked Sendable {
    private let graph: VoiceAudioGraph
    private let onAudio: (@Sendable (AVAudioPCMBuffer) -> Void)?
    private let listener = MannerListener()
    private let lock = NSLock()
    private var pipeline: TranscriberPipeline?
    /// Tells `listener` which microphone it hears, while it measures.
    private var inputWatch: Task<Void, Never>?
    /// A stop or finish can invalidate a start that is still preparing the transcriber.
    private var turn = 0

    public convenience init(graph: VoiceAudioGraph) {
        self.init(graph: graph, onAudio: nil)
    }

    public init(graph: VoiceAudioGraph, onAudio: (@Sendable (AVAudioPCMBuffer) -> Void)?) {
        self.graph = graph
        self.onAudio = onAudio
    }

    public func start(language: VoiceLanguage, onResult: @escaping @Sendable (TranscriptEvent) -> Void) async throws {
        try await start(language: language, onFailure: { _ in }, onResult: onResult)
    }

    public func start(language: VoiceLanguage, onFailure: @escaping @Sendable (String) -> Void,
                      onResult: @escaping @Sendable (TranscriptEvent) -> Void) async throws {
        await stop()
        let mine: Int = lock.withLock {
            turn += 1
            return turn
        }
        if graph.silent { throw VoiceAudioError.silentGraphHasNoMicrophone }
        let pipeline = try await TranscriberPipeline.start(language: language, manner: listener, onFailure: onFailure,
                                                           onAudio: onAudio, onResult: onResult)
        let opened: Bool
        do {
            // Under the lock, so a stop either comes first (and the microphone is never opened) or finds the
            // pipeline to close. Through the graph, which installs the tap again in the input's new format after a
            // route or configuration change (AirPods in or out): a tap installed here directly would stop hearing then.
            opened = try lock.withLock {
                guard turn == mine else { return false }
                try graph.installMicrophoneTap { pipeline.feed($0) }
                self.pipeline = pipeline
                inputWatch = Task.detached(priority: .utility) { [listener] in
                    while !Task.isCancelled {
                        listener.lookAtInput()
                        try? await Task.sleep(for: .seconds(1))
                    }
                }
                return true
            }
        } catch {
            await pipeline.stop()
            throw error
        }
        if !opened {
            await pipeline.stop()
            throw CancellationError()
        }
    }

    public func stop() async {
        await removeMicrophone()?.stop()
    }

    public func finish() async {
        await removeMicrophone()?.finish()
    }

    public var voicedUntil: TimeInterval? { lock.withLock { pipeline }?.voicedUntil }
    public var recentLevel: Float? { lock.withLock { pipeline }?.recentLevel }
    public func sounds(after time: TimeInterval) -> [HeardSound] { lock.withLock { pipeline }?.sounds(after: time) ?? [] }
    public func measureManner(_ on: Bool) { listener.enable(on) }
    public func manner(of turn: SaidTurn) -> SpokenManner? {
        listener.lookAtInput()          // changed since the last look: this turn's loudness is not to be compared
        return listener.manner(of: turn)
    }

    private func removeMicrophone() -> TranscriberPipeline? {
        lock.withLock {
            turn += 1
            inputWatch?.cancel()
            inputWatch = nil
            defer { pipeline = nil }
            if pipeline != nil { graph.removeMicrophoneTap() }
            return pipeline
        }
    }
}

/// The Debug test hook (plan §6): recorded audio files played into the same transcriber pipeline at real time from
/// `start`, each at its own offset, with silence between and after them until `stop` — as a microphone would hear
/// them. A whole voice turn, and a barge-in at a chosen moment, runs with no microphone and nothing played aloud.
public final class FileTranscriber: RecoverableTranscriptSource, @unchecked Sendable {
    /// Audio is fed in pieces this long, each when its time has come.
    public static let chunkSeconds: TimeInterval = 0.1

    private let clips: [(url: URL, at: TimeInterval)]
    private let onAudio: (@Sendable (AVAudioPCMBuffer) -> Void)?
    private let listener = MannerListener()
    private let lock = NSLock()
    private var pipeline: TranscriberPipeline?
    private var feeder: Task<Void, Never>?
    private var zero: TimeInterval?

    public convenience init(_ clips: [(URL, at: TimeInterval)]) {
        self.init(clips, onAudio: nil)
    }

    public init(_ clips: [(URL, at: TimeInterval)], onAudio: (@Sendable (AVAudioPCMBuffer) -> Void)?) {
        self.clips = clips.map { (url: $0.0, at: $0.at) }
        self.onAudio = onAudio
    }

    /// The VoiceClock time of the timeline's zero (when `start` began feeding): a clip at offset `at` begins being
    /// heard at `timelineStart + at`. Nil before `start`.
    public var timelineStart: TimeInterval? { lock.withLock { zero } }

    public func start(language: VoiceLanguage, onResult: @escaping @Sendable (TranscriptEvent) -> Void) async throws {
        try await start(language: language, onFailure: { _ in }, onResult: onResult)
    }

    public func start(language: VoiceLanguage, onFailure: @escaping @Sendable (String) -> Void,
                      onResult: @escaping @Sendable (TranscriptEvent) -> Void) async throws {
        await stop()
        let pipeline = try await TranscriberPipeline.start(language: language, manner: listener, onFailure: onFailure,
                                                           onAudio: onAudio, onResult: onResult)
        let rate = pipeline.analyzerFormat.sampleRate
        let placed: [(start: Int, samples: [Float])]
        do {
            placed = try clips.map { (start: Int(($0.at * rate).rounded()), samples: try Self.readMono($0.url, rate: rate)) }
        } catch {
            await pipeline.stop()
            throw error
        }
        guard let chunkFormat = AVAudioFormat(standardFormatWithSampleRate: rate, channels: 1) else {
            await pipeline.stop()
            throw VoiceAudioError.noAnalyzerFormat
        }
        let chunkFrames = Int((Self.chunkSeconds * rate).rounded())
        let started = VoiceClock.now()
        let clock = ContinuousClock()
        let origin = clock.now
        let feeder = Task.detached {
            var index = 0
            while !Task.isCancelled {
                // A microphone hands over a piece once it has been heard: wait for the end of this piece's time.
                let due = origin + .seconds(Double(index + 1) * Self.chunkSeconds)
                try? await Task.sleep(until: due, clock: clock)
                if Task.isCancelled { return }
                guard let buffer = AVAudioPCMBuffer(pcmFormat: chunkFormat,
                                                    frameCapacity: AVAudioFrameCount(chunkFrames)),
                      let channel = buffer.floatChannelData?[0] else { return }
                buffer.frameLength = AVAudioFrameCount(chunkFrames)
                let first = index * chunkFrames
                for frame in 0..<chunkFrames { channel[frame] = 0 }
                for clip in placed {
                    let lower = max(first, clip.start)
                    let upper = min(first + chunkFrames, clip.start + clip.samples.count)
                    if lower >= upper { continue }
                    for position in lower..<upper {
                        channel[position - first] += clip.samples[position - clip.start]
                    }
                }
                pipeline.feed(buffer)
                index += 1
            }
        }
        lock.withLock {
            self.pipeline = pipeline
            self.feeder = feeder
            self.zero = started
        }
    }

    public func stop() async {
        let (running, feeding) = detachFeeder()
        await feeding?.value
        await running?.stop()
    }

    public func finish() async {
        let (running, _) = detachFeeder()
        await running?.finish()
    }

    public var voicedUntil: TimeInterval? { lock.withLock { pipeline }?.voicedUntil }
    public func sounds(after time: TimeInterval) -> [HeardSound] { lock.withLock { pipeline }?.sounds(after: time) ?? [] }
    public func measureManner(_ on: Bool) { listener.enable(on) }
    public func manner(of turn: SaidTurn) -> SpokenManner? { listener.manner(of: turn) }

    private func detachFeeder() -> (TranscriberPipeline?, Task<Void, Never>?) {
        lock.withLock {
            defer {
                pipeline = nil
                feeder = nil
            }
            feeder?.cancel()
            return (pipeline, feeder)
        }
    }

    /// A whole audio file as mono float samples at `rate`.
    static func readMono(_ url: URL, rate: Double) throws -> [Float] {
        let file: AVAudioFile
        do {
            file = try AVAudioFile(forReading: url)
        } catch {
            throw VoiceAudioError.unreadableAudio(url.path)
        }
        let source = file.processingFormat
        guard let whole = AVAudioPCMBuffer(pcmFormat: source, frameCapacity: AVAudioFrameCount(file.length)),
              (try? file.read(into: whole)) != nil,
              let target = AVAudioFormat(standardFormatWithSampleRate: rate, channels: 1),
              let converter = PCMStreamConverter(from: source, to: target) else {
            throw VoiceAudioError.unreadableAudio(url.path)
        }
        var samples: [Float] = []
        for piece in [converter.convert(whole), converter.flush()] {
            guard let piece, let channel = piece.floatChannelData?[0] else { continue }
            samples.append(contentsOf: UnsafeBufferPointer(start: channel, count: Int(piece.frameLength)))
        }
        return samples
    }
}
