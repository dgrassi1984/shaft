import AVFoundation
import Foundation
import Observation

/// One minute on a real device: how much of its own voice the microphone hears, as it is, without the system's automatic
/// gain, and played more quietly; then whether "wait", said over it, is heard.
///
/// It is no conversation: there is no `VoiceSession` and no `VoiceTurn`, so nothing heard can become a message. The
/// sentence is always the same made-up one. What was heard is compared with it here and dropped; only counts are kept.
/// What it changes belongs to an audio engine of its own, which ends with it, however it ends.
@MainActor @Observable
public final class EchoTrial {
    public enum Step: String, CaseIterable, Sendable {
        case normal, noGain = "no_gain", quieter, wait
    }

    public struct Result: Sendable, Equatable, Identifiable {
        public var step: Step
        /// Words heard, how many of them it had said itself, and how many it said.
        public var words = 0, own = 0, said = 0
        /// The mean and the highest `echo_share`; nil when nothing was measured.
        public var share: Double?, highest: Double?
        public var cancelling: Bool?
        public var waited = false
        public var id: String { step.rawValue }
    }

    public enum Phase: Equatable, Sendable {
        case ready, preparing, running(Step), saving
        /// Whether the numbers reached the server.
        case done(saved: Bool)
        case failed(String)
    }

    public private(set) var phase = Phase.ready
    public private(set) var results: [Result] = []
    public var isRunning: Bool {
        switch phase {
        case .preparing, .running, .saving: true
        default: false
        }
    }

    private let client: APIClient
    private let instance: String
    private let language: VoiceLanguage
    private let audioUse: IOSAudioUse
    private var task: Task<Void, Never>?

    public init(client: APIClient, instance: String, language: VoiceLanguage, audioUse: IOSAudioUse = .shared) {
        self.client = client
        self.instance = instance
        self.language = language
        self.audioUse = audioUse
    }

    nonisolated static func sentence(_ language: VoiceLanguage) -> String {
        switch language {
        case .en: "The morning train leaves from the third platform. Before you board, check the carriage, and keep your "
            + "ticket at hand. The journey runs along the lake, and takes about two hours."
        case .it: "Il treno del mattino parte dal terzo binario. Prima di salire controlla la carrozza, e conserva il "
            + "biglietto fino all'arrivo. Il viaggio costeggia il lago, e dura circa due ore."
        }
    }
    nonisolated static func waitWords(_ language: VoiceLanguage) -> Set<String> {
        language == .en ? ["wait"] : ["aspetta", "aspetti", "aspettate"]
    }

    /// `prepare` asks for the permissions and the speech model; what it throws is shown.
    public func run(prepare: @escaping @MainActor () async throws -> Void) {
        guard !isRunning else { return }
        results = []
        clicks = nil
        phase = .preparing
        task = Task {
            do {
                try await prepare()
                try Task.checkCancellation()
                try await measure()
            } catch {
                results = []
                phase = Task.isCancelled || error is CancellationError ? .ready : .failed(error.localizedDescription)
            }
            task = nil
        }
    }

    /// Stop now: nothing of this try is kept here, nor sent unless it is being sent already.
    public func stop() { task?.cancel() }

    /// Whether the voice clicked or broke while it was measured: only your ears tell. Nil until you say.
    public private(set) var clicks: Bool?

    public func answer(clicks: Bool) {
        guard case .done = phase, self.clicks == nil else { return }
        self.clicks = clicks
        var row = VoiceAudioRow(why: .trial)
        row.step = "clicks"
        row.clicks = clicks
        let sent = VoiceLogRow(.audio(row), state: nil)
        Task { [client, instance] in
            let saved = (try? await client.voiceLog(instance, cid: "from", rows: [sent])) != nil
            if !saved, case .done = phase { self.clicks = nil }          // asked again
        }
    }

    private struct Stopped: LocalizedError {
        let errorDescription: String?
        init(_ message: String) { errorDescription = message }
    }

