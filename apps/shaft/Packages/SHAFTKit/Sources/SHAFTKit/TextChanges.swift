import Foundation

/// What turns one text into another, line by line and within a changed line word by word: a field that shows the first
/// takes the second without a new text, the caret stays by the words it was at, and what is selected stays the same words.
/// Positions are UTF-16, as the system's text views count.
public struct TextChanges {
    public struct Change: Equatable, Sendable {
        /// In the old text.
        public let range: NSRange
        public let text: String
        /// The word this only touches up (an accent, a plural), in the old text.
        let word: Range<Int>?
    }

    /// In order, apart from each other.
    public private(set) var changes: [Change] = []
    private let old: [UInt16]
    private let new: NSString

    private typealias Part = ArraySlice<UInt16>
    private static let newline: UInt16 = 10, carriageReturn: UInt16 = 13
    private static let letters = CharacterSet.alphanumerics.union(.nonBaseCharacters)
    /// Comparing takes as long as there are parts times those that differ, at worst as the parts of the one times those of
    /// the other (all in another order): with more, they are told as one change.
    private static let most = (usual: 10_000_000, worst: 50_000_000)

    public init(from old: String, to new: String) {
        self.old = Array(old.utf16)
        self.new = new as NSString
        for lines in Self.runs(Self.lines(self.old), Self.lines(Array(new.utf16)), at: 0) {
            let before = Self.words(Array(lines.before.joined())), after = Self.words(Array(lines.after.joined()))
            changes += Self.runs(before, after, at: lines.at).compactMap(Self.change)
        }
    }

    // MARK: Where the caret and the selection go

    /// Where a caret at `position` of the old text is in the new one, never within a character.
    public func moved(_ position: Int) -> Int { boundary(shifted(position, .caret)) }

    /// Where a selection is: the same words, with what came between them, and nothing that came at either edge. With none
    /// of them left it is a caret.
    public func moved(_ range: NSRange) -> NSRange {
        guard range.length > 0 else { return NSRange(location: moved(range.location), length: 0) }
        let start = boundary(shifted(range.location, .start)), end = boundary(shifted(range.upperBound, .end))
        guard start < end else { return NSRange(location: moved(range.location), length: 0) }
        return NSRange(location: start, length: end - start)
    }

    private enum Side { case caret, start, end }

    private func shifted(_ position: Int, _ side: Side) -> Int {
        var shift = 0
        for change in changes {
            let start = change.range.location, end = change.range.upperBound, length = change.text.utf16.count
            if position < start { break }
            switch side {
            case .caret:
                if position == start, !(start == end && comesBefore(change, position)) { return position + shift }
                if position < end { return start + shift + min(position - start, length) }
            case .start:
                if let word = change.word, position < word.upperBound, position <= start { return position + shift }
                if position < end { return start + shift + length }
            case .end:
                if let word = change.word, position > word.lowerBound {
                    if position <= end { return start + shift + length }
                } else if position <= end {
                    return start + shift
                }
            }
            shift += length - change.range.length
        }
        return position + shift
    }

    /// Whole lines put in just where the caret is, at the start of a line with words: they go above it.
    private func comesBefore(_ change: Change, _ position: Int) -> Bool {
        change.text.utf16.last == Self.newline && position < old.count && old[position] != Self.newline
            && (position == 0 || old[position - 1] == Self.newline)
    }

    /// After the character it falls within, but before a line end of two.
    private func boundary(_ at: Int) -> Int {
        guard at > 0, at < new.length else { return at }
        if new.character(at: at) == Self.newline, new.character(at: at - 1) == Self.carriageReturn { return at - 1 }
        let character = new.rangeOfComposedCharacterSequence(at: at)
        return character.location < at ? character.upperBound : at
    }

    // MARK: Comparing

    private struct Run {
        var before: ArraySlice<Part>, after: ArraySlice<Part>
        let at: Int
    }

    /// Where the parts of the two differ.
    private static func runs(_ old: [Part], _ new: [Part], at start: Int) -> [Run] {
        var runs: [Run] = [], at = start, i = 0, j = 0
        for (a, b) in matches(old, new) + [(old.count, new.count)] {
            if i < a || j < b { runs.append(Run(before: old[i..<a], after: new[j..<b], at: at)) }
            at += old[i..<a].reduce(0) { $0 + $1.count }
            guard a < old.count, b < new.count else { break }
            // The same but for its line end.
            if old[a] != new[b] { runs.append(Run(before: old[a...a], after: new[b...b], at: at)) }
            at += old[a].count
            (i, j) = (a + 1, b + 1)
        }
        return runs
    }

