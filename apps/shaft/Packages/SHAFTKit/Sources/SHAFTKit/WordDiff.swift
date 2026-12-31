import Foundation

public enum WordDiff {
    public enum Kind: Sendable { case same, removed, added }

    public struct Run: Equatable, Sendable {
        public var kind: Kind
        public var text: String

        public init(_ kind: Kind, _ text: String) {
            self.kind = kind
            self.text = text
        }
    }

    /// The original paragraph is the runs without additions. The revised one is the runs without removals.
    public static func runs(before: String, after: String) -> [Run] {
        if before.utf8.elementsEqual(after.utf8) { return before.isEmpty ? [] : [Run(.same, before)] }
        let whole = [Run(.removed, before), Run(.added, after)].filter { !$0.text.isEmpty }
        let old = tokens(before)
        let new = tokens(after)
        guard old.count <= 20_000, new.count <= 20_000,
              let (removed, added) = steps(from: old.map { Array($0.utf8) }, to: new.map { Array($0.utf8) },
                                           limit: 1_000) else { return whole }

        var pieces: [(kind: Kind, text: String)] = []
        var i = 0
        var j = 0
        while i < old.count || j < new.count {
            if removed.contains(i) {
                pieces.append((.removed, old[i]))
                i += 1
            } else if added.contains(j) {
                pieces.append((.added, new[j]))
                j += 1
            } else {
                pieces.append((.same, old[i]))
                i += 1
                j += 1
            }
        }

        var result: [Run] = []
        func append(_ kind: Kind, _ text: String) {
            if text.isEmpty { return }
            if let last = result.indices.last, result[last].kind == kind {
                result[last].text += text
            } else {
                result.append(Run(kind, text))
            }
        }
        for stretch in stretches(pieces) {
            for pair in stretch.pairs {
                for run in runs(before: pair.gone.map { pieces[$0].text }.joined(),
                                after: pair.came.map { pieces[$0].text }.joined()) { append(run.kind, run.text) }
            }
            if !stretch.pairs.isEmpty { continue }
            let part = pieces[stretch.range]
            guard stretch.whole else {
                for piece in joined(part) { append(piece.kind, piece.text) }
                continue
            }
            var gone = part.filter { $0.kind != .added }.map(\.text)
            var came = part.filter { $0.kind != .removed }.map(\.text)
            var space = ""
            if let last = gone.last, let other = came.last, last.utf8.elementsEqual(other.utf8),        // == takes some spaces for others
               last.allSatisfy(\.isWhitespace) {
                space = last
                gone.removeLast()
                came.removeLast()
            }
            append(.removed, gone.joined())
            append(.added, came.joined())
            append(.same, space)
        }
        return result
    }

    struct Stretch {
        var range: Range<Int>
        var whole: Bool
        /// As many sentences on both sides, though the words kept do not meet where they start: each is to be compared
        /// with its own. The places of its pieces.
        var pairs: [(gone: [Int], came: [Int])] = []
    }

    /// What is shown together, in order. Words are marked one by one only in a sentence that changed little: at most two
    /// went and two came, or some only came, or only went, in one place. Any other changed sentence is shown whole, as it
    /// was and then as it is; and so is the whole text, when fewer than a quarter of its words stay. The document editor
    /// (Editor/src/word-diff.js) and the server (doc_comments.word_diff) have the same rule, held together by
    /// Editor/cases/word-diff.json.
    static func stretches(_ pieces: [(kind: Kind, text: String)]) -> [Stretch] {
        if pieces.isEmpty { return [] }
        if replaced(pieces[...]) { return [Stretch(range: pieces.indices, whole: true)] }
        // A sentence of one version stands against one of the other where both start at once; one that was split or
        // joined stands with its parts.
        let before = sentenceStarts(pieces.filter { $0.kind != .added }.map(\.text).joined())
        let after = sentenceStarts(pieces.filter { $0.kind != .removed }.map(\.text).joined())
        var out: [Stretch] = []
        var start = 0, i = 0, j = 0
        var gone: [[Int]] = [], came: [[Int]] = []              // the pieces of each sentence, before and after
        func close(_ end: Int) {
            if end > start {
                out.append(Stretch(range: start..<end, whole: !changedLittle(pieces[start..<end]),
                                   pairs: gone.count > 1 && gone.count == came.count
                                       ? zip(gone, came).map { ($0, $1) } : []))
            }
            start = end
            gone = []
            came = []
        }
        for (index, piece) in pieces.enumerated() {
            if before.contains(i), after.contains(j) { close(index) }
            if piece.kind != .added {
                if gone.isEmpty || before.contains(i) { gone.append([]) }
                gone[gone.count - 1].append(index)
                i += piece.text.utf16.count
            }
            if piece.kind != .removed {
                if came.isEmpty || after.contains(j) { came.append([]) }
                came[came.count - 1].append(index)
                j += piece.text.utf16.count
            }
        }
        close(pieces.count)
        return out
    }

