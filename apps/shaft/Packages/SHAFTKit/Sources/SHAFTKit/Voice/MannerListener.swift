import AVFoundation
import Foundation

/// When a turn was said, for measuring how (`TranscriptSource.manner`): its words as the transcriber gave them, piece by
/// piece, each with the audio it was heard in.
public struct SaidTurn: Sendable, Equatable {
    public struct Piece: Sendable, Equatable {
        public var text: String
        /// From when to when on VoiceClock, silence included; nil when the source does not say.
        public var audio: ClosedRange<TimeInterval>?

        public init(text: String, audio: ClosedRange<TimeInterval>?) {
            self.text = text
            self.audio = audio
        }
    }

    public var pieces: [Piece]
    /// When the last word ended, or later.
    public var endedAt: TimeInterval
    /// When the instance's own speech was playing: sound then may be a leak of it.
    public var playing: [ClosedRange<TimeInterval>]
    /// When the speech this turn answers ended; nil for a turn that talked over it.
    public var answeringSpeechEndedAt: TimeInterval?

    public init(pieces: [Piece], endedAt: TimeInterval, playing: [ClosedRange<TimeInterval>] = [],
                answeringSpeechEndedAt: TimeInterval? = nil) {
        self.pieces = pieces
        self.endedAt = endedAt
        self.playing = playing
        self.answeringSpeechEndedAt = answeringSpeechEndedAt
    }
}

/// Listens beside the transcriber to how things are said, on the device. It keeps numbers (pitch, level), never sound,
/// and what it learnt of the speaker's usual voice for as long as its source lives.
public final class MannerListener: @unchecked Sendable {
    private let lock = NSLock()
    private var tracker = MannerTracker()
    private var on = false
    /// The last turn measured ended here: a late result for its audio does not bring it back.
    private var measuredUntil = -TimeInterval.infinity

    public init() {}

    public func enable(_ on: Bool) {
        lock.withLock {
            guard self.on != on else { return }
            self.on = on
            if !on { tracker.reset() }
        }
    }

    func hear(_ buffer: AVAudioPCMBuffer, endingAt: TimeInterval) {
        lock.withLock { if on { tracker.hear(buffer, endingAt: endingAt) } }
    }

    /// Take note of the microphone in use and its level (`MicrophoneInput`), asked without holding the lock.
    func lookAtInput() {
        guard lock.withLock({ on }) else { return }
        let at = VoiceClock.now()       // before asking: a change while it answers is seen the next time
        guard let input = MicrophoneInput.current() else { return }
        lock.withLock { if on { tracker.hears(through: input, at: at) } }
    }

    /// Measured on a copy: the microphone, which takes the same lock, never waits for it.
    func manner(of turn: SaidTurn) -> SpokenManner? {
        let taken: (MannerTracker, TimeInterval)? = lock.withLock {
            guard on, let first = turn.pieces.first else { return nil }
            let from = max(first.audio?.lowerBound ?? measuredUntil, measuredUntil)
            measuredUntil = max(measuredUntil, turn.endedAt)
            guard from.isFinite, from < turn.endedAt else { return nil }
            return (tracker, from)
        }
        guard let (taken, from) = taken else { return nil }
        var measured = taken
        // Text and sound do not agree: neither would how it ended.
        guard let words = MannerAlignment.align(turn.pieces, frames: measured.heard(from: from, to: turn.endedAt))
        else { return nil }
        let manner = measured.summary(words: words, text: turn.pieces.map(\.text).joined(separator: " "),
                                      from: from, to: turn.endedAt, excluding: turn.playing,
                                      previousSpeechEndedAt: turn.answeringSpeechEndedAt)
        lock.withLock { if on { tracker.learn(from: measured) } }
        guard var manner else { return nil }
        manner.phrases = manner.phrases.suffix(Self.mostPhrases)
        return manner
    }

    /// As many as the server takes (supervisor/manner.py, MAX_PHRASES): of a very long turn, the last ones.
    static let mostPhrases = 40