    /// The parts that are the same in both, in order: what both begin and end with, then those there once in each, and
    /// between two of these what is left. Spaces and empty lines are everywhere, and hold nothing in its place.
    private static func matches(_ old: [Part], _ new: [Part]) -> [(Int, Int)] {
        // Told apart by number: quicker to compare than their text.
        var numbers: [Part: Int] = [:], speaks: [Bool] = []
        func number(_ part: Part) -> Int {
            // The server writes every line end one way: that changes no line.
            let line = part.last == newline ? part.dropLast() : part
            let part = line.last == carriageReturn ? line.dropLast() + [newline] : part
            if let number = numbers[part] { return number }
            numbers[part] = speaks.count
            speaks.append(part.contains(where: isLetter))
            return speaks.count - 1
        }
        let x = old.map(number), y = new.map(number)

        func between(_ a: Range<Int>, _ b: Range<Int>, anchored: Bool) -> [(Int, Int)] {
            var head = 0, tail = 0
            let shorter = min(a.count, b.count)
            while head < shorter, x[a.lowerBound + head] == y[b.lowerBound + head] { head += 1 }
            while tail < shorter - head, x[a.upperBound - 1 - tail] == y[b.upperBound - 1 - tail] { tail += 1 }
            let i = (a.lowerBound + head)..<(a.upperBound - tail), j = (b.lowerBound + head)..<(b.upperBound - tail)
            var inner: [(Int, Int)] = []
            if anchored {
                inner = differing(i.filter { speaks[x[$0]] }, j.filter { speaks[y[$0]] })
            } else {
                var from = (i.lowerBound, j.lowerBound)
                for anchor in once(i, j) + [(i.upperBound, j.upperBound)] {
                    inner += between(from.0..<anchor.0, from.1..<anchor.1, anchored: true)
                    if anchor.0 < i.upperBound { inner.append(anchor) }
                    from = (anchor.0 + 1, anchor.1 + 1)
                }
            }
            return (0..<head).map { (a.lowerBound + $0, b.lowerBound + $0) } + inner
                + (0..<tail).map { (i.upperBound + $0, j.upperBound + $0) }
        }

        /// The most of those there once in each that come in the same order in both.
        func once(_ a: Range<Int>, _ b: Range<Int>) -> [(Int, Int)] {
            var here = [Int](repeating: 0, count: speaks.count), there = here, place = here
            for n in a { here[x[n]] += 1 }
            for n in b { there[y[n]] += 1; place[y[n]] = n }
            let pairs = a.filter { speaks[x[$0]] && here[x[$0]] == 1 && there[x[$0]] == 1 }.map { ($0, place[x[$0]]) }
            var ends: [Int] = [], previous = [Int?](repeating: nil, count: pairs.count)
            for (n, pair) in pairs.enumerated() {
                var low = 0, high = ends.count
                while low < high {
                    let middle = (low + high) / 2
                    if pairs[ends[middle]].1 < pair.1 { low = middle + 1 } else { high = middle }
                }
                previous[n] = low > 0 ? ends[low - 1] : nil
                if low == ends.count { ends.append(n) } else { ends[low] = n }
            }
            var longest: [(Int, Int)] = [], n = ends.last
            while let at = n {
                longest.append(pairs[at])
                n = previous[at]
            }
            return longest.reversed()
        }

        func differing(_ a: [Int], _ b: [Int]) -> [(Int, Int)] {
            guard !a.isEmpty, !b.isEmpty else { return [] }
            var counts: [Int: Int] = [:]
            for n in a { counts[x[n], default: 0] += 1 }
            for n in b { counts[y[n], default: 0] -= 1 }
            let differ = counts.values.reduce(0) { $0 + abs($1) }
            guard differ < a.count + b.count, (a.count + b.count) * differ <= most.usual, a.count * b.count <= most.worst else { return [] }
            var gone = Set<Int>(), came = Set<Int>()
            for change in b.map({ y[$0] }).difference(from: a.map { x[$0] }) {
                switch change {
                case .remove(let offset, _, _): gone.insert(offset)
                case .insert(let offset, _, _): came.insert(offset)
                }
            }
            return Array(zip(a.indices.filter { !gone.contains($0) }.map { a[$0] }, b.indices.filter { !came.contains($0) }.map { b[$0] }))
        }

        return between(0..<x.count, 0..<y.count, anchored: false)
    }

    /// Each with its line end.
    private static func lines(_ text: [UInt16]) -> [Part] {
        var lines: [Part] = [], start = 0
        for (n, unit) in text.enumerated() where unit == newline {
            lines.append(text[start...n])
            start = n + 1
        }
        if start < text.count { lines.append(text[start...]) }
        return lines
    }

    /// Letters and digits together, with the accents on them; anything else by itself.
    private static func words(_ text: [UInt16]) -> [Part] {
        var words: [Part] = [], start = 0, joins = false
        for (n, unit) in text.enumerated() {
            let letter = isLetter(unit)
            if n > start, !(letter && joins) {
                words.append(text[start..<n])
                start = n
            }
            joins = letter
        }
        if start < text.count { words.append(text[start...]) }
        return words
    }

    /// Also half of a character of two.
    private static func isLetter(_ unit: UInt16) -> Bool { Unicode.Scalar(unit).map { letters.contains($0) } ?? true }

    /// Without the parts both begin and end with; of a word that is only touched up, without its letters that stay, never
    /// cutting a character of two units in half.
    private static func change(_ run: Run) -> Change? {
        var before = run.before, after = run.after, at = run.at
        while let one = before.first, one == after.first {
            at += one.count
            before.removeFirst()
            after.removeFirst()
        }
        while let one = before.last, one == after.last {
            before.removeLast()
            after.removeLast()
        }
        guard !before.isEmpty || !after.isEmpty else { return nil }
        let one = Array(before.joined()), other = Array(after.joined())
        if before.count == 1, after.count == 1, one.contains(where: isLetter), other.contains(where: isLetter) {
            var head = zip(one, other).prefix { $0 == $1 }.count
            if head > 0, UTF16.isLeadSurrogate(one[head - 1]) { head -= 1 }
            var tail = min(zip(one.reversed(), other.reversed()).prefix { $0 == $1 }.count, min(one.count, other.count) - head)
            if tail > 0, UTF16.isTrailSurrogate(one[one.count - tail]) { tail -= 1 }
            if (head + tail) * 2 >= max(one.count, other.count) {
                return Change(range: NSRange(location: at + head, length: one.count - head - tail),
                              text: String(decoding: other[head..<(other.count - tail)], as: UTF16.self), word: at..<(at + one.count))
            }
        }
        return Change(range: NSRange(location: at, length: one.count), text: String(decoding: other, as: UTF16.self), word: nil)
    }
}
