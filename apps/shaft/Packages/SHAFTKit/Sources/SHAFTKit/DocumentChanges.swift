import Foundation

/// A document's version with what changed since the one before it, marked in the Markdown that is drawn: a word added
/// becomes `[~~word~~](shaft-change:added)` where it stands, a word removed `[~~word~~](shaft-change:removed)` where
/// it stood. As with comment passages, the link says what the mark is and the strikethrough is the one place a text
/// style can see it, so marks work in a heading, a list item or a table cell with no drawing of their own.
///
/// Code and HTML take no marks inside: a block of them that changed is drawn as a diff. What nobody could see in the
/// text (Markdown rewritten to read the same, blank lines, a link definition) is told by `unseen`. The result is read
/// back before it is given: without its marks it must say exactly what each version says, or there is none.
public struct DocumentChanges: Equatable, Sendable {
    /// Lines prefixed with a space, minus or plus for the document diff view.
    public static func lineDiff(before: String, after: String) -> String {
        let old = before.isEmpty ? [] : before.split(omittingEmptySubsequences: false, whereSeparator: \.isNewline).map(String.init)
        let new = after.isEmpty ? [] : after.split(omittingEmptySubsequences: false, whereSeparator: \.isNewline).map(String.init)
        return old == new ? "" : diffLines(old, new).joined(separator: "\n")
    }

    fileprivate static func diffLines(_ old: [String], _ new: [String]) -> [String] {
        guard let (removed, added) = WordDiff.steps(from: old, to: new, limit: 2_000) else {
            return old.map { "-" + $0 } + new.map { "+" + $0 }
        }
        var lines: [String] = []
        var i = 0, j = 0
        while i < old.count || j < new.count {
            if removed.contains(i) {
                lines.append("-" + old[i])
                i += 1
            } else if added.contains(j) {
                lines.append("+" + new[j])
                j += 1
            } else {
                lines.append(" " + old[i])
                i += 1
                j += 1
            }
        }
        return lines
    }

    public enum Kind: String, Sendable { case added, removed, note, gone }

    public struct Mark: Equatable, Sendable {
        public var kind: Kind
        /// The text is struck through in the document itself.
        public var struck: Bool
        /// Where an added link goes.
        public var target: String?
    }

    /// What stands for a change with no text of its own.
    public struct Labels: Sendable {
        public var imageAdded: String
        public var imageRemoved: String
        public var lineAdded: String
        public var lineRemoved: String
        /// A heading of another level, a task ticked, a paragraph made a list item.
        public var restyled: String

        public init(imageAdded: String, imageRemoved: String, lineAdded: String, lineRemoved: String,
                    restyled: String = "Format changed") {
            self.imageAdded = imageAdded
            self.imageRemoved = imageRemoved
            self.lineAdded = lineAdded
            self.lineRemoved = lineRemoved
            self.restyled = restyled
        }
    }

    public static let scheme = "shaft-change"

    /// The Markdown to draw, already normalized.
    public var source: String
    /// How many places are marked.
    public var count: Int
    /// Something changed that the text does not show.
    public var unseen: Bool

    /// The mark a link stands for; nil for any other link.
    public static func mark(in url: URL?) -> Mark? {
        guard let url, url.scheme == scheme else { return nil }
        let body = url.absoluteString.dropFirst(scheme.count + 1)
        let parts = body.split(separator: "?", maxSplits: 1)
        let words = parts.first?.split(separator: ",") ?? []
        guard let kind = words.first.flatMap({ Kind(rawValue: String($0)) }) else { return nil }
        let target = parts.count > 1 && parts[1].hasPrefix("to=")
            ? String(parts[1].dropFirst(3)).removingPercentEncoding : nil
        return Mark(kind: kind, struck: words.dropFirst().contains("struck"), target: target)
    }

    /// `before` and `after` as they are drawn (`AgentMarkdown.normalized`). Nil when the changes cannot be drawn
    /// faithfully in the text.
    public static func marked(before: String, after: String, labels: Labels) -> DocumentChanges? {
        var writer = ChangeWriter(before: MarkdownBlock.parse(before), after: MarkdownBlock.parse(after), labels: labels)
        guard writer.write() else { return nil }
        let result = DocumentChanges(source: writer.out, count: writer.count,
                                     unseen: writer.unseen || (writer.count == 0 && before != after)
                                         || tail(before) != tail(after))
        let drawn = ChangeText.read(writer.said)
        guard drawn.after == ChangeText.read(writer.keptAfter.joined()).after,
              drawn.before == ChangeText.read(writer.keptBefore.joined()).before else { return nil }
        return result
    }

    /// The line breaks a source ends with.
    private static func tail(_ source: String) -> Int { source.reversed().prefix { $0.isNewline }.count }

    /// A long source in parts that draw one under the other as the whole does, so that only those near the screen need
    /// drawing. It is cut only before a block that stands on its own, never in a list, a table, a quote or a fence.
    public static func pages(_ source: String, length: Int = 8_000) -> [String] {
        guard source.utf16.count > length else { return [source] }
        let blocks = MarkdownBlock.parse(source)
        let definitions = blocks.filter { $0.kind == .definition }.map(\.raw)
        var pages: [String] = []
        var page = ""
        var size = 0
        for block in blocks {
            let alone = block.quote.isEmpty && block.indent == 0 && !block.lead.isEmpty && !block.isItem
                && block.kind != .definition
            if alone, size >= length {
                pages.append(page)
                page = ""
                size = 0
            }
            let text = (page.isEmpty ? "" : block.lead) + block.raw + "\n"
            page += text
            if block.kind != .definition { size += text.utf16.count }   // a page of definitions alone would be blank
        }
        if !page.isEmpty { pages.append(page) }
        guard pages.count > 1, !definitions.isEmpty else { return pages }
        // Links are read by page, so each takes the definitions; a repeated one changes nothing.
        // Before the text: after it they would stand in the code of a fence that is never closed.
        let links = definitions.joined(separator: "\n")
        return pages.map { links + "\n\n" + $0 }
    }
}

/// The smallest piece of drawn text that is compared: a word, a space, a sign, a code span, an image.
private struct Atom {
    enum Form: Hashable { case text, code, html, image, lineBreak, footnote }

    struct Style: OptionSet, Hashable {
        let rawValue: Int
        static let emphasis = Style(rawValue: 1)
        static let strong = Style(rawValue: 2)
        static let struck = Style(rawValue: 4)

        init(rawValue: Int) { self.rawValue = rawValue }

        init(_ intent: InlinePresentationIntent) {
            self = []
            if intent.contains(.emphasized) { insert(.emphasis) }
            if intent.contains(.stronglyEmphasized) { insert(.strong) }
            if intent.contains(.strikethrough) { insert(.struck) }
        }
    }

    struct Key: Hashable {
        var form: Form
        var text: [UInt8]
        var style: Style
        var link: String?
        var image: String?
    }

    var form: Form
    var text: String
    var style: Style = []
    var link: String?
    var image: String?
    /// Which note a footnote is, whatever its number.
    var note = ""

