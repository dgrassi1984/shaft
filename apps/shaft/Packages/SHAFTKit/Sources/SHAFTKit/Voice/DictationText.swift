import Foundation

/// The composer's draft with dictated words at the caret. Final results accumulate and volatile results replace each other.
public struct DictationText: Sendable, Equatable {
    /// The draft as it was when dictation started.
    public let base: String
    public private(set) var finals: [String] = []
    public private(set) var volatile = ""
    private let before: Substring
    private let after: Substring

    /// The caret is a UTF-16 offset rounded down to a character boundary. A nil caret is at the end.
    public init(base: String, caret: Int? = nil) {
        self.base = base
        var index = base.endIndex
        if let caret, caret < base.utf16.count {
            index = base.startIndex
            var remaining = max(0, caret)
            while remaining > 0 {
                let next = base.index(after: index)
                let width = base[index..<next].utf16.count
                guard width <= remaining else { break }
                remaining -= width
                index = next
            }
        }
        before = base[..<index]
        after = base[index...]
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

    private var leadingSpace: String {
        guard let last = before.last, !last.isWhitespace else { return "" }
        return " "
    }

    /// The draft with what was heard inserted at the caret.
    public var text: String {
        let heard = heard
        guard !heard.isEmpty else { return base }
        let prefix = String(before) + leadingSpace + heard
        guard let first = after.first else { return prefix }
        let separator = first.isWhitespace || ".,;:!?…)]}»”’%".contains(first) ? "" : " "
        return prefix + separator + String(after)
    }

    /// UTF-16 offset of the end of the heard words, or the caret if none were heard.
    public var end: Int {
        let heard = heard
        return before.utf16.count + (heard.isEmpty ? 0 : leadingSpace.utf16.count + heard.utf16.count)
    }

    /// Snapshot of the span this dictation inserted, for replacing it with a server refinement later.
    public var span: DictationSpan {
        let heard = heard
        let start = before.count + (heard.isEmpty ? 0 : leadingSpace.count)
        return DictationSpan(base: base, snapshot: text, inserted: heard, range: start..<(start + heard.count))
    }
}

/// The span a finished dictation inserted into a field, tracked across any edits the operator makes while waiting for
/// the server Mac's refinement. If the operator edits inside or directly attached to the span, the span is invalidated
/// and the refinement is dropped silently. Edits before or after the span can keep it when the boundary is unchanged
/// or separated by whitespace.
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

    /// UTF-16 offset of the end of the refined words, once `apply(refined:to:)` put them in.
    public private(set) var refinedEnd: Int?

    /// UTF-16 offset of the span's end while it is intact.
    public var end: Int? {
        range.map { lastText.prefix($0.upperBound).utf16.count }
    }

    /// Update the tracked range after the field changed to `newText`.
    public mutating func trackEdit(to newText: String) {
        guard newText != lastText else {
            lastText = newText
            return
        }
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
            let end = currentRange.upperBound
            if new.count == end || new[end].isWhitespace || (end < old.count && new[end] == old[end]) {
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
            if shiftedStart == 0 || new[shiftedStart - 1].isWhitespace
                || (currentRange.lowerBound > 0 && new[shiftedStart - 1] == old[currentRange.lowerBound - 1]) {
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

    /// Track field edits, keeping an empty span's place when the edit is on one side of it.
    public mutating func trackFieldEdit(to current: String) {
        guard inserted.isEmpty, let place = range?.lowerBound else {
            trackEdit(to: current)
            return
        }
        guard current != lastText else {
            lastText = current
            return
        }
        let oldCount = lastText.count
        let newCount = current.count
        let suffixCount = oldCount - place
        var newPlace = newCount
        if place < oldCount {
            if current.prefix(place).elementsEqual(lastText.prefix(place)) {
                newPlace = place
            } else if current.suffix(suffixCount).elementsEqual(lastText.suffix(suffixCount)) {
                newPlace = newCount - suffixCount
            }
        }
        range = newPlace..<newPlace
        lastText = current
    }

    public func needsRetry(refined: String?) -> Bool {
        inserted.isEmpty && refined == nil
    }

    /// Replace the dictated span in `current` with `rawRefined`, or return nil if the span was edited or the refinement
    /// is empty.
    public mutating func apply(refined rawRefined: String, to current: String) -> String? {
        trackEdit(to: current)
        let refined = rawRefined.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !refined.isEmpty, let currentRange = range else { return nil }
        if inserted.isEmpty {
            let caret = current.prefix(currentRange.lowerBound).utf16.count
            var dictation = DictationText(base: current, caret: caret)
            dictation.apply(TranscriptEvent(text: refined, isFinal: true, at: 0))
            let updated = dictation.text
            refinedEnd = dictation.end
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
        refinedEnd = String(chars[..<currentRange.lowerBound]).utf16.count + refined.utf16.count
        chars.replaceSubrange(currentRange, with: Array(refined))
        let updated = String(chars)
        lastText = updated
        range = nil
        return updated
    }
}

/// A field's text from Send until dictation's last words are in. The field is disabled meanwhile, so a change that
/// dictation did not write is the system's (iOS accepts its suggestion for the last words), not the operator's.
public struct HeldFieldText: Sendable, Equatable {
    /// What the field should read; nil while no Send waits.
    public private(set) var text: String?

    public init() {}

    /// Send was pressed over `text`.
    public mutating func hold(_ text: String) { self.text = text }

    /// Dictation wrote `text` into the field.
    public mutating func wrote(_ text: String) {
        if self.text != nil { self.text = text }
    }

    public mutating func release() { text = nil }

    /// What to put back in a field that reads `current`; nil when it reads as it should, or no Send waits.
    public func restored(from current: String) -> String? {
        text == current ? nil : text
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
