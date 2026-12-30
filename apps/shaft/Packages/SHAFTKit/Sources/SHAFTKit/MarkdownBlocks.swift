import Foundation

/// A Markdown source cut into the blocks a reader sees: a paragraph, a heading, one list item, a table, a fence. Each
/// keeps its own lines, so what did not change is drawn from exactly what was written.
struct MarkdownBlock {
    enum Kind: Hashable {
        case text
        case heading(Int)
        case item(ordered: Bool, box: String)
        case table
        case rule
        /// A link reference definition: it draws nothing.
        case definition
        /// Code and HTML: nothing can be marked inside one.
        case opaque
    }

    struct Table {
        var header: [String]
        var delimiter: [String]
        var rows: [[String]]
    }

    var kind: Kind
    /// The blank lines before it, as written.
    var lead: String
    var quote: String
    var indent: Int
    /// What comes before the text on its first line: hashes, a list marker, a task's box.
    var marker = ""
    /// The text without markers, quote signs or indentation. Lines are kept apart, as they carry hard breaks.
    var content = ""
    var lines: [String]
    var table: Table?
    /// The number an ordered item is drawn with: its list counts up from its first, whatever the source says after it.
    var drawn: Int?
    /// An item that begins a list.
    var starts = false

    var raw: String { lines.joined(separator: "\n") }
    var isItem: Bool { if case .item = kind { true } else { false } }
    /// Its content is text that takes marks, whatever form it is in.
    var isText: Bool {
        switch kind {
        case .text, .heading, .item: true
        case .table, .rule, .definition, .opaque: false
        }
    }
    /// The column its children start at.
    var column: Int { isItem ? indent + marker.prefix { $0 != "[" }.count : indent }

    /// A list still open where a line stands, by its last item.
    private struct Level {
        var depth: Int
        var column: Int
        /// The bullet, or what follows the number: another one begins another list.
        var sign: Character?
        var number: Int
    }

