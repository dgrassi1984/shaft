import Foundation

/// The sentences of one streamed reply, independent of playback and the feed.
public struct CoworkSpeech {
    public struct Sentence: Equatable {
        public let step: Int
        public let text: String
        public let arrived: TimeInterval
    }

    public enum Completion: Equatable {
        case regular, spoken, note
    }

    private let language: VoiceLanguage
    private var chunker: SpeechChunker
    private var prefix = ""
    private var kind: CoworkDelivery.Delivery?
    private var step = 0
    private var endedStep = false
    private var finalStep = false
    private var openingStep = false
    private var started: [String] = []
    private var startedCount = 0
    private var interrupted = false
    private var unavailable = false
    public private(set) var pending: [Sentence] = []

    public init(language: VoiceLanguage) {
        self.language = language
        chunker = SpeechChunker(language: language)
    }

    public mutating func receive(_ event: ChatStreamEvent, at now: TimeInterval) {
        guard !unavailable, !interrupted else { return }
        switch event.type {
        case .draft:
            if endedStep {
                step += 1
                pending.removeAll()
                started.removeAll()
                startedCount = 0             // what the step before said is not a part of this one's answer
                prefix = ""
                kind = nil
                endedStep = false
                finalStep = false
                openingStep = false
            }
            let text = event.text ?? ""
            if kind == nil {
                prefix += text
                let parsed = CoworkDelivery.parse(prefix)
                kind = parsed.0
                if kind == .voice { append(chunker.feed(parsed.body), at: now) }
                if kind != nil { prefix = "" }
            } else if kind == .voice {
                append(chunker.feed(text), at: now)
            }
        case .stepEnd:
            if kind == .voice { append(chunker.finish(), at: now) }
            endedStep = true
            finalStep = event.answer == true
            openingStep = event.answer == false
        case .toolStart:
            if endedStep {
                openingStep = true
                finalStep = false
            }
        case .answer:
            if !openingStep { finalStep = true }
        default:
            break
        }
    }

    /// No text came for a moment after a finished sentence: it is said now, not when the tool call after it is written
    /// (VoiceTurn.speakWhatRests).
    public mutating func rest(at now: TimeInterval) {
        guard kind == .voice, !endedStep, !unavailable, !interrupted, chunker.restsOnASentence else { return }
        append(chunker.finish(), at: now)
    }

    private mutating func append(_ texts: [String], at now: TimeInterval) {
        pending += texts.map { Sentence(step: step, text: $0, arrived: now) }
    }

    public func canStart(_ sentence: Sentence, at now: TimeInterval) -> Bool {
        !interrupted && !unavailable && pending.first == sentence &&
            (finalStep || !started.isEmpty || now - sentence.arrived < 8)
    }

    public mutating func start(_ sentence: Sentence) {
        guard pending.first == sentence else { return }
        pending.removeFirst()
        started.append(sentence.text)
        startedCount += 1
    }

    public mutating func didNotSpeak(_ sentence: Sentence) {
        guard sentence.step == step, started.last == sentence.text else { return }
        startedCount -= 1
        started.removeLast()
    }

    public mutating func interrupt() {
        interrupted = startedCount > 0
        unavailable = true
        pending.removeAll()
    }

    public var hasSpoken: Bool { startedCount > 0 }

    public mutating func streamFailed() {
        unavailable = true
        pending.removeAll()
    }

    /// The saved answer can arrive before the last stream events. Keep only its unsaid sentences.
    public mutating func complete(body: String, kind: CoworkDelivery.Delivery, at now: TimeInterval) -> Completion {
        pending.removeAll()
        if interrupted { return .note }
        guard kind == .voice, !started.isEmpty, !openingStep else { return .regular }
        var fresh = SpeechChunker(language: language)
        let sentences = fresh.feed(body) + fresh.finish()
        guard sentences.starts(with: started), !unavailable else { return .note }
        finalStep = true
        append(Array(sentences.dropFirst(started.count)), at: now)
        return .spoken
    }
}
