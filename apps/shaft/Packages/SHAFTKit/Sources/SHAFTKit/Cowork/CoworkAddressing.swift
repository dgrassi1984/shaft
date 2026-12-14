import Foundation

/// Finds a spoken name near either end of a transcript. Times are seconds on the voice clock.
public struct CoworkAddressing: Sendable {
    private let spellings: Set<String>
    private let fuzzySpellings: Set<String>
    private let followUpS: TimeInterval

    public init(names: [String], acceptedSpellings: [String] = [], followUpS: TimeInterval = 8) {
        let foldedNames = names.map(Self.fold)
        spellings = Set(foldedNames + acceptedSpellings.map(Self.fold))
        fuzzySpellings = Set(foldedNames.filter { $0.filter(\.isLetter).count >= 6 }.flatMap(Self.variants))
        self.followUpS = followUpS
    }

    /// The words addressed to the instance, with its name removed. A follow-up starts when delivery finishes.
    public func request(in text: String, at: TimeInterval, deliveredAt: TimeInterval? = nil) -> String? {
        let words = text.split { !$0.isLetter && !$0.isNumber }
        guard !words.isEmpty else { return nil }

        let edgeWords = words.indices.filter { $0 < 2 || $0 >= words.count - 2 }.map { words[$0] }
        let candidates = edgeWords.map { (word: $0, folded: Self.fold(String($0))) }
        if let match = candidates.first(where: { spellings.contains($0.folded) })
            ?? candidates.first(where: { candidate in
                candidate.folded.count >= 4 && fuzzySpellings.contains { Self.isWithinOneEdit(candidate.folded, $0) }
            }) {
            let body = Self.removing(match.word, from: text)
            return body.contains(where: { $0.isLetter || $0.isNumber }) ? body : nil
        }

        guard let deliveredAt, at >= deliveredAt, at - deliveredAt < followUpS else { return nil }
        return text
    }

    private static func fold(_ text: String) -> String {
        text.folding(options: [.diacriticInsensitive], locale: nil).lowercased()
            .filter { $0.isLetter || $0.isNumber }
    }

    private static func variants(of name: String) -> [String] {
        let consonants = "bcdfghjklmnpqrstvwxyz"
        return [name, name.filter { $0 != "h" }].flatMap { spelling in
            var variants = [spelling]
            for i in spelling.indices where consonants.contains(spelling[i]) {
                let next = spelling.index(after: i)
                if next < spelling.endIndex, spelling[next] == spelling[i] {
                    variants.append(String(spelling[..<i]) + spelling[next...])
                } else {
                    variants.append(String(spelling[...i]) + spelling[i...])
                }
            }
            return variants
        }
    }

    /// After the common prefix, skip the extra letter or the two letters that differ.
    private static func isWithinOneEdit(_ first: String, _ second: String) -> Bool {
        guard abs(first.count - second.count) <= 1 else { return false }
        let common = zip(first, second).prefix { $0.0 == $0.1 }.count
        let a = first.dropFirst(common), b = second.dropFirst(common)
        switch a.count - b.count {
        case -1: return a == b.dropFirst()
        case 1: return a.dropFirst() == b
        default: return a.dropFirst() == b.dropFirst()
        }
    }

    private static func removing(_ word: Substring, from text: String) -> String {
        var before = text[..<word.startIndex]
        var after = text[word.endIndex...]
        let right = after.drop(while: \.isWhitespace)
        let left = before.reversed().drop(while: \.isWhitespace)
        if right.first == "," {
            after = right.dropFirst()
        } else if left.first == "," {
            before = before.dropLast(before.count - left.count + 1)
        }

        let next = after.drop(while: \.isWhitespace)
        if before.allSatisfy(\.isWhitespace) { return String(next) }
        if after.isEmpty || next.isEmpty || after.first?.isPunctuation == true {
            return String(before.reversed().drop(while: \.isWhitespace).reversed()) + next
        }
        if before.last?.isWhitespace == true { after = next }
        return String(before) + after
    }
}