    static func parse(_ source: String) -> [MarkdownBlock] {
        let lines = source.replacingOccurrences(of: "\r\n", with: "\n").replacingOccurrences(of: "\r", with: "\n")
            .components(separatedBy: "\n")
        var out: [MarkdownBlock] = []
        var lead: [String] = []
        /// The last block still takes lines: a paragraph or an item with no blank line since.
        var open = false
        var levels: [Level] = []
        var index = 0

        /// `within` is how many of the open lists the block stands in: it closes the others.
        func add(_ block: MarkdownBlock, _ within: Int) {
            var block = block
            levels.removeLast(levels.count - within)
            block.lead = lead.map { $0 + "\n" }.joined()
            lead = []
            out.append(block)
        }

        while index < lines.count {
            let line = lines[index]
            let (quote, body) = AgentMarkdown.quoted(line)
            let (indent, rest) = AgentMarkdown.indentation(body)
            let text = String(rest)
            let at = depth(quote)
            if text.allSatisfy(\.isWhitespace) {
                levels.removeAll { $0.depth > at }      // a blank line outside a quote ends it
                lead.append(line)
                open = false
                index += 1
                continue
            }
            if open, let last = out.last, depth(last.quote) < at { open = false }
            let within = levels.prefix { level in
                level.depth < at ? inset(line, inQuote: level.depth) >= level.column : level.depth == at && indent >= level.column
            }.count
            let base = within > 0 && levels[within - 1].depth == at ? levels[within - 1].column : 0
            // The line stands in the paragraph itself, not beside the item or the quote that paragraph is in.
            let running = open && out.last?.content.isEmpty == false
            let inParagraph = running && within == levels.count && out.last.map { depth($0.quote) } == at
            if running, indent >= base + 4 {            // too deep to begin anything: the paragraph goes on
                out[out.count - 1].content += "\n" + text
                out[out.count - 1].lines.append(line)
                index += 1
                continue
            }

            // A fence, to its close or the end of its container.
            if indent - base <= 3, let mark = text.first, mark == "`" || mark == "~" {
                let length = text.prefix { $0 == mark }.count
                if length >= 3, mark != "`" || !text.dropFirst(length).contains("`") {
                    var taken = [line]
                    index += 1
                    while index < lines.count {
                        let (inner, content) = AgentMarkdown.quoted(lines[index], depth: depth(quote))
                        let (width, close) = AgentMarkdown.indentation(content)
                        guard depth(inner) == at, width >= base || close.allSatisfy(\.isWhitespace) else { break }
                        taken.append(lines[index])
                        index += 1
                        let run = close.prefix { $0 == mark }.count
                        if width - base <= 3, run >= length, close.dropFirst(run).allSatisfy(\.isWhitespace) { break }
                    }
                    add(MarkdownBlock(kind: .opaque, lead: "", quote: quote, indent: indent, lines: taken), within)
                    open = false
                    continue
                }
            }
            if !open, indent >= base + 4 {              // indented code
                var taken: [String] = []
                while index < lines.count {
                    let (inner, content) = AgentMarkdown.quoted(lines[index])
                    let (width, code) = AgentMarkdown.indentation(content)
                    guard inner == quote, !code.allSatisfy(\.isWhitespace), width >= base + 4 else { break }
                    taken.append(lines[index])
                    index += 1
                }
                add(MarkdownBlock(kind: .opaque, lead: "", quote: quote, indent: indent, lines: taken), within)
                continue
            }
            if inParagraph, let last = out.last, last.kind == .text, text.first == "=" || text.first == "-",
               match(underline, text) != nil {
                out[out.count - 1].kind = .heading(text.first == "=" ? 1 : 2)
                out[out.count - 1].marker = text.first == "=" ? "# " : "## "
                out[out.count - 1].lines.append(line)
                open = false
                index += 1
                continue
            }
            if let found = match(heading, text) {
                let hashes = part(found, 1, text)
                var content = part(found, 2, text)
                if let closing = match(headingClose, content) { content = String(content[..<range(closing, 0, content).lowerBound]) }
                add(MarkdownBlock(kind: .heading(hashes.count), lead: "", quote: quote, indent: indent,
                                  marker: hashes + " ", content: content.trimmingCharacters(in: .whitespaces), lines: [line]), within)
                open = false
                index += 1
                continue
            }
            if match(rule, text) != nil {
                add(MarkdownBlock(kind: .rule, lead: "", quote: quote, indent: indent, lines: [line]), within)
                open = false
                index += 1
                continue
            }
            if let found = match(item, text) {
                let sign = part(found, 1, text)
                let ordered = sign.first?.isNumber == true
                if !inParagraph || (!part(found, 4, text).isEmpty && (!ordered || Int(sign.dropLast()) == 1)) {
                    let gap = part(found, 2, text)
                    let box = part(found, 3, text)
                    var block = MarkdownBlock(kind: .item(ordered: ordered, box: box.lowercased()), lead: "", quote: quote,
                                              indent: indent,
                                              marker: sign + (gap.isEmpty ? " " : gap) + (box.isEmpty ? "" : box + " "),
                                              content: part(found, 4, text), lines: [line])
                    // The next item of the innermost list this line is not inside, if it has the same sign.
                    let sibling = within < levels.count && levels[within].depth == at && levels[within].sign == sign.last
                    let number = sibling ? levels[within].number + 1 : block.number ?? 1
                    block.drawn = ordered ? number : nil
                    block.starts = !sibling
                    add(block, within)
                    levels.append(Level(depth: at, column: block.column, sign: sign.last, number: number))
                    open = true
                    index += 1
                    continue
                }
            }
            if text.contains("|"), index + 1 < lines.count {
                let below = AgentMarkdown.quoted(lines[index + 1])
                let header = cells(text)
                if depth(below.0) == at, let delimiter = delimiter(below.1), delimiter.count == header.count {
                    var taken = [line, lines[index + 1]]
                    index += 2
                    while index < lines.count {
                        let (inner, row) = AgentMarkdown.quoted(lines[index])
                        guard depth(inner) == at, row.contains("|") else { break }
                        taken.append(lines[index])
                        index += 1
                    }
                    open = false
                    // A few lines can name millions of empty cells: those are compared as lines.
                    guard header.count * taken.count <= mostCells else {
                        add(MarkdownBlock(kind: .opaque, lead: "", quote: quote, indent: indent, lines: taken), within)
                        continue
                    }
                    // As the parser does: a short row is filled, and what is past the last column is not drawn.
                    let rows = taken.dropFirst(2).map { row in
                        let given = cells(AgentMarkdown.quoted(row).1)
                        return Array((given + Array(repeating: "", count: max(0, header.count - given.count)))
                            .prefix(header.count))
                    }
                    add(MarkdownBlock(kind: .table, lead: "", quote: quote, indent: indent, lines: taken,
                                      table: Table(header: header, delimiter: delimiter, rows: rows)), within)
                    continue
                }
            }
            if !open, match(definition, text) != nil {
                add(MarkdownBlock(kind: .definition, lead: "", quote: quote, indent: indent, lines: [line]), within)
                index += 1
                continue
            }
            if match(html, text) != nil {
                var taken: [String] = []
                let comment = text.hasPrefix("<!--")
                while index < lines.count {
                    let (inner, content) = AgentMarkdown.quoted(lines[index])
                    guard inner == quote, comment || !content.allSatisfy(\.isWhitespace) else { break }
                    taken.append(lines[index])
                    index += 1
                    if comment, content.contains("-->") { break }
                }
                add(MarkdownBlock(kind: .opaque, lead: "", quote: quote, indent: indent, lines: taken), within)
                open = false
                continue
            }
            if open {
                out[out.count - 1].content += "\n" + text
                out[out.count - 1].lines.append(line)
            } else {
                add(MarkdownBlock(kind: .text, lead: "", quote: quote, indent: indent, content: text, lines: [line]), within)
                open = true
            }
            index += 1
        }
        return out
    }