    /// What it adds to a sentence's words: an image and a footnote's number are none.
    var words: String { form == .image || form == .footnote ? "" : text }

    /// A space or a line break: nothing to see when it alone changes.
    var isBlank: Bool { form == .lineBreak || (form == .text && text.allSatisfy(\.isWhitespace)) }

    var isBetween: Bool { isBlank || form == .text && WordDiff.isBetween(text) }

    var key: Key {
        form == .footnote ? Key(form: form, text: Array(note.utf8), style: [], link: nil, image: nil)
            : Key(form: form, text: Array(text.utf8), style: isBlank ? [] : style,
                  link: isBlank ? nil : link, image: image)
    }

    /// The atoms of a block's text. Nil when it is not one run of text (a list in a list item's own line).
    static func read(_ content: String, in version: Version) -> [Atom]? {
        if content.allSatisfy(\.isWhitespace) { return [] }
        let options = AttributedString.MarkdownParsingOptions(interpretedSyntax: .full, failurePolicy: .throwError)
        let definitions = version.definitions(for: content)
        guard let parsed = try? AttributedString(markdown: content + "\n\n" + definitions, options: options) else { return nil }
        var atoms: [Atom] = []
        var block: Int?
        var unread = content[...]
        for run in parsed.runs {
            let blocks = run.presentationIntent?.components ?? []
            guard blocks.count == 1, let only = blocks.first, case .paragraph = only.kind,
                  block == nil || block == only.identity else { return nil }
            block = only.identity
            let intent = run.inlinePresentationIntent ?? []
            guard !intent.contains(.blockHTML) else { return nil }
            var style = Style(intent)
            let text = String(parsed[run.range].characters)
            let link = run.link?.absoluteString
            func atom(_ form: Form, _ text: String) -> Atom {
                Atom(form: form, text: text, style: style, link: link, image: run.imageURL?.absoluteString)
            }
            if run.imageURL != nil {
                atoms.append(atom(.image, text))
            } else if Footnotes.referenceNumber(in: run.link, text: text) != nil {
                var reference = atom(.footnote, text)
                reference.note = Footnotes.number(in: run.link).flatMap { version.notes[$0] } ?? ""
                atoms.append(reference)
            } else if intent.contains(.lineBreak) {
                atoms.append(atom(.lineBreak, "\n"))
            } else if intent.contains(.softBreak) {
                atoms.append(atom(.text, " "))
            } else if intent.contains(.inlineHTML) {
                atoms.append(isBreak(text) ? atom(.lineBreak, "\n") : atom(.html, text))
            } else if intent.contains(.code) {
                atoms.append(atom(.code, text))
            } else if link != nil, intent.isEmpty, let inside = label(text, in: &unread) {
                for part in inside.runs {
                    let intent = part.inlinePresentationIntent ?? []
                    style = Style(intent)
                    let text = String(inside[part.range].characters)
                    for piece in intent.contains(.code) ? [text] : words(text) {
                        atoms.append(atom(intent.contains(.code) ? .code : .text, piece))
                    }
                }
            } else {
                for piece in words(text) { atoms.append(atom(.text, piece)) }
            }
        }
        return atoms
    }

    /// The next link that reads `text`, with its styles: Foundation tells none inside a link. Nil when it has none.
    private static func label(_ text: String, in source: inout Substring) -> AttributedString? {
        var from = source.startIndex
        while let start = source[from...].firstIndex(of: "[") {
            from = source.index(after: start)
            var depth = 0, escaped = false
            var end: Substring.Index?
            for index in source[start...].indices {
                let character = source[index]
                if escaped { escaped = false; continue }
                if character == "\\" { escaped = true }
                if character == "[" { depth += 1 }
                if character == "]" { depth -= 1 }
                if depth == 0 { end = index; break }
            }
            guard let end else { continue }
            let options = AttributedString.MarkdownParsingOptions(interpretedSyntax: .inlineOnlyPreservingWhitespace)
            guard let inside = try? AttributedString(markdown: String(source[from..<end]), options: options),
                  String(inside.characters) == text else { continue }
            source = source[end...]
            return inside.runs.contains { $0.inlinePresentationIntent?.isEmpty == false } ? inside : nil
        }
        return nil
    }

    static func isBreak(_ html: String) -> Bool {
        let tag = html.lowercased().filter { !$0.isWhitespace }
        return tag == "<br>" || tag == "<br/>"
    }

    private static let address = try! NSRegularExpression(pattern: #"https?://[^\s<>]*[^\s<>.,;:!?)\]'"»”’]"#)

    /// Words as they are compared everywhere else, with a bare web address in one piece.
    private static func words(_ text: String) -> [String] {
        guard text.contains("://") else { return WordDiff.tokens(text) }
        var out: [String] = []
        var from = text.startIndex
        for match in address.matches(in: text, range: NSRange(text.startIndex..., in: text)) {
            guard let range = Range(match.range, in: text) else { continue }
            out += WordDiff.tokens(String(text[from..<range.lowerBound])) + [String(text[range])]
            from = range.upperBound
        }
        return out + WordDiff.tokens(String(text[from...]))
    }
}

/// One version's blocks, with what a text in it needs to be read alone.
private struct Version {
    let blocks: [MarkdownBlock]
    /// The name of each footnote by its number: the two versions give the same note the same name.
    var notes: [Int: String] = [:]
    private var links: [String: String] = [:]

    init(_ blocks: [MarkdownBlock]) {
        self.blocks = blocks
        for block in blocks {
            if let label = block.label, links[label] == nil {
                links[label] = AgentMarkdown.quoted(block.raw).1.trimmingCharacters(in: .whitespaces)
            }
        }
    }

    private static let label = try! NSRegularExpression(pattern: #"\[([^\[\]]+)\]"#)

    /// The link definitions a text uses, and no others: every changed text is read with its own.
    func definitions(for content: String) -> String {
        guard !links.isEmpty, content.contains("[") else { return "" }
        var used: [String] = []
        for match in Self.label.matches(in: content, range: NSRange(content.startIndex..., in: content)) {
            guard let range = Range(match.range(at: 1), in: content),
                  let line = links[MarkdownBlock.label(String(content[range]))], !used.contains(line) else { continue }
            used.append(line)
        }
        return used.joined(separator: "\n")
    }

    /// Each footnote's text, in the order of the numbers: the list after the generated rule.
    var noteTexts: [String] {
        guard let rule = blocks.lastIndex(where: { $0.raw == Footnotes.rule }) else { return [] }
        var texts: [String] = []
        for block in blocks[(rule + 1)...] {
            if block.isItem, block.indent == 0 { texts.append(block.content) }
            else if !texts.isEmpty { texts[texts.count - 1] += "\n" + block.raw }
        }
        return texts
    }

    private static let reference = try! NSRegularExpression(pattern: Footnotes.referencePattern)

    /// A text with each footnote's name for its number.
    func named(_ text: String) -> String {
        guard text.contains(Footnotes.scheme) else { return text }
        var out = "", from = text.startIndex
        for match in Self.reference.matches(in: text, range: NSRange(text.startIndex..., in: text)) {
            guard let range = Range(match.range, in: text), let target = Range(match.range(at: 2), in: text),
                  let number = Footnotes.number(in: URL(string: String(text[target]))) else { continue }
            out += text[from..<range.lowerBound]
            out += "[](note:\(notes[number] ?? ""))"
            from = range.upperBound
        }
        return out + text[from...]
    }
}

/// What a source says once drawn, without its spaces: with the removals and not the additions (`before`), and the
/// other way round (`after`). Footnote numbers and the marks' own labels are not the document's words.
private struct ChangeText: Equatable {
    var before = ""
    var after = ""

