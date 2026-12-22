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

    /// Snapshot of the span this dictation inserted, for replacing it with a server refinement later.
    public var span: DictationSpan {
        let heard = heard
        let snapshot = text
        let start = max(0, snapshot.count - heard.count)
        return DictationSpan(base: base, snapshot: snapshot, inserted: heard, range: start..<snapshot.count)
    }
}

/// The span a finished dictation inserted into a field, tracked across any edits the operator makes while waiting for
/// the server Mac's refinement. If the operator edits inside or directly attached to the span, the span is invalidated
/// and the refinement is dropped silently; edits strictly before or after the span (separated by whitespace at the
/// boundary) keep or shift the span so only the dictated words are replaced.
public struct DictationSpan: Sendable, Equatable {
    /// The field text before this dictation began.
    public let base: String
    /// The exact text this dictation inserted (empty if the on-device transcriber heard nothing before stop).
    public let inserted: String
    private var lastText: String
    /// Character range of `inserted` in `lastText`, or nil once the operator edited the span.
    private var range: Range<Int>?

    public init(base: String, snapshot: String, inserted: String, range: Range<Int>) {
        self.base = base
        self.inserted = inserted
        self.lastText = snapshot
        let chars = Array(snapshot)
        if range.lowerBound >= 0, range.upperBound <= chars.count,
           String(chars[range]) == inserted {
            self.range = range
        } else {
            self.range = nil
        }
    }

    /// True while the operator has not edited the dictated span.
    public var isIntact: Bool { range != nil }

    /// Update the tracked range after the field changed to `newText`.
    public mutating func trackEdit(to newText: String) {
        guard newText != lastText else { return }
        guard let currentRange = range else {
            lastText = newText
            return
        }
        if inserted.isEmpty {
            range = nil
            lastText = newText
            return
        }
        let old = Array(lastText)
        let new = Array(newText)
        let delta = new.count - old.count

        // Edit strictly at or after the span: everything through `currentRange.upperBound` is untouched.
        if new.count >= currentRange.upperBound,
           new[..<currentRange.upperBound].elementsEqual(old[..<currentRange.upperBound]) {
            if new.count == currentRange.upperBound || new[currentRange.upperBound].isWhitespace {
                lastText = newText
                return
            }
            range = nil
            lastText = newText
            return
        }

        // Edit strictly before the span: everything from `currentRange.lowerBound` to the end shifted by `delta`.
        let shiftedStart = currentRange.lowerBound + delta
        let shiftedEnd = currentRange.upperBound + delta
        if shiftedStart >= 0, shiftedEnd <= new.count,
           new[shiftedStart...].elementsEqual(old[currentRange.lowerBound...]) {
            if shiftedStart == 0 || new[shiftedStart - 1].isWhitespace {
                range = shiftedStart..<shiftedEnd
                lastText = newText
                return
            }
            range = nil
            lastText = newText
            return
        }

        // Edit overlapped or touched the dictated span.
        range = nil
        lastText = newText
    }

    /// A field with no recognized words has no dictated span to protect from edits.
    public mutating func trackFieldEdit(to current: String) {
        if inserted.isEmpty, isIntact {
            range = current.count..<current.count
            lastText = current
        } else {
            trackEdit(to: current)
        }
    }

    public func needsRetry(refined: String?) -> Bool {
        inserted.isEmpty && (refined ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    /// Replace the dictated span in `current` with `rawRefined`, or return nil if the span was edited or the refinement
    /// is empty.
    public mutating func apply(refined rawRefined: String, to current: String) -> String? {
        trackEdit(to: current)
        let refined = rawRefined.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !refined.isEmpty, let currentRange = range else { return nil }
        if inserted.isEmpty {
            guard current == lastText else {
                range = nil
                return nil
            }
            let updated: String
            if let last = current.last, !last.isWhitespace {
                updated = current + " " + refined
            } else {
                updated = current + refined
            }
            lastText = updated
            range = nil
            return updated
        }
        var chars = Array(current)
        guard currentRange.lowerBound >= 0, currentRange.upperBound <= chars.count,
              String(chars[currentRange]) == inserted else {
            range = nil
            return nil
        }
        chars.replaceSubrange(currentRange, with: Array(refined))
        let updated = String(chars)
        lastText = updated
        range = nil
        return updated
    }
}

/// The dictation phase relevant to deciding whether Composer Send should wait for Whisper refinement.
public enum DictationSendPhase: Sendable, Equatable {
    case idle
    case listening
    case refining
}

/// Pure state machine for triggering Composer Send while dictation is listening or refining.
///
/// - When refinement is off or dictation is idle, Send runs immediately (today's behaviour).
/// - When dictation is listening and refinement is enabled, Send stops dictation with refinement and waits.
/// - When dictation is already refining and refinement is enabled, Send waits for the in-flight refinement.
/// - Duplicate Send triggers while waiting are ignored.
/// - When refinement finishes or times out, Send fires once with the requested mode.
public struct PendingDictationSend: Sendable, Equatable {
    public enum State: Sendable, Equatable {
        case idle
        case waiting(SendMode)
    }

    public enum Action: Sendable, Equatable {
        case ignore
        case sendImmediately(SendMode)
        case stopWithRefinementAndWait(SendMode)
        case waitForRefinement(SendMode)
        case sendNow(SendMode)
    }

    public private(set) var state: State = .idle

    public init() {}

    public var isWaiting: Bool {
        if case .waiting = state { return true }
        return false
    }

    public mutating func requestSend(_ mode: SendMode,
                                     dictationPhase: DictationSendPhase,
                                     refinementEnabled: Bool) -> Action {
        guard case .idle = state else { return .ignore }
        guard refinementEnabled else { return .sendImmediately(mode) }
        switch dictationPhase {
        case .idle:
            return .sendImmediately(mode)
        case .listening:
            state = .waiting(mode)
            return .stopWithRefinementAndWait(mode)
        case .refining:
            state = .waiting(mode)
            return .waitForRefinement(mode)
        }
    }

    public mutating func refinementFinished() -> Action {
        guard case .waiting(let mode) = state else { return .ignore }
        state = .idle
        return .sendNow(mode)
    }

    public mutating func timedOut() -> Action {
        guard case .waiting(let mode) = state else { return .ignore }
        state = .idle
        return .sendNow(mode)
    }

    public mutating func cancel() {
        state = .idle
    }
}
