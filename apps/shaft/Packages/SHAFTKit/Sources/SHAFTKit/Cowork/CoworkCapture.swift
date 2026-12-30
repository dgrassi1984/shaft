#if os(macOS)
import Foundation

/// One request in progress. Speech results for audio already cleared or submitted can arrive late.
public struct CoworkCapture {
    private var draft = DictationText(base: "")
    private var volatileAudio: ClosedRange<TimeInterval>?
    private var volatileWordCount = 0
    private var discardedThrough: TimeInterval?
    private var discardedWordCount = 0
    private var strictBoundary = false
    public private(set) var startedAt: TimeInterval?

    public init() {}

    public var text: String { draft.heard }

    @discardableResult
    public mutating func apply(_ event: TranscriptEvent) -> Bool {
        var event = event
        if let cutoff = discardedThrough, let audio = event.audio, audio.lowerBound < cutoff {
            guard audio.upperBound > cutoff else { return false }
            if event.isFinal, !event.words.isEmpty {
                event.text = event.words.filter { $0.said.lowerBound >= cutoff }
                    .map(\.text).joined().trimmingCharacters(in: .whitespacesAndNewlines)
            } else {
                guard !strictBoundary else { return false }
                let words = event.text.split(whereSeparator: \.isWhitespace)
                guard words.count > discardedWordCount else { return false }
                event.text = words.dropFirst(discardedWordCount).joined(separator: " ")
            }
            event.audio = cutoff...audio.upperBound
        }
        let before = text
        draft.apply(event)
        if startedAt == nil, !text.isEmpty { startedAt = event.audio?.lowerBound ?? event.at }
        volatileAudio = event.isFinal ? nil : event.audio
        volatileWordCount = event.isFinal ? 0 : draft.volatile.split(whereSeparator: \.isWhitespace).count
        return VoiceTurn.normalized(before) != VoiceTurn.normalized(text)
    }

    /// Final results have already ended. Only the unfinished result may appear again with a revised transcription.
    public mutating func take() -> String {
        let result = text
        if let volatileAudio {
            if let cutoff = discardedThrough, volatileAudio.lowerBound == cutoff {
                discardedWordCount += volatileWordCount
            } else {
                discardedWordCount = volatileWordCount
            }
            discardedThrough = volatileAudio.upperBound
            strictBoundary = false
        }
        draft = DictationText(base: "")
        startedAt = nil
        volatileAudio = nil
        volatileWordCount = 0
        return result
    }

    /// Only accept words from after a key press or the end of playback.
    public mutating func discard(before cutoff: TimeInterval) {
        _ = take()
        discardedThrough = cutoff
        discardedWordCount = 0
        strictBoundary = true
    }

    public enum Command: Equatable { case send, clear }

    public static func command(in text: String, addressedTo name: String) -> (Command, remaining: String)? {
        let words = text.split { !$0.isLetter && !$0.isNumber }
        let spoken = words.map { VoiceTurn.normalized(String($0)) }
        let name = VoiceTurn.normalized(name)
        let count: Int
        let command: Command
        if spoken.suffix(2).elementsEqual([name, "vai"]) || spoken.suffix(2).elementsEqual([name, "go"]) {
            count = 2
            command = .send
        } else if spoken.suffix(3).elementsEqual([name, "lascia", "stare"]) {
            count = 3
            command = .clear
        } else {
            return nil
        }
        let remaining = text[..<words[words.count - count].startIndex]
            .trimmingCharacters(in: .whitespacesAndNewlines)
        return (command, remaining)
    }

    public static func stopsSpeech(_ text: String, name: String) -> Bool {
        let words = VoiceTurn.normalized(text).split(separator: " ")
        let name = VoiceTurn.normalized(name)
        return words.contains { ["stop", "basta", "fermati", name].contains(String($0)) }
    }
}

public struct CoworkManualDraft {
    public private(set) var text = ""
    private var lastWordsAt: TimeInterval?

    public init() {}

    public mutating func expire(at now: TimeInterval) {
        if let lastWordsAt, now - lastWordsAt >= 60 { self = Self() }
    }

    public mutating func append(_ addressed: String?, at now: TimeInterval) {
        expire(at: now)
        guard let addressed, !addressed.isEmpty else { return }
        text = text.isEmpty ? addressed : text + " " + addressed
        lastWordsAt = now
    }

    public mutating func resume(after duration: TimeInterval) {
        if let lastWordsAt { self.lastWordsAt = lastWordsAt + duration }
    }

    public mutating func noteAddressedWords(at now: TimeInterval) {
        if !text.isEmpty { lastWordsAt = now }
    }
}

/// Actual playback of an utterance, on the same clock as the transcript.
public enum CoworkPlaybackEvent: Sendable {
    case started(id: Int, text: String, at: TimeInterval)
    case finished(id: Int, at: TimeInterval)
}

/// Playback history shared by consecutive sentences and late transcript results.
public struct CoworkOwnVoice {
    private var timeline = SpokenTimeline()

    public init() {}

    public mutating func started(_ id: Int, text: String, at: TimeInterval) {
        timeline.started(id, text: text, at: at)
    }

    public mutating func finished(_ id: Int, at: TimeInterval) { timeline.finished(id, at: at) }
    public mutating func cut(at: TimeInterval) { timeline.cut(at: at) }
    /// When it was sounding: what the microphone heard then may be it.
    public func played(until now: TimeInterval) -> [ClosedRange<TimeInterval>] { timeline.played(until: now) }
    /// Heard after its speech. A last word that is not its own may be the operator's, answering at once.
    public func isOwn(_ event: TranscriptEvent) -> Bool {
        let match = self.match(event)
        return match.isEcho && match.otherIndices.last { !match.garbled.contains($0) } != match.words - 1
    }