    static func read(_ source: String) -> ChangeText {
        var out = ChangeText()
        let options = AttributedString.MarkdownParsingOptions(interpretedSyntax: .full,
                                                               failurePolicy: .returnPartiallyParsedIfPossible)
        guard let parsed = try? AttributedString(markdown: source, options: options) else { return out }
        var last: Int?
        for run in parsed.runs {
            let block = run.presentationIntent?.components.first?.identity
            defer { last = block }
            if run.imageURL != nil { continue }
            // A divider is read as a sign of its own, which nobody wrote.
            if run.presentationIntent?.components.contains(where: { $0.kind == .thematicBreak }) == true { continue }
            var text = String(parsed[run.range].characters)
            let mark = DocumentChanges.mark(in: run.link)
            if mark?.kind == .note || mark?.kind == .gone { continue }
            let link = mark == nil ? run.link : mark?.target.flatMap { URL(string: $0) }
            if Footnotes.referenceNumber(in: link, text: text) != nil { continue }
            if run.inlinePresentationIntent?.contains(.inlineHTML) == true, Atom.isBreak(text) { continue }
            if block != last || block == nil {              // a task's box is drawn, not read
                for box in ["[x] ", "[X] ", "[ ] "] where text.hasPrefix(box) { text = String(text.dropFirst(box.count)) }
            }
            text = text.replacingOccurrences(of: ChangeWriter.nothing, with: "")
            text.removeAll(where: \.isWhitespace)
            if mark?.kind != .added { out.before += text }
            if mark?.kind != .removed { out.after += text }
        }
        return out
    }
}

/// Writes the newer version with what changed marked in place.
private struct ChangeWriter {
    private enum Row { case both(Int, Int), removed(Int), added(Int) }

    private var old: Version
    private var new: Version
    private let labels: DocumentChanges.Labels

    private(set) var out = ""
    /// `out` without the blocks drawn as a diff, and each version without those same blocks: the three must agree.
    private(set) var said = ""
    private(set) var keptBefore: [String] = []
    private(set) var keptAfter: [String] = []
    private(set) var count = 0
    private(set) var unseen = false
    /// The block last written, and whether it is one the newer version has not.
    private var last: MarkdownBlock?
    private var lastRemoved = false
    /// The columns the text of the items still open starts at in the source, each inside its quotes.
    private var columns: [(depth: Int, column: Int)] = []
    /// A removed block may have just parted an ordered list in two: the next item says the number it is drawn with.
    private var parted = false
    /// Items whose number takes more room than the source gave it, or less: what stands in one, from `column` on in the
    /// source, moves along.
    private struct Shift { var depth: Int, column: Int, by: Int }
    private var shifts: [Shift] = []
    private var widened: Shift?

    init(before: [MarkdownBlock], after: [MarkdownBlock], labels: DocumentChanges.Labels) {
        old = Version(before)
        new = Version(after)
        self.labels = labels
        // A note reworded is still the same note; one that is not there any more is no other.
        let (from, to) = (old.noteTexts, new.noteTexts)
        for index in to.indices { new.notes[index + 1] = "\(index + 1)" }
        for index in from.indices { old.notes[index + 1] = "gone \(index + 1)" }
        let rows = Self.rows(from, to, bags: (from.map(Self.words), to.map(Self.words)))
        var left = Set(from.indices), free = Set(to.indices)
        func pair(_ i: Int, _ j: Int) {
            guard left.contains(i), free.contains(j) else { return }
            left.remove(i)
            free.remove(j)
            old.notes[i + 1] = "\(j + 1)"
        }
        // The same text in the same order, then one that moved, then one reworded: each note is one other at most.
        for case .both(let i, let j) in rows where from[i] == to[j] { pair(i, j) }
        var places: [String: [Int]] = [:]
        for j in to.indices.reversed() where free.contains(j) { places[to[j], default: []].append(j) }
        for i in from.indices where left.contains(i) {
            if let j = places[from[i]]?.popLast() { pair(i, j) }
        }
        for case .both(let i, let j) in rows { pair(i, j) }
    }

    /// False when the work was cancelled.
    mutating func write() -> Bool {
        let before = old.blocks, after = new.blocks
        let rows = Self.rows(before.map { Self.key($0, in: old) }, after.map { Self.key($0, in: new) },
                             bags: (before.map(Self.bag), after.map(Self.bag)),
                             alike: { (before[$0].kind == after[$1].kind || before[$0].isText && after[$1].isText)
                                 && MarkdownBlock.depth(before[$0].quote) == MarkdownBlock.depth(after[$1].quote) })
        var previous: (Int, Int)?
        for row in rows {
            if Task.isCancelled { return false }
            switch row {
            case .both(let i, let j):
                let old = before[i], given = after[j], new = numbered(j)
                // Blank lines, indentation and a list's first number, where nothing else moved.
                if let previous, previous == (i - 1, j - 1), Self.blanks(old.lead) != Self.blanks(new.lead) { unseen = true }
                if old.isItem, given.isItem, Self.sign(old) != Self.sign(given)
                    || old.starts && given.starts && old.drawn != given.drawn { unseen = true }
                previous = (i, j)
                keptBefore.append(Self.written(old))
                keptAfter.append(Self.written(given))
                if old.indent != new.indent { unseen = true }
                if Self.key(old, in: self.old) == Self.key(new, in: self.new) {
                    if Self.wording(old, in: self.old) != Self.wording(given, in: self.new) { unseen = true }
                    put(new, new.raw)
                } else {
                    change(old, new)
                }
            case .removed(let i): remove(before[i])
            case .added(let j): add(numbered(j))
            }
        }
        // A definition that came or went draws nothing, but each version's links are read with its own.
        keptBefore.insert(contentsOf: before.filter { $0.kind == .definition }.map { $0.raw + "\n\n" }, at: 0)
        keptAfter.insert(contentsOf: after.filter { $0.kind == .definition }.map { $0.raw + "\n\n" }, at: 0)
        return true
    }

