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

    public static func deferAsNote(_ delivery: CoworkDelivery.Delivery, microphoneBusy: Bool)
        -> CoworkDelivery.Delivery {
        microphoneBusy ? .note : delivery
    }

    public static func resolve(_ delivery: CoworkDelivery.Delivery, voiceReplies: Bool, paused: Bool,
                               quietFor: TimeInterval, waitingFor: TimeInterval) -> Self {
        guard !paused else { return .wait }
        switch delivery {
        case .done: return .sound
        case .note: return .note
        case .voice:
            guard voiceReplies, waitingFor < 30 else { return .note }
            return quietFor >= 2 ? .speak : .wait
        }
    }
}
#endif
