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

    /// In order, none over another; put in from the last to the first.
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
            changes += Self.runs(before, after, at: lines.at).flatMap(Self.changes)
        }
    }

    // MARK: Where the caret and the selection go

    /// Where a caret at `position` of the old text is in the new one, never within a character.
    public func moved(_ position: Int) -> Int { boundary(shifted(position, .caret)) }

    /// Where a selection is: the same words, with what came between them, and nothing that came at either edge. With none
    /// of them left it is a caret.
    public func moved(_ range: NSRange) -> NSRange {
        guard range.length > 0 else { return NSRange(location: moved(range.location), length: 0) }
        guard let kept = kept(range) else { return NSRange(location: moved(range.location), length: 0) }
        let start = boundary(shifted(kept.location, .start)), end = boundary(shifted(kept.upperBound, .end))
        guard start < end else { return NSRange(location: moved(range.location), length: 0) }
        return NSRange(location: start, length: end - start)
    }

    /// From the first to the last of the words in it that are still there, touched up or not, with the signs beside them;
    /// all of it if it had no words, nil if none is left. What came in place of the others is not what was selected.
    private func kept(_ range: NSRange) -> NSRange? {
        guard old[range.location..<range.upperBound].contains(where: Self.speaks) else { return range }
        var at = range.location, first: Int?, last = at
        func piece(to end: Int) {
            guard at < end, old[at..<end].contains(where: Self.speaks) else { return }
            first = first ?? at
            last = end
        }
        for change in changes where change.word == nil && change.range.location < range.upperBound {
            piece(to: change.range.location)
            at = max(at, change.range.upperBound)
        }
        piece(to: range.upperBound)
        return first.map { NSRange(location: $0, length: last - $0) }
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
            speaks.append(part.contains(where: Self.speaks))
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

    /// Letters and digits together, with the accents on them; anything else by itself, a character of two units whole.
    private static func words(_ text: [UInt16]) -> [Part] {
        var words: [Part] = [], start = 0, joins = false
        for (n, unit) in text.enumerated() {
            let letter = isLetter(unit)
            if n > start, !(letter && joins), !UTF16.isTrailSurrogate(unit) {
                words.append(text[start..<n])
                start = n
            }
            joins = letter
        }
        if start < text.count { words.append(text[start...]) }
        return words
    }

    private static func isLetter(_ unit: UInt16) -> Bool { Unicode.Scalar(unit).map(letters.contains) ?? false }
    /// Also a character of two units, an emoji: no space and no sign.
    private static func speaks(_ unit: UInt16) -> Bool { isLetter(unit) || UTF16.isSurrogate(unit) }

    /// Line by line, as they come, so that a caret stays about where it was; then the lines one has more than the other.
    private static func byLine(_ run: Run) -> [Run] {
        let before = lines(Array(run.before.joined())), after = lines(Array(run.after.joined()))
        guard before.count > 1, after.count > 1 else { return [run] }
        var found: [Run] = [], at = run.at
        for (one, other) in zip(before, after) {
            let one = words(Array(one)), other = words(Array(other))
            found.append(Run(before: one[...], after: other[...], at: at))
            at += one.reduce(0) { $0 + $1.count }
        }
        let paired = min(before.count, after.count)
        if before.count != after.count { found.append(Run(before: before[paired...], after: after[paired...], at: at)) }
        return found
    }

    /// One line too long to compare: so many words of the one with as many of the other, as they come.
    private static func inStretches(_ run: Run) -> [Run] {
        let size = 400
        var found: [Run] = [], before = run.before, after = run.after, at = run.at
        while !before.isEmpty, !after.isEmpty {
            found.append(Run(before: before.prefix(size), after: after.prefix(size), at: at))
            at += before.prefix(size).reduce(0) { $0 + $1.count }
            before = before.dropFirst(size)
            after = after.dropFirst(size)
        }
        if !before.isEmpty || !after.isEmpty { found.append(Run(before: before, after: after, at: at)) }
        return found
    }

    /// Without the parts both begin and end with.
    private static func replaced(_ run: Run) -> Change? {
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
        return Change(range: NSRange(location: at, length: before.reduce(0) { $0 + $1.count }), text: text(after), word: nil)
    }

    /// What a run changes: its words that are only touched up keep their letters, wherever they went, and what is between
    /// two of these is replaced line by line. With too much to compare each line is compared with the one in its place.
    private static func changes(_ run: Run) -> [Change] {
        let before = Array(run.before), after = Array(run.after)
        guard before.count * after.count <= 250_000 else {
            let each = byLine(run)
            return each.count == 1 ? inStretches(run).flatMap(changes) : each.flatMap { runs(Array($0.before), Array($0.after), at: $0.at) }.flatMap(changes)
        }
        var changes: [Change] = [], i = 0, j = 0, at = run.at
        func between(_ a: Int, _ b: Int) {
            guard i < a || j < b else { return }
            changes += byLine(Run(before: before[i..<a], after: after[j..<b], at: at)).compactMap(replaced)
            at += before[i..<a].reduce(0) { $0 + $1.count }
        }
        for pair in alike(before, after) {
            between(pair.before.lowerBound, pair.after.lowerBound)
            let one = before[pair.before.lowerBound], other = after[pair.after.lowerBound]
            if pair.after.count > 1 {
                changes.append(Change(range: NSRange(location: at + other.count, length: 0), text: text(after[pair.after].dropFirst().dropLast()), word: nil))
            } else if pair.before.count > 1 {
                let gone = before[pair.before].dropFirst().dropLast().reduce(0) { $0 + $1.count }
                changes.append(Change(range: NSRange(location: at + one.count, length: gone), text: "", word: nil))
            } else if one != other {
                let (head, tail) = shared(one, other)
                changes.append(Change(range: NSRange(location: at + head, length: one.count - head - tail),
                                      text: text([other.dropFirst(head).dropLast(tail)]), word: at..<(at + one.count)))
            }
            at += before[pair.before].reduce(0) { $0 + $1.count }
            (i, j) = (pair.before.upperBound, pair.after.upperBound)
        }
        between(before.count, after.count)
        return changes
    }

    /// The words of the one that are words of the other, touched up, split in two or put together: in order, and of all the
    /// ways to pair them the one that keeps the most.
    private static func alike(_ old: [Part], _ new: [Part]) -> [(before: Range<Int>, after: Range<Int>)] {
        let width = new.count + 1
        guard !old.isEmpty, !new.isEmpty else { return [] }
        let spoken = new.map { $0.contains(where: isLetter) }
        // What is kept at best from here on, and with what step.
        var best = [Int](repeating: 0, count: (old.count + 1) * width), step = [(Int, Int)](repeating: (0, 0), count: best.count)
        /// How many parts of `parts`, from `n`, are `word` with something put in it.
        func split(_ word: Part, _ parts: [Part], _ n: Int) -> Int? {
            guard parts[n].count < word.count, word.starts(with: parts[n]) else { return nil }
            let rest = word.dropFirst(parts[n].count)
            return (3...5).first { n + $0 <= parts.count && parts[n + $0 - 1] == rest }
        }
        for i in old.indices.reversed() {
            let one = old[i], speaks = one.contains(where: isLetter)
            for j in new.indices.reversed() {
                let here = i * width + j
                func take(_ kept: Int, _ a: Int, _ b: Int) {
                    let all = kept + best[here + a * width + b]
                    if all > best[here] { (best[here], step[here]) = (all, (a, b)) }
                }
                take(0, 1, 0)
                take(0, 0, 1)
                guard speaks, spoken[j] else { continue }
                let (head, tail) = shared(one, new[j]), longer = max(one.count, new[j].count)
                if (head + tail) * 2 >= longer { take((head + tail) * 2 - longer + 1, 1, 1) }
                if let parts = split(one, new, j) { take(one.count, 1, parts) }
                if let parts = split(new[j], old, i) { take(new[j].count, parts, 1) }
            }
        }
        var pairs: [(before: Range<Int>, after: Range<Int>)] = [], i = 0, j = 0
        while i < old.count, j < new.count, best[i * width + j] > 0 {
            let (a, b) = step[i * width + j]
            if a > 0, b > 0 { pairs.append((i..<(i + a), j..<(j + b))) }
            (i, j) = (i + a, j + b)
        }
        return pairs
    }

    /// How much of two words is the same at their beginning, and at their end after that.
    private static func shared(_ one: Part, _ other: Part) -> (head: Int, tail: Int) {
        let most = min(one.count, other.count)
        var head = 0, tail = 0
        while head < most, one[one.startIndex + head] == other[other.startIndex + head] { head += 1 }
        while tail < most - head, one[one.endIndex - 1 - tail] == other[other.endIndex - 1 - tail] { tail += 1 }
        return (head, tail)
    }

    private static func text(_ parts: some Sequence<Part>) -> String { String(decoding: Array(parts.joined()), as: UTF16.self) }
}