    /// A block of the newer version, with the number it is drawn with where a removed block has parted its list.
    private mutating func numbered(_ index: Int) -> MarkdownBlock {
        var block = new.blocks[index]
        guard parted, case .item(ordered: true, box: _) = block.kind, let number = block.number, let drawn = block.drawn
        else {
            if block.indent == 0 { parted = false }
            return block
        }
        parted = false
        if drawn != number {
            let column = block.column
            let by = "\(drawn)".count - block.marker.prefix { $0.isNumber }.count
            var rest = String(block.marker.drop { $0.isNumber })
            if by < 0, !rest.contains("\t") {           // five spaces after the number would make code of the text
                let gap = rest.dropFirst().prefix { $0 == " " }.count
                rest.insert(contentsOf: String(repeating: " ", count: max(0, min(4 - gap, -by))), at: rest.index(after: rest.startIndex))
            }
            block.marker = "\(drawn)" + rest
            if block.column != column {
                widened = Shift(depth: MarkdownBlock.depth(block.quote), column: column, by: block.column - column)
            }
            block.lines[0] = block.quote + String(repeating: " ", count: block.indent) + block.marker
                + String(block.content.prefix { $0 != "\n" })
        }
        return block
    }

    // MARK: Blocks

    private mutating func change(_ old: MarkdownBlock, _ new: MarkdownBlock) {
        switch new.kind {
        case .opaque:
            putDiff(old, new)
        case .table:
            guard let from = old.table, let to = new.table else { return put(new, new.raw) }
            guard let drawn = table(from, to, in: new) else { return putDiff(old, new) }
            put(new, drawn)
        case .rule, .definition:
            unseen = true
            put(new, new.raw)
        case .text, .heading, .item:
            if pictures(old, in: self.old) || pictures(new, in: self.new) {
                keptBefore.removeLast()
                keptAfter.removeLast()
                remove(old)
                add(new)
            } else if old.kind != new.kind, let atoms = Atom.read(new.content, in: self.new) {
                let (places, known) = (count, unseen)
                guard var line = inline(old.content, new.content) else { return putDiff(old, new) }
                if line.isEmpty {
                    line = Self.leading(write(atoms, nil))
                    unseen = known                      // the label tells it
                }
                if count == places { count += 1 }
                put(new, prefix(new) + line + " " + label(.note, labels.restyled))
            } else if let line = inline(old.content, new.content) {
                put(new, line.isEmpty ? new.raw : prefix(new) + line)
            } else {
                putDiff(old, new)
            }
        }
    }

    private mutating func remove(_ block: MarkdownBlock) {
        if block.kind == .definition { unseen = true; return }
        if [.rule, .opaque].contains(block.kind) { keptBefore.append("\n") }
        if block.raw == Footnotes.rule { return }
        var block = block
        block.indent = inside(block)
        // A removed item takes no number: it stands between two parts of its list, and the next goes on as it is drawn.
        if case .item(ordered: true, box: _) = block.kind {
            block.marker = "- " + block.marker.drop { $0 != "[" }
        }
        parted = true                                   // whatever it was, it may stand between two items of a list
        count += 1
        switch block.kind {
        case .rule: put(block, prefix(block) + label(.gone, labels.lineRemoved), removed: true)
        case .opaque: put(block, diff(block.lines, [], in: block), removed: true, asDiff: true)
        default: whole(block, .removed)
        }
    }

    private mutating func add(_ block: MarkdownBlock) {
        if block.kind == .definition {
            unseen = true
            put(block, block.raw)
            return
        }
        if [.rule, .opaque].contains(block.kind) { keptAfter.append("\n") }
        if block.raw == Footnotes.rule { return put(block, block.raw) }
        count += 1
        switch block.kind {
        case .rule:
            put(block, block.raw)
            told(labels.lineAdded, by: block)
        case .opaque: put(block, diff([], block.lines, in: block), asDiff: true)
        default: whole(block, .added)
        }
    }

    /// A label on a line of its own.
    private mutating func told(_ text: String, by block: MarkdownBlock) {
        var note = block
        note.kind = .text
        note.marker = ""
        note.lead = "\n"
        put(note, prefix(note) + label(.note, text))
        lastRemoved = true                              // what follows must not run on from the label
    }

    /// A paragraph of images alone is drawn as images; beside a label it would be drawn as text.
    private func pictures(_ block: MarkdownBlock, in version: Version) -> Bool {
        guard block.kind == .text, block.content.contains("!["),
              let atoms = Atom.read(block.content, in: version) else { return false }
        return atoms.contains { $0.form == .image } && atoms.allSatisfy { $0.form == .image || $0.isBlank }
    }

    /// A block that only one version has.
    private mutating func whole(_ block: MarkdownBlock, _ kind: DocumentChanges.Kind) {
        let removed = kind == .removed
        let version = removed ? old : new
        if !removed, pictures(block, in: version), let atoms = Atom.read(block.content, in: version) {
            keep(block, removed)
            for atom in atoms where atom.form == .image { told(named(labels.imageAdded, atom), by: block) }
            put(block, block.raw)
        } else if let table = block.table {
            keep(block, removed)
            let rows = ([table.header] + table.rows).map { row in
                row.map { cell($0, kind, in: version) }
            }
            put(block, lines(rows, delimiter: table.delimiter, in: block), removed: removed)
        } else if let line = marked(block.content, kind, in: version) {
            keep(block, removed)
            if line.isEmpty { unseen = true }
            put(block, line.isEmpty ? block.raw : prefix(block) + line, removed: removed)
        } else {
            if removed { keptBefore.append("\n") } else { keptAfter.append("\n") }
            put(block, diff(removed ? block.lines : [], removed ? [] : block.lines, in: block), removed: removed, asDiff: true)
        }
    }

    private static func written(_ block: MarkdownBlock) -> String { block.lead + block.raw + "\n" }

    private mutating func keep(_ block: MarkdownBlock, _ removed: Bool) {
        if removed { keptBefore.append(Self.written(block)) } else { keptAfter.append(Self.written(block)) }
    }

    /// A pair whose text takes no marks. Neither side is text to check, so both leave what `write` has just kept; a
    /// blank line in their place keeps what stood around them apart.
    private mutating func putDiff(_ old: MarkdownBlock, _ new: MarkdownBlock) {
        keptBefore[keptBefore.count - 1] = "\n"
        keptAfter[keptAfter.count - 1] = "\n"
        put(new, diff(old.lines, new.lines, in: new, was: old), asDiff: true)
        count += 1
    }

    /// Writes a block after the last one, with the blank line it needs to stay a block of its own.
    private mutating func put(_ block: MarkdownBlock, _ text: String, removed: Bool = false, asDiff: Bool = false) {
        var gap = ""
        if let last {
            let blank = !block.lead.isEmpty
            let depths = (MarkdownBlock.depth(last.quote), MarkdownBlock.depth(block.quote))
            let together = last.isItem && block.isItem && depths.0 == depths.1
            if !removed, !lastRemoved || blank {
                gap = block.lead
            } else if together {
                if blank, !last.lead.isEmpty { gap = block.lead }
            } else {
                // The quote both stand in goes on through the blank line.
                var quote = AgentMarkdown.quoted(block.quote, depth: min(depths.0, depths.1)).0
                while quote.hasSuffix(" ") { quote.removeLast() }
                gap = quote + "\n"
            }
        }
        while let shift = shifts.last, !Self.stands(block, in: shift) { shifts.removeLast() }
        let by = shifts.last?.by ?? 0
        let text = Self.moved(text, by: by, inQuote: shifts.last?.depth ?? 0)
        let given = widened?.column ?? block.column
        if var shift = widened {
            shift.by += by
            shifts.append(shift)
            widened = nil
        }
        out += gap + text + "\n"
        said += gap + (asDiff ? "" : text) + "\n"
        last = block
        lastRemoved = removed
        let depth = MarkdownBlock.depth(block.quote)
        columns.removeAll {
            $0.depth > depth || $0.column > ($0.depth == depth ? block.indent : MarkdownBlock.inset(block.quote, inQuote: $0.depth))
        }
        if block.isItem { columns.append((depth, given)) }
    }