    /// A whole recording transcribed elsewhere (the watch's), 16 kHz mono: how it was said, as `text`.
    public func manner(of samples: [Int16], saying text: String) -> SpokenManner? {
        let rate = Double(DictationClip.sampleRate)
        guard let format = AVAudioFormat(standardFormatWithSampleRate: rate, channels: 1), !samples.isEmpty,
              let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(samples.count)),
              let channel = buffer.floatChannelData?[0] else { return nil }
        for (index, sample) in samples.enumerated() { channel[index] = Float(sample) / 32768 }
        buffer.frameLength = AVAudioFrameCount(samples.count)
        let end = VoiceClock.now(), start = end - Double(samples.count) / rate
        hear(buffer, endingAt: end)
        return manner(of: SaidTurn(pieces: [.init(text: text, audio: start...end)], endedAt: end))
    }
}

extension SpokenManner {
    /// The same for the words as they are sent, which may be corrected (Co-work's second transcription) or fewer (without
    /// the name it was called by). A phrase whose words are mostly not there is dropped, and nothing is said of a word or
    /// an ending that is not.
    public func fitted(to text: String) -> SpokenManner? {
        let sent = Self.tokens(text)
        // No phrase to place: what was different in the whole turn holds for whichever of its words are sent.
        if phrases.isEmpty { return self }
        var heard: [(word: String, phrase: Int)] = []
        for (index, phrase) in phrases.enumerated() { heard += Self.tokens(phrase.text).map { ($0.word, index) } }
        guard !sent.isEmpty, !heard.isEmpty, sent.count * heard.count < 1_000_000 else { return nil }

        var best = [[Int]](repeating: Array(repeating: 0, count: sent.count + 1), count: heard.count + 1)
        for i in heard.indices.reversed() {
            for j in sent.indices.reversed() {
                best[i][j] = heard[i].word == sent[j].word ? best[i + 1][j + 1] + 1 : max(best[i + 1][j], best[i][j + 1])
            }
        }
        var places: [Int: [(heard: Int, sent: Int)]] = [:]
        var i = 0, j = 0
        while i < heard.count, j < sent.count {
            if heard[i].word == sent[j].word {
                places[heard[i].phrase, default: []].append((i, j))
                i += 1
                j += 1
            } else if best[i + 1][j] >= best[i][j + 1] { i += 1 } else { j += 1 }
        }

        let fitted = phrases.enumerated().compactMap { index, phrase -> Phrase? in
            guard let found = places[index], let first = found.first?.sent, let last = found.last?.sent else { return nil }
            let own = heard.indices.filter { heard[$0].phrase == index }
            guard Double(found.count) >= 0.6 * Double(max(own.count, last - first + 1)) else { return nil }
            var phrase = phrase
            phrase.text = String(text[sent[first].range.lowerBound..<sent[last].range.upperBound])
            let there = Set(found.map { sent[$0.sent].word })
            phrase.stressed = phrase.stressed?.filter { Self.tokens($0).allSatisfy { there.contains($0.word) } }
            if phrase.stressed?.isEmpty == true { phrase.stressed = nil }
            if found.last?.heard != own.last {
                phrase.ending = nil
                phrase.endingSt = nil
                phrase.readsAs = nil
                phrase.readsAsConfidence = nil
            }
            if found.first?.heard != own.first {
                phrase.pauseBeforeS = nil
                phrase.pauseUsualS = nil
            }
            return Self.saysSomething(phrase) ? phrase : nil
        }
        let matched = places.values.reduce(0) { $0 + $1.count }
        let turn = Double(matched) >= 0.6 * Double(heard.count) ? turn : nil
        guard !fitted.isEmpty || turn != nil else { return nil }
        return SpokenManner(phrases: fitted, turn: turn, notCompared: notCompared, unmeasured: unmeasured)
    }

    private static func saysSomething(_ phrase: Phrase) -> Bool {
        phrase.pauseBeforeS != nil || phrase.ending != nil || phrase.pitch != nil || phrase.loudness != nil
            || phrase.pace != nil || phrase.stressed != nil
    }

    /// Letters and digits, as the server compares them (supervisor/manner.py).
    static func tokens(_ text: String) -> [(word: String, range: Range<String.Index>)] {
        text.split { !$0.isLetter && !$0.isNumber }.map { ($0.lowercased(), $0.startIndex..<$0.endIndex) }
    }
}
