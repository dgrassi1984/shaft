import Foundation

public struct QuickOpenItem: Identifiable, Equatable, Sendable {
    public enum Kind: String, Sendable { case chat, document, artifact, meeting, place }

    public let id: String
    public let kind: Kind
    public let title: String
    public let detail: String
    public let date: Date?

    public init(id: String, kind: Kind, title: String, detail: String, date: Date?) {
        self.id = id
        self.kind = kind
        self.title = title
        self.detail = detail
        self.date = date
    }
}

public enum QuickOpen {
    /// Rank each hit once, before sorting. The weakest word decides the rank of a multi-word match.
    public static func matches(_ query: String, in items: [QuickOpenItem], recent: [String] = [],
                               limit: Int = 50) -> [QuickOpenItem] {
        guard limit > 0 else { return [] }
        let words = folded(query).split(whereSeparator: \.isWhitespace).map(String.init)
        let phrase = words.joined(separator: " ")
        var positions: [String: Int] = [:]
        for (index, id) in recent.enumerated() where positions[id] == nil {
            positions[id] = index
        }

        let hits = items.compactMap { item -> Hit? in
            let title = folded(item.title)
            guard let rank = rank(item, title: title, words: words, phrase: phrase) else { return nil }
            return Hit(item: item, title: title, rank: rank, recent: positions[item.id] ?? Int.max)
        }
        return hits.sorted(by: precedes).prefix(limit).map(\.item)
    }

    private struct Hit {
        let item: QuickOpenItem
        let title: String
        let rank: Int
        let recent: Int
    }

    private static func precedes(_ a: Hit, _ b: Hit) -> Bool {
        if a.rank != b.rank { return a.rank < b.rank }
        if a.recent != b.recent { return a.recent < b.recent }
        if a.item.date != b.item.date {
            guard let left = a.item.date else { return false }
            guard let right = b.item.date else { return true }
            return left > right
        }
        if a.title != b.title { return a.title < b.title }
        return a.item.id < b.item.id
    }

    private static func folded(_ text: String) -> String {
        text.folding(options: [.caseInsensitive, .diacriticInsensitive], locale: Locale(identifier: "en_US_POSIX"))
    }

    private static func rank(_ item: QuickOpenItem, title: String, words: [String], phrase: String) -> Int? {
        if words.isEmpty || title == phrase { return 0 }
        if title.hasPrefix(phrase) { return 1 }

        let detail = folded(item.detail)
        var starts: [String]?
        var weakest = 2
        for word in words {
            if title.contains(word) {
                if starts == nil { starts = wordStarts(in: item.title) }
                if starts?.contains(where: { $0.hasPrefix(word) }) != true {
                    weakest = max(weakest, 3)
                }
            } else if detail.contains(word) {
                weakest = max(weakest, 4)
            } else if isSubsequence(word, of: title) {
                weakest = max(weakest, 5)
            } else {
                return nil
            }
        }
        return weakest
    }

    /// Keep the original case while finding boundaries, including camel humps and acronym ends.
    private static func wordStarts(in title: String) -> [String] {
        var starts: [String] = []
        var previous: Character?
        for index in title.indices {
            let character = title[index]
            let nextIndex = title.index(after: index)
            let nextIsLower = nextIndex != title.endIndex && title[nextIndex].isLowercase
            if previous == nil || previous?.isLetter == false && previous?.isNumber == false
                || character.isUppercase && (previous?.isLowercase == true
                    || previous?.isUppercase == true && nextIsLower) {
                starts.append(folded(String(title[index...])))
            }
            previous = character
        }
        return starts
    }

    private static func isSubsequence(_ word: String, of title: String) -> Bool {
        var index = word.startIndex
        for character in title where character == word[index] {
            index = word.index(after: index)
            if index == word.endIndex { return true }
        }
        return false
    }
}
