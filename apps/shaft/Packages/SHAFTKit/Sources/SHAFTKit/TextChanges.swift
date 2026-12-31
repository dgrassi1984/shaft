import Foundation

/// What turns one text into another, line by line and within a changed line word by word: a field that shows the first
/// takes the second without a new text, and the caret stays by the words it was at. Positions are UTF-16, as the system's
/// text views count.
public struct TextChanges {
    public struct Change: Equatable, Sendable {
        /// In the old text.
        public let range: NSRange
        public let text: String
    }

    /// In order, apart from each other.
    public let changes: [Change]
    private let old: [UInt16]
    private let new: NSString
    private static let newline: UInt16 = 10
    /// Comparing takes as long as there are parts times those that differ, at worst as the parts of the one times those of
    /// the other (all in another order): with more, they are told as one change.
    private static let most = (usual: 10_000_000, worst: 50_000_000)

    public init(from old: String, to new: String) {
        self.old = Array(old.utf16)
        self.new = new as NSString
        var found: [Change] = []
        for lines in Self.runs(Self.lines(self.old), Self.lines(Array(new.utf16)), at: 0) {
            for words in Self.runs(Self.words(lines.before), Self.words(lines.after), at: lines.at) {
                found.append(Self.trimmed(words.before, words.after, at: words.at))
            }
        }
        changes = found
    }

    private struct Run {
        var before: [UInt16] = [], after: [UInt16] = []
        let at: Int
    }

    /// Where the parts of the two differ.
    private static func runs(_ old: [[UInt16]], _ new: [[UInt16]], at start: Int) -> [Run] {
        var head = 0, tail = 0
        let shorter = min(old.count, new.count)
        while head < shorter, old[head] == new[head] { head += 1 }
        while tail < shorter - head, old[old.count - 1 - tail] == new[new.count - 1 - tail] { tail += 1 }
        let a = Array(old[head..<(old.count - tail)]), b = Array(new[head..<(new.count - tail)])
        var at = start + old[..<head].reduce(0) { $0 + $1.count }
        guard !a.isEmpty || !b.isEmpty else { return [] }
        // Told apart by number: quicker to compare than their text.
        var numbers: [[UInt16]: Int] = [:], counts: [Int] = []
        func number(_ part: [UInt16], _ step: Int) -> Int {
            let number = numbers[part] ?? counts.count
            if number == counts.count {
                numbers[part] = number
                counts.append(0)
            }
            counts[number] += step
            return number
        }
        let x = a.map { number($0, 1) }, y = b.map { number($0, -1) }
        let differ = counts.reduce(0) { $0 + abs($1) }
        guard (a.count + b.count) * differ <= most.usual, a.count * b.count <= most.worst else {
            return [Run(before: Array(a.joined()), after: Array(b.joined()), at: at)]
        }
        var gone = Set<Int>(), came = Set<Int>()
        for change in y.difference(from: x) {
            switch change {
            case .remove(let offset, _, _): gone.insert(offset)
            case .insert(let offset, _, _): came.insert(offset)
            }
        }
        var steps: [Step] = []
        var i = 0, j = 0
        while i < a.count || j < b.count {
            if gone.contains(i) {
                steps.append(Step(kind: .gone, part: a[i]))
                i += 1
            } else if came.contains(j) {
                steps.append(Step(kind: .came, part: b[j]))
                j += 1
            } else {
                steps.append(Step(kind: .kept, part: a[i]))
                i += 1
                j += 1
            }
        }
        joinReplaced(&steps)
        var runs: [Run] = []
        var n = 0
        while n < steps.count {
            guard steps[n].kind != .kept else {
                at += steps[n].part.count
                n += 1
                continue
            }
            var run = Run(at: at)
            while n < steps.count, steps[n].kind != .kept {
                if steps[n].kind == .gone { run.before += steps[n].part } else { run.after += steps[n].part }
                n += 1
            }
            runs.append(run)
            at += run.before.count
        }
        return runs
    }

    /// Where a caret at `position` of the old text is in the new one, never within a character.
    public func moved(_ position: Int) -> Int {
        let at = shifted(position)
        guard at > 0, at < new.length else { return at }
        let start = new.rangeOfComposedCharacterSequence(at: at).location
        let inLineEnd = start > 0 && new.character(at: start) == Self.newline && new.character(at: start - 1) == 13     // CR LF
        return inLineEnd ? start - 1 : start
    }

    private func shifted(_ position: Int) -> Int {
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
        let part: [UInt16]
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
                while to < moved.count, moved[to].kind == .kept, moved[to].part == moved[from].part {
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
                    while from > 0, moved[from - 1].kind == .kept, moved[from - 1].part == moved[to - 1].part {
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

    /// Letters and digits together, anything else by itself.
    private static func words(_ text: [UInt16]) -> [[UInt16]] {
        var words: [[UInt16]] = [], joins = false
        for unit in text {
            let letter = Unicode.Scalar(unit).map(CharacterSet.alphanumerics.contains) ?? true     // half of a character
            if letter, joins { words[words.count - 1].append(unit) } else { words.append([unit]) }
            joins = letter
        }
        return words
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
