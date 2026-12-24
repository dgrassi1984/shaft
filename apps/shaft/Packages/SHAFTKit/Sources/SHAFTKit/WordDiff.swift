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
        // Bound the work of CollectionDifference for long, unrelated paragraphs.
        guard old.count <= 1_000, new.count <= 1_000 else { return whole }
        var removed: Set<Int> = []
        var added: Set<Int> = []
        for change in new.map({ Array($0.utf8) }).difference(from: old.map({ Array($0.utf8) })) {
            switch change {
            case .remove(let offset, _, _): removed.insert(offset)
            case .insert(let offset, _, _): added.insert(offset)
            }
        }

        // Shared spaces and punctuation alone make a full rewrite look like a string of tiny edits.
        let oldWords = old.indices.filter { old[$0].first.map(isWord) == true }
        let newWordCount = new.count { $0.first.map(isWord) == true }
        let sharedWords = oldWords.count { !removed.contains($0) }
        if sharedWords * 4 < max(oldWords.count, newWordCount) { return whole }

        var result: [Run] = []
        func append(_ kind: Kind, _ token: String) {
            if let last = result.indices.last, result[last].kind == kind {
                result[last].text += token
            } else {
                result.append(Run(kind, token))
            }
        }
        var i = 0
        var j = 0
        while i < old.count || j < new.count {
            if removed.contains(i) {
                append(.removed, old[i])
                i += 1
            } else if added.contains(j) {
                append(.added, new[j])
                j += 1
            } else {
                append(.same, old[i])
                i += 1
                j += 1
            }
        }
        return result
    }

    private static func isWord(_ character: Character) -> Bool {
        character.isLetter || character.isNumber
    }

    private static func tokens(_ text: String) -> [String] {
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
