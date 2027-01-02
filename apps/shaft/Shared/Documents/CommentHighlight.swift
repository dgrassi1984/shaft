import Foundation
import SHAFTKit
#if os(iOS)
import UIKit
#elseif os(macOS)
import AppKit
#endif

/// The commented passages of a document, marked in its Markdown so the page shows them (spec §5): an anchor names a
/// passage in the rendered text (§10.2), and each piece of it becomes `[~~piece~~](shaft-comment:c1)` in the source
/// MarkdownUI draws. The link makes a piece tappable and the strikethrough (`CommentMark`, which draws these as a soft
/// highlight) marks it, so a passage in a table cell, a list item or across bold text needs no drawing of its own.
///
/// What the page reads never changes: a marking that would change the rendered text is dropped, so a passage that
/// cannot be marked (in a fenced code block or a real link, or an anchor no longer found) simply has no highlight, and
/// its thread stays in the list below the document.
enum CommentHighlight {
    static let scheme = "shaft-comment"
    private static let looseScheme = "shaft-comment-near"

    static func isLoose(_ url: URL?) -> Bool { url?.scheme == looseScheme }

    /// The threads a tapped link opens; nil for any other link.
    static func threads(in url: URL?) -> [String]? {
        guard let url, let linkScheme = url.scheme, linkScheme == scheme || isLoose(url) else { return nil }
        return url.absoluteString.dropFirst(linkScheme.count + 1).split(separator: ",")
            .compactMap { String($0).removingPercentEncoding }
    }

    /// The normalized drawing source with its open threads' passages marked. `plain` is how the page's text reads.
    static func marked(_ source: String, threads: [CommentThread],
                       plain: (String) -> String = RenderedText.plain) -> String {
        let source = AgentMarkdown.normalized(source)
        let rendered = plain(source)
        let passages = threads.compactMap { thread -> Passage? in
            guard thread.state == "open", let place = Anchoring.locate(thread, in: rendered) else { return nil }
            return Passage(id: thread.id, range: place.range, loose: place.loose)
        }
        return marking(source, rendered: rendered, passages: passages, plain: plain)
    }

    static func marked(_ source: String, citation: CommentAnchor) -> String {
        let source = AgentMarkdown.normalized(source)
        let rendered = RenderedText.plain(source)
        guard let range = Anchoring.locate(citation, in: rendered) else { return source }
        return marking(source, rendered: rendered, passages: [Passage(id: "citation", range: range, loose: false)],
                       plain: RenderedText.plain)
    }

    private static func marking(_ source: String, rendered: String, passages: [Passage],
                                plain: (String) -> String) -> String {
        guard !passages.isEmpty else { return source }
        let map = SourceMap(source: source, rendered: rendered)
        let all = map.marking(passages)
        if plain(all) == rendered { return all }
        // One passage that cannot be marked does not cost the others theirs.
        let some = map.marking(passages.filter { plain(map.marking([$0])) == rendered })
        return plain(some) == rendered ? some : source
    }

    fileprivate struct Passage {
        var id: String
        var range: NSRange
        var loose: Bool
    }

    fileprivate static func linkScheme(loose: Bool) -> String { loose ? looseScheme : scheme }
}