    private static func replaced(_ pieces: ArraySlice<(kind: Kind, text: String)>) -> Bool {
        let (kept, gone, came, _) = counted(pieces)
        return gone > 0 && came > 0 && kept * 4 < kept + min(gone, came)
    }

    private static func changedLittle(_ pieces: ArraySlice<(kind: Kind, text: String)>) -> Bool {
        let (_, gone, came, places) = counted(pieces)
        return gone <= 2 && came <= 2 || (gone == 0 || came == 0) && places == 1
    }

    /// How many words stay, went and came, and in how many places, with words kept between them. Words joined by hyphens
    /// are one, and one that changed in part has changed.
    private static func counted(_ slice: ArraySlice<(kind: Kind, text: String)>)
        -> (kept: Int, gone: Int, came: Int, places: Int) {
        let pieces = Array(slice)
        let counts = pieces.map { compound.numberOfMatches(in: $0.text, range: NSRange($0.text.startIndex..., in: $0.text)) }
        var changed: Set<Int> = []
        var kept = 0
        func side(_ kind: Kind) -> Int {
            var total = 0
            var word: [Int] = []
            var hyphen = false
            func close() {
                if word.isEmpty { return }
                let count = word.reduce(1) { $0 + counts[$1] - 1 }
                if word.contains(where: { pieces[$0].kind == kind }) {
                    total += count
                    changed.formUnion(word)
                } else if kind == .removed, changed.isDisjoint(with: word) {
                    kept += count
                }
                word = []
            }
            for (index, piece) in pieces.enumerated() where piece.kind == .same || piece.kind == kind {
                if counts[index] == 0, !word.isEmpty, !hyphen, piece.text == "-" {
                    hyphen = true
                    continue
                }
                if !hyphen || counts[index] == 0 { close() }
                if counts[index] > 0 { word.append(index) }
                hyphen = false
            }
            close()
            return total
        }
        let came = side(.added), gone = side(.removed)          // the text after first: what it changes is not kept
        var places = 0
        var inside = false
        for (index, piece) in pieces.enumerated() where counts[index] > 0 {
            let change = piece.kind != .same || changed.contains(index)
            if change, !inside { places += 1 }
            inside = change
        }
        return (kept, gone, came, places)
    }

    /// Within a word, or between two.
    static func isBetween(_ text: String) -> Bool {
        text.allSatisfy { $0.isWhitespace || $0 == "'" || $0 == "’" || $0 == "-" }
    }

    /// Changes with only a space, an apostrophe or a hyphen kept between them as one: what went, then what came, never in
    /// turns.
    private static func joined(_ pieces: ArraySlice<(kind: Kind, text: String)>) -> [(kind: Kind, text: String)] {
        var out: [(kind: Kind, text: String)] = []
        var run: [(kind: Kind, text: String)] = []
        func close() {
            let end = (run.lastIndex { $0.kind != .same } ?? -1) + 1
            let changes = run[..<end]
            if changes.contains(where: { $0.kind == .removed }), changes.contains(where: { $0.kind == .added }) {
                out.append((.removed, changes.filter { $0.kind != .added }.map(\.text).joined()))
                out.append((.added, changes.filter { $0.kind != .removed }.map(\.text).joined()))
            } else {
                out += changes
            }
            out += run[end...]
            run = []
        }
        for piece in pieces {
            if piece.kind != .same || !run.isEmpty && isBetween(piece.text) {
                run.append(piece)
            } else {
                close()
                out.append(piece)
            }
        }
        close()
        return out
    }