    private func measure() async throws {
        guard audioUse.claim(.voice) else {
            throw Stopped("The microphone or the voice is already in use. Close it and try again.")
        }
        let rows: [VoiceLogRow]
        do {
            defer { audioUse.release(.voice) }
            rows = try await readings()
        }
        try Task.checkCancellation()
        phase = .saving
        // Main's own log, on the server only: it is no message, and the instance is not told.
        let saved = (try? await client.voiceLog(instance, cid: "from", rows: rows)) != nil
        try Task.checkCancellation()
        phase = .done(saved: saved)
    }

    private func readings() async throws -> [VoiceLogRow] {
        let graph = VoiceAudioGraph(), heard = Heard()
        let transcriber = MicTranscriber(graph: graph), speech = EngineSpeechOutput(graph: graph, client: client)
        var rows: [VoiceLogRow] = []
        do {
            graph.refusesToResume = true
            graph.onMicrophoneLost = { heard.fail() }
            // A call, a device or an engine that started again: what is measured across it is not one measurement.
            graph.onAudioChange = { why in
                switch why {
                case .restart, .repair: heard.lose()
                case .interruption, .reset: heard.fail()
                case .route: if !Self.isOnSpeaker { heard.fail() }        // headphones, in the middle of a sentence too
                case .start, .spoken, .trial: break
                }
            }
            try graph.start()
            try await settled(graph, heard)
            try Self.checkRoute()
            graph.speechRate = client.cachedSpeed(instance)
            let voice = await client.voiceForSession(instance, language: language, within: .seconds(3))
            try Task.checkCancellation()
            _ = await speech.prepareVoice(identifier: voice?.identifier, name: voice?.name, language: language)
            try Task.checkCancellation()
            try await transcriber.start(language: language, onFailure: { _ in heard.fail() }) { heard.add($0) }
            try await settled(graph, heard)
            let restarts = graph.restarts
            let usual = graph.audioState().agc            // the first reading is as voice mode has it
            var spans: [(step: Step, during: ClosedRange<TimeInterval>, row: VoiceLogRow)] = []
            for (index, step) in Step.allCases.enumerated() {
                phase = .running(step)
                graph.setTrial(automaticGain: step == .noGain ? false : usual, level: step == .quieter ? 0.5 : 1)
                graph.beginEchoSpan()
                let from = VoiceClock.now()
                try await say(Self.sentence(language), id: index, on: speech, heard: heard)
                try Self.checkRoute()
                var row = VoiceAudioRow(why: .trial), state = graph.audioState()
                let span = graph.takeEchoSpan()
                row.step = step.rawValue
                row.looks = span?.count
                row.echo_max = span?.highest
                state.echo_share = span?.share
                try await Task.sleep(for: .seconds(1.5))              // the last words are still on their way
                spans.append((step, from...VoiceClock.now(), VoiceLogRow(.audio(row), state: state)))
            }
            await transcriber.finish()
            try Task.checkCancellation()
            if heard.lost || graph.restarts != restarts { throw Self.interrupted }
            for span in spans {
                let result = Self.result(span.step, words: heard.words(during: span.during), language: language,
                                         row: span.row)
                results.append(result)
                rows.append(Self.row(span.row, result))
            }
        } catch {
            await close(graph, transcriber, speech)
            throw error
        }
        await close(graph, transcriber, speech)
        return rows
    }

    /// Voice processing often stops the engine once, just after it starts, and the graph runs it again: wait that out.
    private func settled(_ graph: VoiceAudioGraph, _ heard: Heard) async throws {
        try await Task.sleep(for: .seconds(1))
        heard.forgive()
        guard graph.isRunning, !heard.lost else { throw Self.interrupted }
    }

    private func close(_ graph: VoiceAudioGraph, _ transcriber: MicTranscriber, _ speech: EngineSpeechOutput) async {
        graph.onMicrophoneLost = nil
        graph.onAudioChange = nil
        speech.stopAll()                           // the gain and the level go with the graph
        await transcriber.stop()
        graph.stop()
    }