    private static func stands(_ block: MarkdownBlock, in shift: Shift) -> Bool {
        let depth = MarkdownBlock.depth(block.quote)
        if depth == shift.depth { return block.indent >= shift.column }
        let inner = AgentMarkdown.quoted(block.quote, depth: shift.depth).1
        return depth > shift.depth && inner.prefix { $0 == " " }.count >= shift.column
    }

    private static func moved(_ text: String, by: Int, inQuote depth: Int) -> String {
        guard by != 0 else { return text }
        return text.components(separatedBy: "\n").map { line in
            let (quote, rest) = AgentMarkdown.quoted(line, depth: depth)
            let less = min(max(-by, 0), rest.prefix { $0 == " " }.count)
            return quote + String(repeating: " ", count: max(by, 0)) + rest.dropFirst(less)
        }.joined(separator: "\n")
    }

    /// As deep as it was, beside the items it stood with, unless that would make it code where it stands now.
    private func inside(_ block: MarkdownBlock) -> Int {
        let depth = MarkdownBlock.depth(block.quote)
        let column = columns.last { $0.depth == depth && $0.column <= block.indent }?.column ?? 0
        return block.indent > column + 3 ? column : block.indent
    }

    private func prefix(_ block: MarkdownBlock) -> String {
        block.quote + String(repeating: " ", count: block.indent) + block.marker
    }

    /// A fence that shows the lines of a block as a diff.
    private func diff(_ old: [String], _ new: [String], in block: MarkdownBlock,
                      was: MarkdownBlock? = nil) -> String {
        // Only the quote the block is in: a `>` in code is code.
        func bare(_ line: String, _ quote: String) -> String {
            AgentMarkdown.quoted(line, depth: MarkdownBlock.depth(quote)).1
        }
        let old = old.map { bare($0, (was ?? block).quote) }, new = new.map { bare($0, block.quote) }
        let lines = DocumentChanges.diffLines(old, new)
        let ticks = lines.map { line in
            line.split(whereSeparator: { $0 != "`" }).map(\.count).max() ?? 0
        }.max() ?? 0
        let fence = String(repeating: "`", count: max(3, ticks + 1))
        // Under a list item a fence stands in the item's text, never at a depth that would make it more code.
        let before = block.quote + String(repeating: " ", count: inside(block))
        return ([fence + "diff"] + lines + [fence]).map { before + $0 }.joined(separator: "\n")
    }

    // MARK: Tables

    /// The two tables as one. Nil when that is too large to draw: many columns gone and many rows come are, together, far
    /// more cells than either table has.
    private mutating func table(_ old: MarkdownBlock.Table, _ new: MarkdownBlock.Table, in block: MarkdownBlock) -> String? {
        let same = old.header.count == new.header.count
        let columns: [Row] = same ? new.header.indices.map { .both($0, $0) }
            : Self.rows(old.header, new.header, bags: (old.header.map(Self.words), new.header.map(Self.words)))
        let keys = (old.rows.map { $0.joined(separator: "\n") }, new.rows.map { $0.joined(separator: "\n") })
        let body = Self.rows(keys.0, keys.1, bags: (keys.0.map(Self.words), keys.1.map(Self.words)))
        guard columns.count * (body.count + 1) <= MarkdownBlock.mostCells else { return nil }
        let delimiter = columns.map { column in
            switch column {
            case .both(let i, let j):
                if old.delimiter[i] != new.delimiter[j] { unseen = true }
                return new.delimiter[j]
            case .removed(let i): return old.delimiter[i]
            case .added(let j): return new.delimiter[j]
            }
        }
        func cells(_ from: [String]?, _ to: [String]?) -> [String] {
            columns.map { column in
                switch (column, from, to) {
                case (.both(let i, let j), let from?, let to?): cell(from[i], to[j])
                case (.both(let i, _), let from?, nil), (.removed(let i), let from?, _):
                    cell(from[i], .removed, in: self.old)
                case (.both(_, let j), nil, let to?), (.added(let j), _, let to?):
                    cell(to[j], .added, in: self.new)
                default: "\u{00A0}"
                }
            }
        }
        let start = count
        var rows = [cells(old.header, new.header)]
        for row in body {
            switch row {
            case .both(let i, let j): rows.append(cells(old.rows[i], new.rows[j]))
            case .removed(let i):
                rows.append(cells(old.rows[i], nil))
                if old.rows[i].allSatisfy(Self.empty) { unseen = true }
                count += 1
            case .added(let j):
                rows.append(cells(nil, new.rows[j]))
                if new.rows[j].allSatisfy(Self.empty) { unseen = true }
                count += 1
            }
        }
        for column in columns {
            switch column {
            case .both: continue
            case .removed(let i):
                count += 1
                if ([old.header] + old.rows).allSatisfy({ Self.empty($0[i]) }) { unseen = true }
            case .added(let j):
                count += 1
                if ([new.header] + new.rows).allSatisfy({ Self.empty($0[j]) }) { unseen = true }
            }
        }
        if count == start, !unseen { unseen = true }
        return lines(rows, delimiter: delimiter, in: block)
    }

    private static func empty(_ cell: String) -> Bool { cell.allSatisfy(\.isWhitespace) }

    private func lines(_ rows: [[String]], delimiter: [String], in block: MarkdownBlock) -> String {
        let before = block.quote + String(repeating: " ", count: block.indent)
        var all = rows
        all.insert(delimiter, at: 1)
        return all.map { before + "| " + $0.joined(separator: " | ") + " |" }.joined(separator: "\n")
    }

    private mutating func cell(_ old: String, _ new: String) -> String {
        if self.old.named(old) == self.new.named(new), self.old.definitions(for: old) == self.new.definitions(for: new) {
            return new.isEmpty ? "\u{00A0}" : new
        }
        let (from, to) = (Self.words(ofCell: unescaped(old)), Self.words(ofCell: unescaped(new)))
        let line = inline(from, to) ?? plain(unescaped(old), .removed) + plain(unescaped(new), .added)
        return line.isEmpty ? (new.isEmpty ? "\u{00A0}" : new) : escaped(line)
    }

    private func cell(_ text: String, _ kind: DocumentChanges.Kind, in version: Version) -> String {
        let line = marked(Self.words(ofCell: unescaped(text)), kind, in: version) ?? plain(unescaped(text), kind)
        return line.isEmpty ? "\u{00A0}" : escaped(line)
    }