    /// The most cells a table is read and drawn with, two versions in one included.
    static let mostCells = 100_000

    /// The number an ordered item is written with.
    var number: Int? { Int(marker.prefix { $0.isNumber }) }

    /// A link definition's label, as links are matched to it.
    var label: String? {
        guard kind == .definition, let line = lines.first else { return nil }
        let text = AgentMarkdown.quoted(line).1.trimmingCharacters(in: .whitespaces)
        return Self.match(Self.definition, text).map { Self.label(Self.part($0, 1, text)) }
    }

    static func label(_ text: String) -> String {
        text.lowercased().split(whereSeparator: \.isWhitespace).joined(separator: " ")
    }

    /// How far in a line begins, inside that many quotes: where a deeper quote stands in a list.
    static func inset(_ line: String, inQuote depth: Int) -> Int {
        AgentMarkdown.quoted(line, depth: depth).1.prefix { $0 == " " }.count
    }

    static func depth(_ quote: String) -> Int { quote.count { $0 == ">" } }

    /// A row's cells, trimmed: `|` splits unless it is escaped, and the outer pipes are optional.
    static func cells(_ line: String) -> [String] {
        var parts: [String] = [""]
        var escaped = false
        for character in line.trimmingCharacters(in: .whitespaces) {
            if character == "|", !escaped { parts.append("") } else { parts[parts.count - 1].append(character) }
            escaped = character == "\\" && !escaped
        }
        let trimmed = parts.map { $0.trimmingCharacters(in: CharacterSet(charactersIn: " \t")) }
        var out = trimmed[...]
        if out.count > 1, out.first == "" { out.removeFirst() }
        if out.count > 1, out.last == "" { out.removeLast() }
        return Array(out)
    }

    private static func delimiter(_ line: String) -> [String]? {
        guard line.contains("-") else { return nil }
        let parts = cells(line)
        return parts.allSatisfy { match(dashes, $0) != nil } ? parts : nil
    }

    private static let underline = try! NSRegularExpression(pattern: #"^(?:=+|-+)[ \t]*$"#)
    private static let heading = try! NSRegularExpression(pattern: #"^(#{1,6})(?:[ \t]+(.*))?$"#)
    private static let headingClose = try! NSRegularExpression(pattern: #"(?:^|[ \t]+)#+[ \t]*$"#)
    private static let rule = try! NSRegularExpression(pattern: #"^([-*_])(?:[ \t]*\1){2,}[ \t]*$"#)
    private static let item = try! NSRegularExpression(
        pattern: #"^([-*+]|[0-9]{1,9}[.)])(?=[ \t]|$)(?=([ \t]*))[ \t]*(?:(\[[ xX]\])[ \t]+)?(.*)$"#)
    private static let definition = try! NSRegularExpression(
        pattern: #"^\[([^\]]+)\]:[ \t]*(?:<[^<>]*>|[^\s<]\S*)(?:[ \t]+(?:"[^"]*"|'[^']*'|\([^()]*\)))?[ \t]*$"#)
    private static let dashes = try! NSRegularExpression(pattern: #"^:?-+:?$"#)
    private static let html = try! NSRegularExpression(
        pattern: #"^<(?:!--|\?|![A-Za-z]|/?(?:address|article|aside|blockquote|body|center|details|dialog|div|dl|dt|dd|fieldset|figcaption|figure|footer|form|h[1-6]|head|header|hr|html|iframe|li|main|nav|ol|p|pre|script|section|style|summary|table|tbody|td|tfoot|th|thead|tr|ul)(?:[\s/>]|$))"#,
        options: .caseInsensitive)

    private static func match(_ pattern: NSRegularExpression, _ text: String) -> NSTextCheckingResult? {
        pattern.firstMatch(in: text, range: NSRange(text.startIndex..., in: text))
    }

    private static func range(_ match: NSTextCheckingResult, _ group: Int, _ text: String) -> Range<String.Index> {
        Range(match.range(at: group), in: text) ?? text.endIndex..<text.endIndex
    }

    private static func part(_ match: NSTextCheckingResult, _ group: Int, _ text: String) -> String {
        String(text[range(match, group, text)])
    }
}
