import CoreGraphics
import Foundation

/// A piece of text the Mac read in a window, and where: points from the window's top left corner.
public struct ScreenText: Equatable, Sendable {
    public let text: String
    public let frame: CGRect

    public init(_ text: String, _ frame: CGRect) {
        self.text = text
        self.frame = frame
    }
}

/// Finds the one place a text is, among what was read in a window (screen_point). It answers a place only when there is
/// exactly one: a pointer on the wrong cell is worse than none.
public enum TextPointer {
    public struct Hit: Equatable, Sendable {
        /// Its index in the texts searched.
        public let index: Int
        /// The part of that text it is; nil when it is all of it.
        public let range: Range<String.Index>?
    }

    public enum Found: Equatable, Sendable {
        case one(Hit)
        /// The rows it is on, for the instance to choose with `row` or `column`.
        case many([String])
        case none
    }

    public static func find(_ text: String, row: String = "", column: String = "", in texts: [ScreenText]) -> Found {
        var hits = matches(text, in: texts)
        if hits.isEmpty { hits = opening(of: text, in: texts) }
        if !row.isEmpty {
            let labels = matches(row, in: texts).map(\.index)
            hits = hits.filter { hit in labels.contains { $0 != hit.index && sameRow(texts[$0].frame, texts[hit.index].frame) } }
        }
        if !column.isEmpty {
            let headings = matches(column, in: texts).map(\.index)
            hits = hits.filter { hit in headings.contains { $0 != hit.index && heads($0, hit.index, in: texts) } }
        }
        if hits.count == 1 { return .one(hits[0]) }
        guard !hits.isEmpty else { return .none }
        let rows = grouped(texts)
        return .many(hits.prefix(5).compactMap { hit in
            rows.first { $0.contains(hit.index) }.map { line($0, texts) }
        })
    }

    /// The texts as rows from top to bottom, a row's texts separated by " | ".
    public static func rows(_ texts: [ScreenText]) -> [String] {
        grouped(texts).map { line($0, texts) }
    }

    private static func line(_ row: [Int], _ texts: [ScreenText]) -> String {
        row.map { texts[$0].text }.joined(separator: " | ")
    }

    private static func grouped(_ texts: [ScreenText]) -> [[Int]] {
        var rows: [[Int]] = []
        for index in texts.indices.sorted(by: { texts[$0].frame.midY < texts[$1].frame.midY }) {
            if let first = rows.last?.first, sameRow(texts[first].frame, texts[index].frame) {
                rows[rows.count - 1].append(index)
            } else {
                rows.append([index])
            }
        }
        return rows.map { $0.sorted { texts[$0].frame.minX < texts[$1].frame.minX } }
    }

    /// Half the lower one's height in common.
    private static func sameRow(_ a: CGRect, _ b: CGRect) -> Bool {
        min(a.maxY, b.maxY) - max(a.minY, b.minY) >= min(a.height, b.height) / 2
    }

    /// Whether the text, above or below the heading, is in its column: columns are lined up at the left, the right or the
    /// middle, so of the headings on that row the text's is the one it lines up with best. Numbers lined up at the right
    /// under headings at the left line up with none: they are in the column that starts before them.
    private static func heads(_ heading: Int, _ index: Int, in texts: [ScreenText]) -> Bool {
        let place = texts[index].frame
        guard !sameRow(texts[heading].frame, place) else { return false }
        let headings = texts.indices.filter { sameRow(texts[$0].frame, texts[heading].frame) }
        func offset(_ other: Int) -> CGFloat {
            let frame = texts[other].frame
            return min(abs(frame.minX - place.minX), abs(frame.maxX - place.maxX), abs(frame.midX - place.midX))
        }
        let close = place.height / 2
        let aligned = headings.filter { offset($0) <= close }
        if !aligned.isEmpty { return aligned == [heading] }
        let before = headings.filter { texts[$0].frame.minX <= place.minX + close }
        return before.max { texts[$0].frame.minX < texts[$1].frame.minX } == heading
    }

    /// The texts that are it; only when none is, the texts it is a part of, as whole words and whole numbers.
    private static func matches(_ text: String, in texts: [ScreenText]) -> [Hit] {
        let wanted = Folded(text)
        guard !wanted.characters.isEmpty else { return [] }
        let folded = texts.map { Folded($0.text) }
        let whole = folded.indices.filter { folded[$0].characters == wanted.characters }
        if !whole.isEmpty { return whole.map { Hit(index: $0, range: nil) } }
        return folded.indices.flatMap { index in folded[index].ranges(of: wanted).map { Hit(index: index, range: $0) } }
    }