/// A selection made in the page's own text (the Mac's, MarkdownAttributed) as a comment's anchor in the document's
/// rendered text (`RenderedText.plain`, what the server and the other apps anchor in). The two read the same within a
/// paragraph, a list item or a table cell, not always across them (a list's marker, a table's cell breaks), so offsets
/// differ: the selection is found again by its words and its place among their occurrences (the third "X" selected is
/// the third "X" of the rendered text), never by its offset, which drifted onto a later "X" past a list's markers.
enum DocumentSelection {
    /// Removes footnote references and the footnote rule, mapping the selection into the stripped text.
    static func withoutFootnotes(_ shown: NSAttributedString, selecting range: NSRange) -> (text: String, range: NSRange) {
        let total = shown.length
        let start = max(0, min(range.location, total))
        let end = max(start, min(NSMaxRange(range), total))
        let raw = shown.string as NSString
        var out = ""
        out.reserveCapacity(total)
        var mappedStart = 0
        var mappedEnd = 0
        var sawStart = false
        var sawEnd = false
        var outLength = 0
        shown.enumerateAttributes(in: NSRange(location: 0, length: total)) { attrs, runRange, _ in
            let runStart = runRange.location
            let runEnd = NSMaxRange(runRange)
            let url = (attrs[.link] as? URL) ?? (attrs[.link] as? String).flatMap { URL(string: $0) }
            let text = raw.substring(with: runRange)
            #if os(macOS)
            let isFootnoteRule = attrs[.footnoteRule] as? Bool == true
            #else
            let isFootnoteRule = false
            #endif
            if isFootnoteRule || Footnotes.referenceNumber(in: url, text: text) != nil {
                if !sawStart, start <= runEnd {
                    mappedStart = outLength
                    sawStart = true
                }
                if !sawEnd, end <= runEnd {
                    mappedEnd = outLength
                    sawEnd = true
                }
                return
            }
            if !sawStart, start <= runEnd {
                mappedStart = outLength + max(0, start - runStart)
                sawStart = true
            }
            if !sawEnd, end <= runEnd {
                mappedEnd = outLength + max(0, end - runStart)
                sawEnd = true
            }
            out += text
            outLength += runRange.length
        }
        if !sawStart { mappedStart = outLength }
        if !sawEnd { mappedEnd = outLength }
        return (out, NSRange(location: mappedStart, length: max(0, mappedEnd - mappedStart)))
    }

    static func anchor(selecting range: NSRange, in shown: NSAttributedString, rendered: String) -> CommentAnchor? {
        let (stripped, mapped) = withoutFootnotes(shown, selecting: range)
        return anchor(selecting: mapped, in: stripped, rendered: rendered)
    }

    static func anchor(selecting range: NSRange, in shown: String, rendered: String) -> CommentAnchor? {
        let text = shown as NSString
        guard range.length > 0, NSMaxRange(range) <= text.length else { return nil }
        // The selection without the blank around it: a drag past a line's end takes its break too.
        var start = range.location, end = NSMaxRange(range)
        let blank = CharacterSet.whitespacesAndNewlines
        func isBlank(_ at: Int) -> Bool {
            guard let scalar = Unicode.Scalar(text.character(at: at)) else { return false }
            return blank.contains(scalar)
        }
        while start < end, isBlank(start) { start += 1 }
        while end > start, isBlank(end - 1) { end -= 1 }
        guard end > start else { return nil }
        let exact = text.substring(with: NSRange(location: start, length: end - start))
        let place = occurrences(of: exact, in: shown).firstIndex { $0.location == start }
        let found = occurrences(of: exact, in: rendered)
        guard let place, place < found.count else { return nil }
        return Anchoring.anchor(in: rendered, range: found[place])
    }

    /// Where `exact` occurs in `text`, counted as `Anchoring.locate` counts them.
    private static func occurrences(of exact: String, in text: String) -> [NSRange] {
        let text = text as NSString
        var found: [NSRange] = []
        var from = 0
        while from < text.length {
            let range = text.range(of: exact, options: [], range: NSRange(location: from, length: text.length - from))
            if range.location == NSNotFound { break }
            found.append(range)
            from = range.location + max(range.length, 1)
        }
        return found
    }
}

/// Where each UTF-16 unit of the rendered text sits in the Markdown source. Rendered text is the source minus its
/// markup, so the two are walked together, taking the earliest fit and stepping over what never renders.
private struct SourceMap {
    private let text: NSString
    private let units: [UInt16]
    /// Rendered offset to source offset; -1 for what has no place of its own (a block break, an entity).
    private let places: [Int]
    private let fenced: [NSRange]
    private let spans: [NSRange]
    private let links: [NSRange]

    private enum Unit {
        static let space: UInt16 = 0x20
        static let newline: UInt16 = 0x0A
        static let lineSeparator: UInt16 = 0x2028
        static let backslash: UInt16 = 0x5C
        /// `*`, `[`, `]`, `\`, `_`, `` ` ``, `~`: what can stand between a word and the space after it.
        static let markup: Set<UInt16> = [0x2A, 0x5B, 0x5D, 0x5C, 0x5F, 0x60, 0x7E]
    }