    private static let interrupted = Stopped("The audio was interrupted, so nothing was kept. Try again.")

    /// Only the loudspeaker of the device can be heard by its own microphone.
    private static func checkRoute() throws {
        guard isOnSpeaker else { throw Stopped("Disconnect headphones, the car or other speakers, then try again.") }
    }

    private nonisolated static var isOnSpeaker: Bool {
        #if os(iOS)
        let route = AVAudioSession.sharedInstance().currentRoute
        return !route.outputs.isEmpty && !route.inputs.isEmpty
            && route.outputs.allSatisfy { $0.portType == .builtInSpeaker }
            && route.inputs.allSatisfy { $0.portType == .builtInMic }
        #else
        return true
        #endif
    }

    private func say(_ text: String, id: Int, on speech: EngineSpeechOutput, heard: Heard) async throws {
        if heard.lost { throw Self.interrupted }     // to speak would start an interrupted engine again
        let done = Heard()
        speech.speak(id: id, text: text, onStart: { _ in }, onFinish: { _ in done.lose() })
        let began = VoiceClock.now()
        while !done.lost {
            try await Task.sleep(for: .milliseconds(50))
            if heard.lost {
                try Self.checkRoute()
                throw Self.interrupted
            }
            if VoiceClock.now() - began > 45 { throw Stopped("The voice did not play to its end. Try again.") }
        }
        if speech.position?.lost.isEmpty == false { throw Self.interrupted }
    }

    nonisolated static func result(_ step: Step, words heard: [String], language: VoiceLanguage, row: VoiceLogRow) -> Result {
        let said = VoiceTurn.normalized(sentence(language)).split(separator: " ").map(String.init)
        var left = Dictionary(said.map { ($0, 1) }, uniquingKeysWith: +), own = 0
        for word in heard where (left[word] ?? 0) > 0 {
            left[word]! -= 1
            own += 1
        }
        var result = Result(step: step, words: heard.count, own: own, said: said.count)
        result.waited = !waitWords(language).isDisjoint(with: heard)
        result.cancelling = row.state.cancelling
        result.share = row.state.echo_share
        if case .audio(let audio) = row.event { result.highest = audio.echo_max }
        return result
    }

    nonisolated static func row(_ row: VoiceLogRow, _ result: Result) -> VoiceLogRow {
        guard case .audio(var audio) = row.event else { return row }
        audio.words = result.words
        audio.matched = result.own
        audio.of = result.said
        audio.waited = result.waited
        return VoiceLogRow(.audio(audio), state: row.state)
    }

    /// The final results, until they are counted; and whether the audio was lost. From any thread.
    final class Heard: @unchecked Sendable {
        private let lock = NSLock()
        private var said: [(text: String, at: TimeInterval)] = []
        private var gone = false, failed = false

        var lost: Bool { lock.withLock { gone || failed } }
        func lose() { lock.withLock { gone = true } }
        /// A call, or no microphone or transcriber any more: unlike the restart after a first start, never forgiven.
        func fail() { lock.withLock { failed = true } }
        func forgive() { lock.withLock { gone = false } }

        func add(_ event: TranscriptEvent) {
            guard event.isFinal else { return }
            // Each word by its own time where it has one: one result can run from a reading into the next.
            let pieces = event.words.isEmpty ? [(event.text, event.audio?.lowerBound ?? event.at)]
                : event.words.map { ($0.text, $0.said.lowerBound) }
            lock.withLock { said += pieces.map { (text: $0.0, at: $0.1) } }
        }

        func words(during time: ClosedRange<TimeInterval>) -> [String] {
            lock.withLock {
                said.filter { time.contains($0.at) }
                    .flatMap { VoiceTurn.normalized($0.text).split(separator: " ").map(String.init) }
            }
        }
    }
}