    /// A cell read alone: what would start a list, a heading or a quote on a line of its own starts nothing there.
    private static func words(ofCell cell: String) -> String {
        let line = leading(cell)
        return line.hasPrefix("#") || line.hasPrefix(">") || line.hasPrefix("* ") ? "\\" + line : line
    }

    private func unescaped(_ cell: String) -> String { cell.replacingOccurrences(of: "\\|", with: "|") }

    /// Every pipe is escaped once, in code too: a cell is cut before its text is read.
    private func escaped(_ cell: String) -> String { unescaped(cell).replacingOccurrences(of: "|", with: "\\|") }

    // MARK: Text

    /// The newer text with the words that changed marked; empty when it reads the same. Nil when it is not plain text.
    private mutating func inline(_ old: String, _ new: String) -> String? {
        guard let from = Atom.read(old, in: self.old),
              let to = Atom.read(new, in: self.new) else { return nil }
        let runs = Self.runs(from, to)
        let marked = runs.map { $0.kind != nil && !$0.atoms.allSatisfy(\.isBlank) }
        if !marked.contains(true) {
            // Footnotes that only took another number are no change; the rest is Markdown that reads the same.
            if !from.contains(where: \.isFootnote) || from.map(\.key) != to.map(\.key) { unseen = true }
            return ""
        }
        var places = 0
        for (index, run) in runs.enumerated() where run.kind != nil {
            if marked[index] {
                if index == 0 || runs[index - 1].kind != .removed || !marked[index - 1] { places += 1 }
            } else if !(index > 0 && marked[index - 1]), !(index + 1 < runs.count && marked[index + 1]) {
                unseen = true                           // a space alone takes no mark; beside a marked word it goes with it
            }
        }
        count += places
        // A long text rewritten from end to end reads better with the new one on its own line.
        let apart = runs.count == 2 && runs[0].kind == .removed && runs[1].kind == .added && old.count > 80
        var line = ""
        for (index, run) in runs.enumerated() {
            if index > 0, runs[index - 1].kind == .removed, run.kind == .added {
                line += apart ? "<br>" : run.whole ? " " : ""       // two sentences, not one word for another
            }
            line = Self.joined(line, write(run.atoms, run.kind))
        }
        line = Self.leading(line)
        if says(line, from, to) { return line }
        return plain(from.map(\.text).joined(), .removed) + plain(to.map(\.text).joined(), .added)
    }

    private func marked(_ text: String, _ kind: DocumentChanges.Kind, in version: Version) -> String? {
        guard let atoms = Atom.read(text, in: version) else { return nil }
        if atoms.allSatisfy(\.isBlank) { return "" }
        let line = Self.leading(write(atoms, kind))
        return says(line, kind == .removed ? atoms : [], kind == .removed ? [] : atoms) ? line
            : plain(atoms.map(\.text).joined(), kind)
    }

    /// Text that lost its styles, for the rare one whose styles cannot be written around a mark.
    private func plain(_ text: String, _ kind: DocumentChanges.Kind) -> String {
        text.allSatisfy(\.isWhitespace) ? "" : wrap(Self.escape(text.replacingOccurrences(of: "\n", with: " ")), kind)
    }

    private func says(_ line: String, _ old: [Atom], _ new: [Atom]) -> Bool {
        func text(_ atoms: [Atom]) -> String {
            atoms.filter { ![.image, .footnote, .lineBreak].contains($0.form) }.map(\.text).joined()
                .replacingOccurrences(of: Self.nothing, with: "").filter { !$0.isWhitespace }
        }
        let drawn = ChangeText.read(line)
        return drawn.before == text(old) && drawn.after == text(new)
    }

    private struct Run {
        /// Nil for what both versions have.
        var kind: DocumentChanges.Kind?
        var atoms: [Atom]
        /// A sentence shown whole, for more than a word or two changed.
        var whole = false
    }

    /// The two texts as one: kept words from the newer, and at each change what went before what came.
    private static func runs(_ old: [Atom], _ new: [Atom]) -> [Run] {
        guard let (removed, added) = WordDiff.steps(from: old.map(\.key), to: new.map(\.key), limit: 3_000) else {
            return [Run(kind: .removed, atoms: old), Run(kind: .added, atoms: new)].filter { !$0.atoms.isEmpty }
        }
        var pieces: [(kind: WordDiff.Kind, was: Atom, now: Atom)] = []
        var i = 0, j = 0
        while i < old.count || j < new.count {
            if removed.contains(i) {
                pieces.append((.removed, old[i], old[i]))
                i += 1
            } else if added.contains(j) {
                pieces.append((.added, new[j], new[j]))
                j += 1
            } else {
                pieces.append((.same, old[i], new[j]))
                i += 1
                j += 1
            }
        }
        return WordDiff.stretches(pieces.map { ($0.kind, $0.now.words) }).flatMap { stretch -> [Run] in
            if !stretch.pairs.isEmpty {
                return stretch.pairs.flatMap { pair in
                    runs(pair.gone.map { pieces[$0].was }, pair.came.map { pieces[$0].now })
                }
            }
            let part = pieces[stretch.range]
            guard stretch.whole else { return chained(part) }
            var gone = part.filter { $0.kind != .added }.map(\.was)
            var came = part.filter { $0.kind != .removed }.map(\.now)
            var space: [Atom] = []
            if let last = came.last, last.isBlank, gone.last?.key == last.key {
                space = [last]
                gone.removeLast()
                came.removeLast()
            }
            return [Run(kind: .removed, atoms: gone, whole: true), Run(kind: .added, atoms: came, whole: true),
                    Run(kind: nil, atoms: space)]
        }.filter { !$0.atoms.isEmpty }
    }

    /// Words changed one after the other read as one change, not as a chain of single ones.
    private static func chained(_ pieces: ArraySlice<(kind: WordDiff.Kind, was: Atom, now: Atom)>) -> [Run] {
        var parts: [(gone: [Atom], came: [Atom], kept: [Atom])] = [([], [], [])]
        for piece in pieces {
            if piece.kind != .same, !parts[parts.count - 1].kept.isEmpty { parts.append(([], [], [])) }
            switch piece.kind {
            case .removed: parts[parts.count - 1].gone.append(piece.was)
            case .added: parts[parts.count - 1].came.append(piece.now)
            case .same: parts[parts.count - 1].kept.append(piece.now)
            }
        }
        var joined: [(gone: [Atom], came: [Atom], kept: [Atom])] = []
        for part in parts {
            if let last = joined.last, !(last.gone.isEmpty && last.came.isEmpty), last.kept.allSatisfy(\.isBlank)
                || last.kept.allSatisfy(\.isBetween) && !(last.gone + part.gone).isEmpty && !(last.came + part.came).isEmpty {
                joined[joined.count - 1].gone += last.kept + part.gone
                joined[joined.count - 1].came += last.kept + part.came
                joined[joined.count - 1].kept = part.kept
            } else {
                joined.append(part)
            }
        }
        return joined.flatMap { part in
            [Run(kind: .removed, atoms: part.gone), Run(kind: .added, atoms: part.came), Run(kind: nil, atoms: part.kept)]
        }
    }

