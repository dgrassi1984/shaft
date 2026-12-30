import Foundation

/// Where a reader is in a text, to be found again in its next version: the lines in sight, the first of them that is
/// still there. A line written more than once is told by the lines around it, then by how far down it stood.
public struct ReadingPlace: Sendable {
    private let lines: [String]
    private let first: Int
    /// Far enough down to pass a rewritten paragraph; a change longer than this is a page of its own.
    private static let reach = 40
    private static let around = 3

    /// `offset`: the UTF-16 offset of the first character in sight.
    public init(text: String, at offset: Int) {
        lines = Self.split(text)
        var end = 0
        first = lines.firstIndex { line in
            end += line.utf16.count + 1
            return end > offset
        } ?? max(0, lines.count - 1)
    }

    /// Where the same line starts in each version, in UTF-16. Nil when none of what was in sight is left.
    public func found(in text: String) -> (old: Int, new: Int)? {
        let now = Self.split(text)
        var places: [String: [Int]] = [:]
        for (index, line) in now.enumerated() { places[line, default: []].append(index) }
        for index in first..<min(lines.count, first + Self.reach) {
            guard lines[index].contains(where: { $0.isLetter || $0.isNumber }), let same = places[lines[index]] else { continue }
            let best = same.max { one, other in
                let (a, b) = (likeness(index, now, one), likeness(index, now, other))
                return a == b ? abs(one - index) > abs(other - index) : a < b
            }
            if let best { return (Self.start(of: index, in: lines), Self.start(of: best, in: now)) }
        }
        return nil
    }

    private func likeness(_ index: Int, _ now: [String], _ other: Int) -> Int {
        (1...Self.around).reduce(0) { sum, step in
            let above = index >= step && other >= step && lines[index - step] == now[other - step]
            let below = index + step < lines.count && other + step < now.count && lines[index + step] == now[other + step]
            return sum + (above ? 1 : 0) + (below ? 1 : 0)
        }
    }

    private static func split(_ text: String) -> [String] {
        text.split(separator: "\n", omittingEmptySubsequences: false).map(String.init)
    }

    private static func start(of index: Int, in lines: [String]) -> Int {
        lines[..<index].reduce(0) { $0 + $1.utf16.count + 1 }
    }
}
