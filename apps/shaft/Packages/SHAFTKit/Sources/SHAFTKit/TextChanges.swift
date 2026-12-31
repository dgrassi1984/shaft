import Foundation

/// What turns one text into another, line by line and within the lines to the characters that differ: a field that shows
/// the first takes the second without a new text, and the caret stays by the words it was at. Positions are UTF-16, as
/// the system's text views count.
public struct TextChanges {
    public struct Change: Equatable, Sendable {
        /// In the old text.
        public let range: NSRange
        public let text: String
    }

    /// In order, apart from each other.
    public let changes: [Change]
    private let old: [UInt16]
    private static let newline: UInt16 = 10

    public init(from old: String, to new: String) {
        self.old = Array(old.utf16)
        let a = Self.lines(self.old), b = Self.lines(Array(new.utf16))
        var gone = Set<Int>(), came = Set<Int>()
        for change in b.difference(from: a) {
            switch change {
            case .remove(let offset, _, _): gone.insert(offset)
            case .insert(let offset, _, _): came.insert(offset)
            }
        }
        var steps: [Step] = []
        var i = 0, j = 0
        while i < a.count || j < b.count {
            if gone.contains(i) {
                steps.append(Step(kind: .gone, line: a[i]))
                i += 1
            } else if came.contains(j) {
                steps.append(Step(kind: .came, line: b[j]))
                j += 1
            } else {
                steps.append(Step(kind: .kept, line: a[i]))
                i += 1
                j += 1
            }
        }
        Self.joinReplaced(&steps)
        var found: [Change] = []
        var at = 0, n = 0
        while n < steps.count {
            guard steps[n].kind != .kept else {
                at += steps[n].line.count
                n += 1
                continue
            }
            var before: [UInt16] = [], after: [UInt16] = []
            while n < steps.count, steps[n].kind != .kept {
                if steps[n].kind == .gone { before += steps[n].line } else { after += steps[n].line }
                n += 1
            }
            found.append(Self.trimmed(before, after, at: at))
            at += before.count
        }
        changes = found
    }

    /// Where a caret at `position` of the old text is in the new one.
    public func moved(_ position: Int) -> Int {
        var shift = 0
        for change in changes {
            let start = change.range.location, end = change.range.upperBound, length = change.text.utf16.count
            if position < start { break }
            if position == start, !(change.range.length == 0 && comesBefore(change, position)) { break }
            if position < end { return start + shift + min(position - start, length) }
            shift += length - change.range.length
        }
        return position + shift
    }

    /// Whole lines put in just where the caret is, at the start of a line with words: they go above it.
    private func comesBefore(_ change: Change, _ position: Int) -> Bool {
        change.text.utf16.last == Self.newline && position < old.count && old[position] != Self.newline
            && (position == 0 || old[position - 1] == Self.newline)
    }

    private struct Step {
        enum Kind { case kept, gone, came }
        let kind: Kind
        let line: [UInt16]
    }

    /// Lines put in or taken out between equal ones (the empty lines between paragraphs) can as well be told one line
    /// further on or back: they are, where that brings a paragraph's new words next to its old ones.
    private static func joinReplaced(_ steps: inout [Step]) {
        var start = 0
        while start < steps.count {
            let kind = steps[start].kind
            var end = start + 1
            while end < steps.count, steps[end].kind == kind { end += 1 }
            let other: Step.Kind = kind == .gone ? .came : .gone
            let alone = kind != .kept && (start == 0 || steps[start - 1].kind == .kept) && (end == steps.count || steps[end].kind == .kept)
            if alone {
                var moved = steps, from = start, to = end
                while to < moved.count, moved[to].kind == .kept, moved[to].line == moved[from].line {
                    moved.swapAt(from, to)                      // the same line, kept first
                    from += 1
                    to += 1
                }
                if to < moved.count, moved[to].kind == other {
                    steps = moved
                } else {
                    moved = steps
                    from = start
                    to = end
                    while from > 0, moved[from - 1].kind == .kept, moved[from - 1].line == moved[to - 1].line {
                        moved.swapAt(from - 1, to - 1)
                        from -= 1
                        to -= 1
                    }
                    if from > 0, moved[from - 1].kind == other { steps = moved }
                }
            }
            start = end
        }
    }

    /// Each with its line end.
    private static func lines(_ text: [UInt16]) -> [[UInt16]] {
        var lines: [[UInt16]] = [], start = 0
        for (n, unit) in text.enumerated() where unit == newline {
            lines.append(Array(text[start...n]))
            start = n + 1
        }
        if start < text.count { lines.append(Array(text[start...])) }
        return lines
    }

    /// Without what both begin and end with, never cutting a character of two units in half.
    private static func trimmed(_ before: [UInt16], _ after: [UInt16], at: Int) -> Change {
        let most = min(before.count, after.count)
        var head = 0
        while head < most, before[head] == after[head] { head += 1 }
        if head > 0, UTF16.isLeadSurrogate(before[head - 1]) { head -= 1 }
        var tail = 0
        while tail < most - head, before[before.count - 1 - tail] == after[after.count - 1 - tail] { tail += 1 }
        if tail > 0, UTF16.isTrailSurrogate(before[before.count - tail]) { tail -= 1 }
        return Change(range: NSRange(location: at + head, length: before.count - head - tail),
                      text: String(decoding: after[head..<(after.count - tail)], as: UTF16.self))
    }
}