    /// A run of atoms back as Markdown, on one line.
    private func write(_ atoms: [Atom], _ kind: DocumentChanges.Kind?) -> String {
        if atoms.allSatisfy(\.isBlank) {
            return kind == .removed ? "" : atoms.contains { $0.form == .lineBreak } ? "<br>"
                : atoms.map(\.text).joined().replacingOccurrences(of: "\n", with: " ")
        }
        var out = ""
        var index = 0
        while index < atoms.count {
            let first = atoms[index]
            if first.form == .image {
                out += image(first, kind)
                index += 1
                continue
            }
            // As much as one link, or one mark, can hold.
            var end = index + 1
            while end < atoms.count, atoms[end].form != .image, atoms[end].link == first.link,
                  (atoms[end].form == .footnote) == (first.form == .footnote),
                  kind == nil || atoms[end].style.contains(.struck) == first.style.contains(.struck) { end += 1 }
            let group = Array(atoms[index..<end])
            index = end
            let text = styled(group, marked: kind != nil)
            if let kind {
                out = Self.joined(out, wrap(text, kind, struck: first.style.contains(.struck), target: first.link))
            } else if let link = first.link {
                out += "[" + text + "](" + Self.destination(link) + ")"
            } else {
                out += text
            }
        }
        return out
    }

    /// Text with its styles, each around whole words: a space beside a delimiter would stop it being one.
    private func styled(_ atoms: [Atom], marked: Bool) -> String {
        var out = ""
        var index = 0
        while index < atoms.count {
            let style = atoms[index].style
            var end = index + 1
            while end < atoms.count, atoms[end].style == style { end += 1 }
            var inner = atoms[index..<end]
            index = end
            var head = "", tail = ""
            if style != [] {
                while let first = inner.first, first.isBlank { head += text(first, linked: marked); inner.removeFirst() }
                while let last = inner.last, last.isBlank { tail = text(last, linked: marked) + tail; inner.removeLast() }
            }
            var body = inner.map { text($0, linked: marked || $0.link != nil) }.joined()
            if !body.isEmpty {
                if style.contains(.emphasis) { body = "*" + body + "*" }
                if style.contains(.strong) { body = "**" + body + "**" }
                if style.contains(.struck), !marked { body = "~~" + body + "~~" }
            }
            out += head + body + tail
        }
        return out
    }

    private func text(_ atom: Atom, linked: Bool) -> String {
        switch atom.form {
        case .lineBreak: return "<br>"
        case .html: return atom.text
        case .code:
            let ticks = atom.text.split(whereSeparator: { $0 != "`" }).map(\.count).max() ?? 0
            let fence = String(repeating: "`", count: ticks + 1)
            // The parser takes a space from each end where both have one.
            let spaced = atom.text.hasPrefix(" ") && atom.text.hasSuffix(" ") && atom.text.contains { $0 != " " }
            let pad = spaced || atom.text.hasPrefix("`") || atom.text.hasSuffix("`") ? " " : ""
            return fence + pad + atom.text + pad + fence
        case .text, .image, .footnote:
            if !linked, atom.text.hasPrefix("http://") || atom.text.hasPrefix("https://") {
                return "[" + Self.escape(atom.text) + "](" + Self.destination(atom.text) + ")"
            }
            return Self.escape(atom.text)
        }
    }

    /// An image cannot be coloured: the one added stays, and a label says so. The one removed is only named.
    private func image(_ atom: Atom, _ kind: DocumentChanges.Kind?) -> String {
        if kind == .removed { return " " + label(.gone, named(labels.imageRemoved, atom)) + " " }
        let image = "![" + Self.escape(atom.text) + "](" + Self.destination(atom.image ?? "") + ")"
        let drawn = atom.link.map { "[" + image + "](" + Self.destination($0) + ")" } ?? image
        return kind == .added ? " " + label(.note, named(labels.imageAdded, atom)) + " " + drawn + " " : drawn
    }

    private func named(_ label: String, _ image: Atom) -> String {
        let name = image.text.trimmingCharacters(in: .whitespacesAndNewlines)
        return name.isEmpty ? label : label + ": " + name
    }

    private func label(_ kind: DocumentChanges.Kind, _ text: String) -> String { wrap(Self.escape(text), kind) }

    private func wrap(_ text: String, _ kind: DocumentChanges.Kind, struck: Bool = false, target: String? = nil) -> String {
        // `~~` beside a space is no delimiter; an entity is the same space to the reader and a sign to the parser.
        func entities(_ space: Substring) -> String { space.unicodeScalars.map { "&#\($0.value);" }.joined() }
        let head = text.prefix(while: \.isWhitespace)
        let rest = text.dropFirst(head.count)
        let tail = rest.suffix(rest.reversed().prefix(while: \.isWhitespace).count)
        let inner = entities(head) + String(rest.dropLast(tail.count)) + entities(tail)
        let to = target?.addingPercentEncoding(withAllowedCharacters: .alphanumerics).map { "?to=" + $0 } ?? ""
        return "[~~\(inner)~~](\(DocumentChanges.scheme):\(kind.rawValue)\(struck ? ",struck" : "")\(to))"
    }

    private static func escape(_ text: String) -> String {
        var out = ""
        for character in text {
            if "\\`*_[]<>&~|#!".contains(character) { out += "\\" }
            out.append(character)
        }
        return out
    }

    private static func destination(_ link: String) -> String {
        var out = ""
        for character in link {
            switch character {
            case "<": out += "%3C"
            case ">": out += "%3E"
            case "|": out += "%7C"
            case "\\": out += "%5C"
            case "\n", "\r", "\r\n": continue
            default: out.append(character)
            }
        }
        return "<" + out + ">"
    }

    /// A character that takes no room.
    static let nothing = "\u{200B}"

    /// After a `<br>` the renderer drops the next text's first space, even past a mark: a character takes its place.
    private static func joined(_ line: String, _ next: String) -> String {
        line + (line.hasSuffix("<br>") && next.hasPrefix("[~~") ? nothing : "") + next
    }

