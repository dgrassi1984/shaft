import Foundation

/// Where a reader is in a text, to be found again in its next version: the lines in sight, the first of them that is
/// still there. A line written more than once is told by the lines around it, then by how far down it stood.
public struct ReadingPlace: Sendable {
    private let lines: [String]
    private let first: Int
    private let last: Int
    private static let around = 3

    /// `offset` and `end`: the UTF-16 offsets of the first and the last character in sight. A line below them is not
    /// held: what is added above it, out of sight, would move the ones being read.
    public init(text: String, at offset: Int, through end: Int) {
        let lines = Self.split(text)
        func line(_ offset: Int) -> Int {
            var past = 0
            return lines.firstIndex { line in
                past += line.utf16.count + 1
                return past > offset
            } ?? max(0, lines.count - 1)
        }
        self.lines = lines
        first = line(offset)
        last = max(first, line(end))
    }

    /// Where the same line starts in each version, in UTF-16. Nil when none of what was in sight is left.
    public func found(in text: String) -> (old: Int, new: Int)? {
        var unsure: (old: Int, new: Int)?
        let now = Self.split(text)
        var places: [String: [Int]] = [:]
        for (index, line) in now.enumerated() { places[line, default: []].append(index) }
        for index in first...last {
            guard lines[index].contains(where: { $0.isLetter || $0.isNumber }), let same = places[lines[index]] else { continue }
            let best = same.max { one, other in
                let (a, b) = (likeness(index, now, one), likeness(index, now, other))
                return a == b ? abs(one - index) > abs(other - index) : a < b
            }
            guard let best else { continue }
            let place = (Self.start(of: index, in: lines), Self.start(of: best, in: now))
            // The only one left of several may be another one: a line further down can tell.
            if likeness(index, now, best) > 0 || same.count == 1 && lines.count(where: { $0 == lines[index] }) == 1 { return place }
            if unsure == nil { unsure = place }
        }
        return unsure
    }

    private func likeness(_ index: Int, _ now: [String], _ other: Int) -> Int {
        (1...Self.around).reduce(0) { sum, step in
            let above = index >= step && other >= step && lines[index - step] == now[other - step]
            let below = index + step < lines.count && other + step < now.count && lines[index + step] == now[other + step]
            return sum + (above ? 1 : 0) + (below ? 1 : 0)
        }
    }

    private static func split(_ text: String) -> [String] {
        text.components(separatedBy: "\n")
    }

    private static func start(of index: Int, in lines: [String]) -> Int {
        lines[..<index].reduce(0) { $0 + $1.utf16.count + 1 }
    }
}