    /// Where a line or a sentence starts, in UTF-16. A full stop after an initial or a shortened word ends none, nor
    /// does any sign that a small letter follows.
    private static func sentenceStarts(_ text: String) -> Set<Int> {
        let whole = NSRange(text.startIndex..., in: text)
        var starts: Set<Int> = [0]
        for match in line.matches(in: text, range: whole) { starts.insert(NSMaxRange(match.range)) }
        for match in sentenceEnd.matches(in: text, range: whole) {
            guard let before = Range(match.range(at: 1), in: text), let sign = Range(match.range(at: 2), in: text),
                  let end = Range(match.range, in: text)?.upperBound else { continue }
            let word = text[before].filter(\.isLetter).lowercased()
            let last = text[before].split(omittingEmptySubsequences: false, whereSeparator: { "'’".contains($0) }).last?.filter(\.isLetter).lowercased() ?? ""
            if text[sign] == ".", shortened.contains(last) || word.count == 1 && word.allSatisfy(\.isASCII) { continue }
            if text[end...].first(where: { !openers.contains($0) })?.isLowercase != true { starts.insert(NSMaxRange(match.range)) }
        }
        return starts
    }

    private static let compound = try! NSRegularExpression(
        pattern: #"[\p{L}\p{N}_\u0300-\u036f]+(?:-[\p{L}\p{N}_\u0300-\u036f]+)*"#)
    private static let line = try! NSRegularExpression(pattern: #"\n\s*"#)
    private static let sentenceEnd = try! NSRegularExpression(
        pattern: #"([^\s.!?…]{0,12})(?<![.!?…])([.!?…]+)(?:[)\]"'»”’*_~`]|\[\^[^\]\s]{1,60}\])*\s+"#)
    private static let openers: Set<Character> = ["«", "“", "‘", "\"", "'", "(", "[", "*", "_", "~", "`"]
    private static let shortened: Set<String> = [
        "art", "avv", "cap", "cfr", "dott", "dr", "es", "fig", "ing", "mr", "mrs", "ms", "nr", "pag", "pagg", "prof",
        "sig", "sigg", "st", "tab", "vol", "vs",
    ]

    /// The offsets removed from `old` and added in `new`. Nil when what is left between their common start and end is
    /// longer than `limit` on either side, for the work grows with its square. Of several ways to pair the same tokens
    /// it takes the one the editor and the server take, so that the same words are marked: CollectionDifference does not.
    static func steps<Token: Hashable>(from old: [Token], to new: [Token],
                                       limit: Int) -> (removed: Set<Int>, added: Set<Int>)? {
        var start = 0
        while start < old.count, start < new.count, old[start] == new[start] { start += 1 }
        var end = 0
        while end < old.count - start, end < new.count - start,
              old[old.count - 1 - end] == new[new.count - 1 - end] { end += 1 }
        let left = Array(old[start..<(old.count - end)])
        let right = Array(new[start..<(new.count - end)])
        guard left.count <= limit, right.count <= limit else { return nil }
        var numbers: [Token: Int32] = [:]
        func number(_ token: Token) -> Int32 {
            if let known = numbers[token] { return known }
            numbers[token] = Int32(numbers.count)
            return Int32(numbers.count - 1)
        }
        let a = left.map(number), b = right.map(number)
        // How many tokens the rest of each side has in common, from every pair of places.
        let width = b.count + 1
        let common = [Int32](unsafeUninitializedCapacity: (a.count + 1) * width) { table, count in
            table.initialize(repeating: 0)
            count = table.count
            for i in stride(from: a.count - 1, through: 0, by: -1) {
                for j in stride(from: b.count - 1, through: 0, by: -1) {
                    table[i * width + j] = a[i] == b[j] ? table[(i + 1) * width + j + 1] + 1
                        : max(table[(i + 1) * width + j], table[i * width + j + 1])
                }
            }
        }
        var removed: Set<Int> = []
        var added: Set<Int> = []
        var i = 0, j = 0
        while i < a.count || j < b.count {
            if i < a.count, j < b.count, a[i] == b[j] {
                i += 1
                j += 1
            } else if j == b.count || i < a.count && common[(i + 1) * width + j] >= common[i * width + j + 1] {
                removed.insert(start + i)
                i += 1
            } else {
                added.insert(start + j)
                j += 1
            }
        }
        return (removed, added)
    }

    static func isWord(_ character: Character) -> Bool {
        character.isLetter || character.isNumber || character == "_"
    }

    static func tokens(_ text: String) -> [String] {
        var result: [String] = []
        var start = text.startIndex
        var previous: Character?
        for index in text.indices {
            let character = text[index]
            if let previous, !(isWord(previous) && isWord(character) || previous.isWhitespace && character.isWhitespace) {
                result.append(String(text[start..<index]))
                start = index
            }
            previous = character
        }
        if start != text.endIndex { result.append(String(text[start...])) }
        return result
    }
}
