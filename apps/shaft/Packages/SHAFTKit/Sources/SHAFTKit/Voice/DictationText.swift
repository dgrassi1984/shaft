import Foundation

/// The composer's text while you dictate into it (the composer's 🎙): what was there before, then what the on-device
/// transcriber heard, its final results kept in order and the volatile one after them replaced as it changes
/// (SpeechTranscriber's own semantics, as `TranscriptEvent` says). No audio here, so the joining is tested on its own.
public struct DictationText: Sendable, Equatable {
    /// The draft as it was when dictation started.
    public let base: String
    public private(set) var finals: [String] = []
    public private(set) var volatile = ""

    public init(base: String) {
        self.base = base
    }

    /// Take one result: a final is kept and the volatile text starts again empty; a volatile one replaces the last.
    public mutating func apply(_ event: TranscriptEvent) {
        let words = event.text.trimmingCharacters(in: .whitespacesAndNewlines)
        if event.isFinal {
            volatile = ""
            if !words.isEmpty { finals.append(words) }
        } else {
            volatile = words
        }
    }

    /// What was heard so far, final and volatile, one space between results.
    public var heard: String {
        (volatile.isEmpty ? finals : finals + [volatile]).joined(separator: " ")
    }

    /// The composer's text: the draft, a space when it ends in a word, then what was heard. With nothing heard yet,
    /// the draft as it was.
    public var text: String {
        let heard = heard
        guard !heard.isEmpty else { return base }
        guard let last = base.last, !last.isWhitespace else { return base + heard }
        return base + " " + heard
    }
}