    fileprivate func match(_ event: TranscriptEvent) -> SpokenTimeline.Match {
        timeline.match(event, text: event.text)
    }
}

public struct CoworkSpeechInterruption {
    // Without echo cancellation the transcriber can mishear a few of the reply's own words.
    private static let mixedInterruptionWords = 3
    private let playbackStartedAt: TimeInterval
    private var speech: ClosedRange<TimeInterval>?

    public init(playbackStartedAt: TimeInterval) {
        self.playbackStartedAt = playbackStartedAt
    }

    /// A cough, a hum or a laugh, however long: written down as one, or as half a word where the sound was one (543).
    private static func isNoise(_ event: TranscriptEvent, _ sounds: [HeardSound]) -> Bool {
        if VoiceTurn.isOnlyNoise(event.text) { return true }
        guard VoiceTurn.wordCount(event.text) == 1, !VoiceTurn.interrupting.contains(VoiceTurn.normalized(event.text)), event.confidence ?? 0 < VoiceTurn.surelyHeard,
              let audio = event.audio else { return false }
        return HeardSound.noise(in: sounds, during: audio) != nil
    }

    public mutating func shouldStop(for event: TranscriptEvent, name: String,
                                    ownVoice: CoworkOwnVoice = CoworkOwnVoice(), sounds: [HeardSound] = []) -> Bool {
        let audio = event.audio ?? event.at...event.at
        guard audio.upperBound >= playbackStartedAt,
              event.text.contains(where: { $0.isLetter || $0.isNumber }) else { return false }
        let match = ownVoice.match(event)
        // The words that are not its own, said since this sentence began (one before it may be its last one's, misheard).
        var others = Array(zip(match.otherIndices, match.others)), timed = true
        if audio.lowerBound < playbackStartedAt {
            let times = event.words.flatMap { word in
                VoiceTurn.normalized(word.text).split(separator: " ").map { _ in word.said.lowerBound }
            }
            timed = times.count == match.words
            others = timed ? others.filter { times[$0.0] >= playbackStartedAt } : []
        }
        // A command among them counts even if the rest is a close match.
        if CoworkCapture.stopsSpeech(others.map(\.1).joined(separator: " "), name: name) { return true }
        if match.isEcho || Self.isNoise(event, sounds) { return false }
        let start = max(audio.lowerBound, playbackStartedAt)
        if match.matched > 0 {
            guard timed else { return match.longestOther >= Self.mixedInterruptionWords && audio.upperBound - start >= 1 }
            var run = 0, last = -2
            for (index, _) in others where !match.garbled.contains(index) {
                run = index == last + 1 ? run + 1 : 1
                last = index
                if run >= Self.mixedInterruptionWords { return true }
            }
            return false
        }
        if let previous = speech, start <= previous.upperBound + 0.5 {
            speech = min(previous.lowerBound, start)...max(previous.upperBound, audio.upperBound)
        } else {
            speech = start...audio.upperBound
        }
        return (speech.map { $0.upperBound - $0.lowerBound } ?? 0) >= 1
    }
}

/// Keep waiting after the last poll that saw another process using input.
public struct CoworkInputPause {
    private var otherApp: String?
    private var idleSince: TimeInterval?

    public init() {}

    public mutating func update(otherApp: String?, at now: TimeInterval) -> String? {
        if let otherApp {
            self.otherApp = otherApp
            idleSince = nil
        } else if self.otherApp != nil {
            if idleSince == nil { idleSince = now }
            if let idleSince, now - idleSince >= 2 { self.otherApp = nil }
        }
        return self.otherApp
    }
}

public enum CoworkDeliveryRoute: Equatable {
    case wait, sound, speak, note

    public static func opensFollowUp(_ delivery: CoworkDelivery.Delivery, spoken: Bool) -> Bool {
        delivery == .voice && spoken
    }

    public static func deferAsNote(_ delivery: CoworkDelivery.Delivery, microphoneBusy: Bool)
        -> CoworkDelivery.Delivery {
        microphoneBusy ? .note : delivery
    }

    /// How long the operator has been quiet, which a spoken reply waits on (two seconds).
    /// Hold mode: the microphone is off between holds, so the operator is quiet unless the key is down; the
    /// microphone's readiness says nothing then. Live 2026-12-15 on 1.0.6: hold mode always gave 0 here (the
    /// microphone is never ready between holds), so every reply waited 30 s and fell back to a tick or a note.
    public static func quietFor(holdMode: Bool, keyDown: Bool, listening: Bool, hearingWords: Bool,
                                lastHeard: TimeInterval, now: TimeInterval) -> TimeInterval {
        if keyDown { return 0 }
        if holdMode { return max(0, now - lastHeard) }
        return listening && !hearingWords ? max(0, now - lastHeard) : 0
    }

    public static func resolve(_ delivery: CoworkDelivery.Delivery, voiceReplies: Bool, paused: Bool,
                               quietFor: TimeInterval, waitingFor: TimeInterval) -> Self {
        guard !paused else { return .wait }
        switch delivery {
        case .done:
            // With Voice Replies on, "done" is said too: its line is what was done ("Domattina alle 9 ti ricordo…").
            // Live 2026-12-14: the instance tagged a reminder done, and Daniele heard only a tick ("it never reads").
            guard voiceReplies, waitingFor < 30 else { return .sound }
            return quietFor >= 2 ? .speak : .wait
        case .note: return .note
        case .voice:
            guard voiceReplies, waitingFor < 30 else { return .note }
            return quietFor >= 2 ? .speak : .wait
        }
    }
}
#endif