    private static let opening = try! NSRegularExpression(pattern: #"^(?:[-+]|[0-9]{1,9}(?=[.)]))"#)

    /// A line that starts as a list item or a rule would, and is neither.
    private static func leading(_ line: String) -> String {
        let line = String(line.drop { $0 == " " })
        guard let found = opening.firstMatch(in: line, range: NSRange(line.startIndex..., in: line)),
              let range = Range(found.range, in: line) else { return line }
        let sign = line[range]
        return sign == "-" || sign == "+" ? "\\" + line : String(sign) + "\\" + String(line[range.upperBound...])
    }

    // MARK: Pairing

    /// The quote each blank line stands in: outside of one, it ends it.
    private static func blanks(_ lead: String) -> [Int] {
        lead.components(separatedBy: "\n").dropLast().map(MarkdownBlock.depth)
    }

    /// An item's marker without its number, which others give it, and its box, which is seen.
    private static func sign(_ item: MarkdownBlock) -> String {
        String(item.marker.drop { $0.isNumber }.prefix { $0 != "[" })
    }

    /// What makes two blocks the same: their text, where its links go, and which notes it cites.
    private static func key(_ block: MarkdownBlock, in version: Version) -> String {
        switch block.kind {
        case .text, .heading, .item:
            return "\(block.kind) \(MarkdownBlock.depth(block.quote)) \(version.named(block.content))\n"
                + version.definitions(for: block.content)
        case .table:
            return "\(block.kind) \(version.named(block.raw))\n" + version.definitions(for: block.raw)
        default: return "\(block.kind) \(block.raw)"
        }
    }

    /// How a block is written, but for the numbers that others give it.
    private static func wording(_ block: MarkdownBlock, in version: Version) -> String {
        let raw = version.named(block.raw)
        guard let number = block.number, let at = raw.range(of: "\(number)") else { return raw }
        return raw.replacingCharacters(in: at, with: "")
    }

    private static func bag(_ block: MarkdownBlock) -> [String: Int] {
        words(block.content.isEmpty ? block.raw : block.content)
    }

    private static func words(_ text: String) -> [String: Int] {
        WordDiff.tokens(text).reduce(into: [:]) { bag, token in
            if token.first.map(WordDiff.isWord) == true { bag[token, default: 0] += 1 }
        }
    }

    /// Both lists in one order: what is equal, what is a rewording of the other, and what only one has.
    private static func rows(_ old: [String], _ new: [String], bags: ([[String: Int]], [[String: Int]]),
                             alike: (Int, Int) -> Bool = { _, _ in true }) -> [Row] {
        var out: [Row] = []
        var i = 0, j = 0
        for (a, b) in matches(old, new) + [(old.count, new.count)] {
            // A stretch rewritten from end to end is compared a part at a time, to bound the work.
            let parts = max(1, (max(a - i, b - j) + 199) / 200)
            for part in 0..<parts {
                let left = (i + (a - i) * part / parts)..<(i + (a - i) * (part + 1) / parts)
                let right = (j + (b - j) * part / parts)..<(j + (b - j) * (part + 1) / parts)
                out += pairs(left, right, bags) { old[$0] == new[$1] ? 1 : alike($0, $1) ? nil : 0 }
            }
            if a < old.count, b < new.count { out.append(.both(a, b)) }
            i = a + 1
            j = b + 1
        }
        return out
    }

    /// Equal entries in order, anchored on those that appear once on each side.
    private static func matches(_ old: [String], _ new: [String]) -> [(Int, Int)] {
        var found: [(Int, Int)] = []
        var left = [(0..<old.count, 0..<new.count)]
        while var (a, b) = left.popLast() {
            while let i = a.first, let j = b.first, old[i] == new[j] {
                found.append((i, j))
                a = (i + 1)..<a.upperBound
                b = (j + 1)..<b.upperBound
            }
            while let i = a.last, let j = b.last, old[i] == new[j] {
                found.append((i, j))
                a = a.lowerBound..<i
                b = b.lowerBound..<j
            }
            if a.isEmpty || b.isEmpty { continue }
            var once: [String: Int] = [:]
            for i in a { once[old[i]] = once[old[i]] == nil ? i : -1 }
            var seen: [String: Int] = [:]
            for j in b { seen[new[j]] = seen[new[j]] == nil ? j : -1 }
            let candidates = a.compactMap { i -> (Int, Int)? in
                guard once[old[i]] == i, let j = seen[old[i]], j >= 0 else { return nil }
                return (i, j)
            }
            let anchors = rising(candidates)
            if anchors.isEmpty { continue }
            found += anchors
            var i = a.lowerBound, j = b.lowerBound
            for (x, y) in anchors + [(a.upperBound, b.upperBound)] {
                left.append((i..<x, j..<y))
                i = min(x + 1, a.upperBound)
                j = min(y + 1, b.upperBound)
            }
        }
        return found.sorted { $0.0 < $1.0 }
    }

    /// The longest run of candidates that also rises on the newer side.
    private static func rising(_ candidates: [(Int, Int)]) -> [(Int, Int)] {
        var tails: [Int] = []
        var before = [Int?](repeating: nil, count: candidates.count)
        for (index, candidate) in candidates.enumerated() {
            var low = 0, high = tails.count
            while low < high {
                let middle = (low + high) / 2
                if candidates[tails[middle]].1 < candidate.1 { low = middle + 1 } else { high = middle }
            }
            if low > 0 { before[index] = tails[low - 1] }
            if low == tails.count { tails.append(index) } else { tails[low] = index }
        }
        var out: [(Int, Int)] = []
        var at = tails.last
        while let index = at {
            out.append(candidates[index])
            at = before[index]
        }
        return out.reversed()
    }

    /// Between two equal entries: those that share enough words are one entry reworded, by the rule WordDiff has.
    private static func pairs(_ old: Range<Int>, _ new: Range<Int>, _ bags: ([[String: Int]], [[String: Int]]),
                              known: (Int, Int) -> Double?) -> [Row] {
        if old.isEmpty { return new.map { .added($0) } }
        if new.isEmpty { return old.map { .removed($0) } }
        // One for one between the same neighbours is a replacement, whatever words they share.
        if old.count == 1, new.count == 1, known(old.lowerBound, new.lowerBound) != 0 {
            return [.both(old.lowerBound, new.lowerBound)]
        }
        func likeness(_ i: Int, _ j: Int) -> Double {
            if let known = known(i, j) { return known }
            let (a, b) = (bags.0[i], bags.1[j])
            let most = max(a.values.reduce(0, +), b.values.reduce(0, +))
            guard most > 0 else { return 0 }
            let shared = a.reduce(0) { $0 + min($1.value, b[$1.key] ?? 0) }
            return shared * 4 >= most ? Double(shared) / Double(most) : 0
        }
        let (n, m) = (old.count, new.count)
        var like = [[Double]](repeating: [Double](repeating: 0, count: m), count: n)
        var best = [[Double]](repeating: [Double](repeating: 0, count: m + 1), count: n + 1)
        for i in stride(from: n - 1, through: 0, by: -1) {
            for j in stride(from: m - 1, through: 0, by: -1) {
                like[i][j] = likeness(old.lowerBound + i, new.lowerBound + j)
                best[i][j] = max(best[i + 1][j], best[i][j + 1], like[i][j] > 0 ? like[i][j] + best[i + 1][j + 1] : 0)
            }
        }
        var out: [Row] = []
        var added: [Row] = []
        var i = 0, j = 0
        while i < n || j < m {
            if i < n, j < m, like[i][j] > 0, best[i][j] == like[i][j] + best[i + 1][j + 1] {
                out += added + [.both(old.lowerBound + i, new.lowerBound + j)]
                added = []
                i += 1
                j += 1
            } else if i < n, best[i][j] == best[i + 1][j] {
                out.append(.removed(old.lowerBound + i))        // what went stands before what came
                i += 1
            } else {
                added.append(.added(new.lowerBound + j))
                j += 1
            }
        }
        return out + added
    }
}

private extension Atom {
    var isFootnote: Bool { form == .footnote }
}