    /// A long passage wraps over lines: the most of its first words, at least four, that end one. A line that goes on
    /// with other words is another passage.
    private static func opening(of text: String, in texts: [ScreenText]) -> [Hit] {
        let words = text.split(whereSeparator: \.isWhitespace)
        guard words.count > 4 else { return [] }
        for count in stride(from: words.count - 1, through: 4, by: -1) {
            let hits = matches(words.prefix(count).joined(separator: " "), in: texts).filter { hit in
                hit.range.map { !texts[hit.index].text[$0.upperBound...].contains { $0.isLetter || $0.isNumber } } ?? true
            }
            if !hits.isEmpty { return hits }
        }
        return []
    }

    /// A text without what reading it may get differently: case, accents, width, spaces, and the kind of quote or dash.
    private struct Folded {
        let source: String
        var characters: [Character] = []
        private var origins: [String.Index] = []

        init(_ source: String) {
            self.source = source
            for index in source.indices where !source[index].isWhitespace {
                let folded = String(source[index]).folding(options: [.caseInsensitive, .diacriticInsensitive, .widthInsensitive],
                                                           locale: nil)
                for character in folded {
                    characters.append(Self.plain[character] ?? character)
                    origins.append(index)
                }
            }
        }

        private static let plain: [Character: Character] = [
            "\u{2018}": "'", "\u{2019}": "'", "\u{201C}": "\"", "\u{201D}": "\"", "\u{00AB}": "\"", "\u{00BB}": "\"",
            "\u{2013}": "-", "\u{2014}": "-", "\u{2212}": "-", "\u{2010}": "-", "\u{2011}": "-",
        ]

        func ranges(of other: Folded) -> [Range<String.Index>] {
            let length = other.characters.count
            guard length <= characters.count else { return [] }
            return (0...(characters.count - length)).compactMap { start in
                guard characters[start..<(start + length)].elementsEqual(other.characters) else { return nil }
                let range = origins[start]..<source.index(after: origins[start + length - 1])
                return cuts(at: range.lowerBound) || cuts(at: range.upperBound) ? nil : range
            }
        }

        /// Whether a word or a number goes on across this point: "2.50" is not in "12.50", nor "50".
        private func cuts(at index: String.Index) -> Bool {
            guard index > source.startIndex, index < source.endIndex else { return false }
            let beforeIndex = source.index(before: index)
            let before = source[beforeIndex], after = source[index]
            func joins(_ c: Character) -> Bool { c.isLetter || c.isNumber }
            if joins(before), joins(after) { return true }
            func separates(_ c: Character) -> Bool { c == "." || c == "," }
            if separates(before), after.isNumber, beforeIndex > source.startIndex {
                return source[source.index(before: beforeIndex)].isNumber
            }
            if before.isNumber, separates(after) {
                let next = source.index(after: index)
                return next < source.endIndex && source[next].isNumber
            }
            return Self.plain[before] ?? before == "-" && after.isNumber && !(beforeIndex > source.startIndex
                && joins(source[source.index(before: beforeIndex)]))   // a minus, not the dash of 10-20
        }
    }
}

/// One window of the screen as the window server lists it, front to back.
public struct ScreenWindow: Equatable, Sendable {
    public let id: UInt32
    public let pid: Int32
    public let layer: Int
    public let frame: CGRect

    public init(id: UInt32, pid: Int32, layer: Int, frame: CGRect) {
        self.id = id
        self.pid = pid
        self.layer = layer
        self.frame = frame
    }
}

public enum SharedWindowPolicy {
    /// Whether another window lies over `place`, so an outline there would be on the wrong window. SHAFT's own floating
    /// panels do not count: the outline is one of them.
    /// `seeThrough` are windows known to be fully transparent there, as an overlay over the whole screen is.
    public static func isCovered(_ place: CGRect, of id: UInt32, in windows: [ScreenWindow], except pid: Int32,
                                 seeThrough: Set<UInt32> = []) -> Bool {
        covering(place, of: id, in: windows, except: pid).contains { !seeThrough.contains($0.id) }
    }

    /// The windows in front of window `id` whose frame reaches `place`.
    public static func covering(_ place: CGRect, of id: UInt32, in windows: [ScreenWindow],
                                except pid: Int32) -> [ScreenWindow] {
        windows.prefix { $0.id != id }.filter {
            ($0.pid != pid || $0.layer == 0) && $0.layer >= 0 && $0.layer < 20 && $0.frame.intersects(place)
        }
    }

    /// Whether two samples of the same place show different content; a blinking cursor alone does not.
    public static func differs(_ a: [UInt8], _ b: [UInt8]) -> Bool {
        guard a.count == b.count, !a.isEmpty else { return true }
        let total = zip(a, b).reduce(0) { $0 + abs(Int($1.0) - Int($1.1)) }
        return Double(total) / Double(a.count) > 4
    }

    /// Whether anything at all changed between two samples, even one narrow character of a long text: no average to hide in.
    public static func changed(_ a: [UInt8], _ b: [UInt8]) -> Bool {
        guard a.count == b.count, !a.isEmpty else { return true }
        return zip(a, b).contains { abs(Int($0) - Int($1)) > 24 }
    }
}