    /// What never renders: a fence's own lines, a table's delimiter row or a rule, a link's destination, a reference
    /// definition, an HTML comment, a list item's marker and box, a quote's marker, a heading's hashes.
    private static let unrendered = [
        #"^ {0,3}(?:`{3,}|~{3,}).*$"#,
        #"^[ \t]*\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$"#,
        #"^ {0,3}=+[ \t]*$"#,
        #"(?<=\])\((?:[^()\n]|\([^()\n]*\))*\)"#,
        #"^ {0,3}\[[^\]\n]+\]:.*$"#,
        #"<!--[\s\S]*?-->"#,
        #"^[ \t>]*(?:[-*+]|\d{1,9}[.)])[ \t]+(?:\[[ xX]\][ \t]+)?"#,
        #"^[ \t]*(?:>[ \t]?)+"#,
        #"^ {0,3}#{1,6}[ \t]+"#,
    ]

    init(source: String, rendered: String) {
        let text = source as NSString
        let units = Array(source.utf16)
        self.text = text
        self.units = units
        let fences = Self.matches(#"^ {0,3}(`{3,}|~{3,}).*\n(?:[\s\S]*?\n)??(?: {0,3}\1[`~]*[ \t]*$|\z)"#, in: text)
        let inFence = Self.mask(fences, count: units.count)
        fenced = fences
        let codeSpans = Self.matches(#"(?<!`)(`+)(?!`)[^\n]*?(?<!`)\1(?!`)"#, in: text).filter { !inFence[$0.location] }
        spans = codeSpans
        links = Self.matches(#"!?\[[^\]\n]*\](?=\()"#, in: text).filter { !inFence[$0.location] }
        let inSpan = Self.mask(codeSpans, count: units.count)

        // A fence's body renders whole: only its own two lines are markup.
        let fenceLines = Self.matches(Self.unrendered[0], in: text).filter { line in
            fences.contains { line.location == $0.location || NSMaxRange(line) == NSMaxRange($0) }
        }
        var hidden = [Bool](repeating: false, count: units.count)
        for range in fenceLines { for k in range.location..<NSMaxRange(range) { hidden[k] = true } }
        for pattern in Self.unrendered.dropFirst() {
            for range in Self.matches(pattern, in: text) where !inFence[min(range.location, units.count - 1)] {
                for k in range.location..<NSMaxRange(range) where !inFence[k] { hidden[k] = true }
            }
        }
        if let (body, _) = Footnotes.splitDrawn(source) {
            let start = body.utf16.count + 2
            for k in start..<(start + Footnotes.rule.utf16.count) { hidden[k] = true }
        }
        for range in Self.matches(Footnotes.referencePattern, in: text)
        where !inFence[range.location] && !inSpan[range.location] {
            let parts = text.substring(with: range).dropFirst().dropLast().components(separatedBy: "](")
            guard Footnotes.referenceNumber(in: URL(string: parts[1]), text: parts[0]) != nil else { continue }
            for k in range.location..<NSMaxRange(range) { hidden[k] = true }
        }
        var entities: [Int: Int] = [:]
        for range in Self.matches(#"&(?:[A-Za-z][A-Za-z0-9]{1,31}|#[0-9]{1,7}|#[xX][0-9a-fA-F]{1,6});"#, in: text)
        where !inFence[range.location] && !inSpan[range.location] {
            entities[range.location] = NSMaxRange(range)
        }
        places = Self.align(Array(rendered.utf16), units, hidden: hidden, entities: entities)
    }

    private static func align(_ rendered: [UInt16], _ source: [UInt16], hidden: [Bool], entities: [Int: Int]) -> [Int] {
        var places = [Int](repeating: -1, count: rendered.count)
        var next = 0
        for (offset, unit) in rendered.enumerated() {
            if unit == Unit.newline || unit == Unit.lineSeparator { continue }
            if unit == Unit.space {
                var k = next
                while k < source.count, hidden[k] || Unit.markup.contains(source[k]) { k += 1 }
                guard k < source.count else { continue }
                if source[k] == Unit.space {
                    places[offset] = k
                    next = k + 1
                } else if source[k] == Unit.newline {
                    next = k + 1                // a soft break renders as a space
                }
                continue
            }
            var k = next
            while k < source.count {
                if !hidden[k], let end = entities[k] {  // decoded, one rendered unit: it has no place to wrap
                    next = end
                    break
                }
                if source[k] == unit && !hidden[k] {
                    places[offset] = k
                    next = k + 1
                    break
                }
                k += 1
            }
        }
        return places
    }

    /// The source with `passages` marked, each unbroken piece on its own so bold, links and cells stay balanced.
    fileprivate func marking(_ passages: [CommentHighlight.Passage]) -> String {
        var owners: [Int: [String]] = [:]
        let looseIDs = Set(passages.filter(\.loose).map(\.id))
        for passage in passages {
            for offset in passage.range.location..<NSMaxRange(passage.range) { owners[offset, default: []].append(passage.id) }
        }
        var pieces: [(range: NSRange, ids: [String])] = []
        for offset in owners.keys.sorted() {
            let place = places[offset]
            guard place >= 0, let ids = owners[offset] else { continue }
            if let last = pieces.last, last.ids == ids, NSMaxRange(last.range) == place {
                pieces[pieces.count - 1].range.length += 1
            } else {
                pieces.append((NSRange(location: place, length: 1), ids))
            }
        }
        var merged: [(range: NSRange, ids: [String])] = []
        for piece in pieces.compactMap(whole).sorted(by: { $0.range.location < $1.range.location }) {
            if let last = merged.last, NSMaxRange(last.range) > piece.range.location {
                let end = max(NSMaxRange(last.range), NSMaxRange(piece.range))
                merged[merged.count - 1].range.length = end - last.range.location
                merged[merged.count - 1].ids = Array(Set(last.ids + piece.ids)).sorted()
            } else {
                merged.append(piece)
            }
        }
        let out = NSMutableString(string: text)
        for piece in merged.reversed() {
            out.replaceCharacters(in: piece.range, with: wrapped(piece.range, ids: piece.ids, loose: piece.ids.allSatisfy(looseIDs.contains)))
        }
        return out as String
    }

    /// A piece as it can be marked: a whole code span (nothing goes inside one), with its leading backslash; nil for
    /// one that cannot be (in a fenced block, in a link's text, or nothing but space).
    private func whole(_ piece: (range: NSRange, ids: [String])) -> (range: NSRange, ids: [String])? {
        var range = piece.range
        guard !text.substring(with: range).allSatisfy(\.isWhitespace),
              !fenced.contains(where: { NSIntersectionRange($0, range).length > 0 }),
              !links.contains(where: { NSIntersectionRange($0, range).length > 0 }) else { return nil }
        if let span = spans.first(where: { NSIntersectionRange($0, range).length > 0 }) {
            range = NSUnionRange(range, span)
        } else if range.location > 0, units[range.location - 1] == Unit.backslash {
            range = NSRange(location: range.location - 1, length: range.length + 1)
        }
        return (range, piece.ids)
    }

    private func wrapped(_ range: NSRange, ids: [String], loose: Bool) -> String {
        var inner = text.substring(with: range)
        // `~~` beside a space is no delimiter; an entity is the same space to the reader and punctuation to the parser.
        if inner.hasPrefix(" ") { inner = "&#32;" + inner.dropFirst() }
        if inner.hasSuffix(" ") { inner = inner.dropLast() + "&#32;" }
        let names = ids.compactMap { $0.addingPercentEncoding(withAllowedCharacters: .alphanumerics) }
        return "[~~\(inner)~~](\(CommentHighlight.linkScheme(loose: loose)):\(names.joined(separator: ",")))"
    }

    private static func matches(_ pattern: String, in text: NSString) -> [NSRange] {
        guard let regex = try? NSRegularExpression(pattern: pattern, options: .anchorsMatchLines) else { return [] }
        return regex.matches(in: text as String, range: NSRange(location: 0, length: text.length)).map(\.range)
            .filter { $0.length > 0 }
    }

    private static func mask(_ ranges: [NSRange], count: Int) -> [Bool] {
        var mask = [Bool](repeating: false, count: count + 1)
        for range in ranges { for k in range.location..<NSMaxRange(range) { mask[k] = true } }
        return mask
    }
}
