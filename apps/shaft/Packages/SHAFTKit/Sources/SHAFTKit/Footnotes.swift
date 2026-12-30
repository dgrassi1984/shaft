import Foundation

/// GFM footnotes (`[^label]` and `[^label]: text`), parsed to the shared spec (supervisor/tests/footnotes.json) and
/// rewritten into plain Markdown for renderers that do not parse footnotes natively.
public enum Footnotes {
    public static let scheme = "shaft-footnote"
    public static let rule = "_ _ _ _ _"
    public static let referencePattern = #"\[([⁰¹²³⁴⁵⁶⁷⁸⁹]+)\]\((\#(scheme):[0-9]+)\)"#
    private static let referenceRegex = try! NSRegularExpression(pattern: referencePattern)

    public struct Parsed: Equatable, Sendable {
        public let body: String
        public let notes: [String]

        public init(body: String, notes: [String]) {
            self.body = body
            self.notes = notes
        }
    }

    /// The 1-based footnote number named by a `shaft-footnote:<n>` link, or nil for any other link.
    public static func number(in url: URL?) -> Int? {
        guard let url, url.scheme == scheme else { return nil }
        let raw = url.absoluteString.dropFirst(scheme.count + 1)
        guard !raw.isEmpty, raw.allSatisfy({ $0.isASCII && $0.isNumber }), let n = Int(raw), n > 0 else { return nil }
        return n
    }

    public static func referenceNumber(in url: URL?, text: String) -> Int? {
        guard let number = number(in: url), url?.absoluteString == "\(scheme):\(number)",
              text == superscript(number) else { return nil }
        return number
    }

    /// Splits at the generated separator. The tail includes the separator and its surrounding newlines.
    public static func splitDrawn(_ text: String) -> (body: Substring, tail: Substring)? {
        guard let separator = text.range(of: "\n\n\(rule)\n\n1.", options: .backwards) else { return nil }
        let body = text[..<separator.lowerBound]
        let range = NSRange(body.startIndex..<body.endIndex, in: text)
        var hasReference = false
        referenceRegex.enumerateMatches(in: text, range: range) { match, _, stop in
            guard let match, let label = Range(match.range(at: 1), in: text),
                  let target = Range(match.range(at: 2), in: text),
                  referenceNumber(in: URL(string: String(text[target])), text: String(text[label])) != nil
            else { return }
            hasReference = true
            stop.pointee = true
        }
        guard hasReference else { return nil }
        return (body, text[separator.lowerBound...])
    }

    /// Parses footnotes from `markdown`. Used definitions are removed from `body` and returned in `notes` in
    /// first-reference order; each reference is replaced by `reference(number)`.
    public static func parse(_ markdown: String, reference: (Int) -> String = { "⟦\($0)⟧" }) -> Parsed {
        guard containsMarker(markdown) else { return Parsed(body: markdown, notes: []) }
        let scanning = normalizeNewlines(markdown)
        let result = process(scanning, escapeLiterals: false, reference: reference)
        guard result.changed else { return Parsed(body: markdown, notes: []) }
        return Parsed(body: result.body, notes: result.notes)
    }

    /// Rewrites footnotes for Foundation's Markdown parser and MarkdownUI: references become superscript links
    /// (`[¹](shaft-footnote:1)`), used definitions are removed and appended after a rule as an ordered list, and
    /// literal definitions are escaped as `\[^x]:` so they are not eaten as link definitions. Idempotent.
    public static func drawn(_ markdown: String) -> String {
        guard containsMarker(markdown) else { return markdown }
        let scanning = normalizeNewlines(markdown)
        let result = process(scanning, escapeLiterals: true) { number in
            "[\(superscript(number))](\(scheme):\(number))"
        }
        guard result.changed else { return markdown }
        guard !result.notes.isEmpty else { return result.body }
        var prefix = result.body
        while prefix.hasSuffix("\n") { prefix.removeLast() }
        if let closing = result.closingFence { prefix += "\n" + closing }
        let list = formatNotes(result.notes)
        let tail = scanning.hasSuffix("\n") ? "\n" : ""
        return prefix + "\n\n\(rule)\n\n" + list + tail
    }

    /// Unicode superscript digits for a positive footnote number.
    static func superscript(_ number: Int) -> String {
        let digits: [Character: Character] = [
            "0": "\u{2070}", "1": "\u{00B9}", "2": "\u{00B2}", "3": "\u{00B3}", "4": "\u{2074}",
            "5": "\u{2075}", "6": "\u{2076}", "7": "\u{2077}", "8": "\u{2078}", "9": "\u{2079}",
        ]
        return String(String(number).map { digits[$0] ?? $0 })
    }

    // MARK: - Core processing

    private struct Line {
        let start: String.Index
        let contentEnd: String.Index
        let lineEnd: String.Index
        let content: Substring
    }

    private struct Note {
        let key: String
        let start: String.Index
        let end: String.Index
        let bracketStart: String.Index
        let text: String
    }

    private struct Ref {
        let start: String.Index
        let end: String.Index
        let key: String
    }

    private struct Edit {
        let start: String.Index
        let end: String.Index
        let replacement: String
    }

    private struct ScanResult {
        let definitions: [Note]
        let refs: [Ref]
        let literalDefBrackets: [String.Index]
        let closingFence: String?
    }

    private struct ProcessResult {
        let body: String
        let notes: [String]
        let changed: Bool
        let closingFence: String?
    }

    private static let maxDepth = 16

    private static func containsMarker<S: StringProtocol>(_ text: S) -> Bool {
        var prevBracket = false
        for byte in text.utf8 {
            if prevBracket && byte == 0x5E { return true }
            prevBracket = (byte == 0x5B)
        }
        return false
    }

    private static func normalizeNewlines(_ text: String) -> String {
        guard text.utf8.contains(0x0D) else { return text }
        return text.replacingOccurrences(of: "\r\n", with: "\n").replacingOccurrences(of: "\r", with: "\n")
    }

    private static func process(_ text: String, escapeLiterals: Bool,
                                reference: (Int) -> String) -> ProcessResult {
        let scanned = scan(text, collectDefinitions: true)
        var firstIndex: [String: Int] = [:]
        for (idx, def) in scanned.definitions.enumerated() where firstIndex[def.key] == nil {
            firstIndex[def.key] = idx
        }
        var numbers: [String: Int] = [:]
        var order: [Int] = []

        func number(for key: String) -> Int? {
            guard let defIdx = firstIndex[key] else { return nil }
            if let existing = numbers[key] { return existing }
            let next = order.count + 1
            numbers[key] = next
            order.append(defIdx)
            return next
        }

        func referenceEdit(_ ref: Ref, in source: String, number: Int) -> Edit {
            let utf8 = source.utf8
            if escapeLiterals, ref.start > utf8.startIndex {
                let bang = utf8.index(before: ref.start)
                if utf8[bang] == 0x21 {
                    var start = bang
                    while start > utf8.startIndex, utf8[utf8.index(before: start)] == 0x5C {
                        utf8.formIndex(before: &start)
                    }
                    if utf8.distance(from: start, to: bang).isMultiple(of: 2) {
                        return Edit(start: bang, end: ref.end, replacement: "\\!" + reference(number))
                    }
                }
            }
            return Edit(start: ref.start, end: ref.end, replacement: reference(number))
        }

        var bodyEdits: [Edit] = []
        for ref in scanned.refs {
            if let n = number(for: ref.key) {
                bodyEdits.append(referenceEdit(ref, in: text, number: n))
            }
        }

        var renderedNotes: [String] = []
        var notePos = 0
        while notePos < order.count {
            let noteText = scanned.definitions[order[notePos]].text
            let noteScan = scan(noteText, collectDefinitions: false)
            var noteEdits: [Edit] = []
            for ref in noteScan.refs {
                if let n = number(for: ref.key) {
                    noteEdits.append(referenceEdit(ref, in: noteText, number: n))
                }
            }
            if escapeLiterals {
                for bracket in noteScan.literalDefBrackets {
                    noteEdits.append(Edit(start: bracket, end: bracket, replacement: "\\"))
                }
            }
            renderedNotes.append(apply(noteEdits, to: noteText))
            notePos += 1
        }

        for (idx, def) in scanned.definitions.enumerated() {
            if firstIndex[def.key] == idx, numbers[def.key] != nil {
                bodyEdits.append(Edit(start: def.start, end: def.end, replacement: ""))
            } else if escapeLiterals {
                bodyEdits.append(Edit(start: def.bracketStart, end: def.bracketStart, replacement: "\\"))
            }
        }
        if escapeLiterals {
            for bracket in scanned.literalDefBrackets {
                bodyEdits.append(Edit(start: bracket, end: bracket, replacement: "\\"))
            }
        }

        guard !bodyEdits.isEmpty || !renderedNotes.isEmpty else {
            return ProcessResult(body: text, notes: [], changed: false, closingFence: nil)
        }
        return ProcessResult(body: apply(bodyEdits, to: text), notes: renderedNotes, changed: true,
                             closingFence: scanned.closingFence)
    }

    private static func apply(_ edits: [Edit], to text: String) -> String {
        guard !edits.isEmpty else { return text }
        let sorted = edits.sorted { $0.start < $1.start }
        var out = ""
        out.reserveCapacity(text.utf8.count)
        var pos = text.startIndex
        for edit in sorted {
            if edit.start > pos { out += text[pos..<edit.start] }
            out += edit.replacement
            pos = edit.end
        }
        if pos < text.endIndex { out += text[pos..<text.endIndex] }
        return out
    }

    // MARK: - Block and inline scanner

    private static func splitLines(_ text: String) -> [Line] {
        var lines: [Line] = []
        let utf8 = text.utf8
        var i = utf8.startIndex
        while i < utf8.endIndex {
            let lineStart = i
            while i < utf8.endIndex, utf8[i] != 0x0A, utf8[i] != 0x0D {
                i = utf8.index(after: i)
            }
            let contentEnd = i
            if i < utf8.endIndex {
                let b = utf8[i]
                i = utf8.index(after: i)
                if b == 0x0D, i < utf8.endIndex, utf8[i] == 0x0A {
                    i = utf8.index(after: i)
                }
            }
            lines.append(Line(start: lineStart, contentEnd: contentEnd, lineEnd: i,
                              content: text[lineStart..<contentEnd]))
        }
        return lines
    }

    private static func scan(_ text: String, collectDefinitions: Bool) -> ScanResult {
        let lines = splitLines(text)
        var definitions: [Note] = []
        var refs: [Ref] = []
        var literalDefBrackets: [String.Index] = []
        var containers: [Int] = []  // 0 for a blockquote; > 0 for a list item's content column
        var fence: (char: UInt8, count: Int)?
        var inIndentedCode = false
        var inline: [(start: String.Index, content: Substring)] = []

        func flush() {
            guard !inline.isEmpty else { return }
            defer { inline.removeAll(keepingCapacity: true) }
            guard inline.contains(where: { containsMarker($0.content) }) else { return }
            if inline.count == 1 {
                let (lineStart, content) = inline[0]
                for ref in scanInline(content, in: text, base: lineStart) {
                    refs.append(ref)
                }
                return
            }
            var joined = ""
            var starts: [Int] = []
            starts.reserveCapacity(inline.count)
            for (idx, part) in inline.enumerated() {
                if idx > 0 { joined.append("\n") }
                starts.append(joined.utf8.count)
                joined += part.content
            }
            var row = 0
            for (relStart, relEnd, key) in scanInlineOffsets(joined) {
                while row + 1 < starts.count, relStart >= starts[row + 1] { row += 1 }
                let rowOffset = relStart - starts[row]
                let refLen = relEnd - relStart
                let absStart = text.utf8.index(inline[row].start, offsetBy: rowOffset)
                let absEnd = text.utf8.index(absStart, offsetBy: refLen)
                refs.append(Ref(start: absStart, end: absEnd, key: key))
            }
        }

        var i = 0
        while i < lines.count {
            var rest = lines[i].content
            var depth = 0
            for pad in containers {
                if pad == 0 {
                    guard let next = matchQuotePrefix(rest) else { break }
                    rest = rest[next...]
                } else if !isBlank(rest) {
                    guard let next = stripIndent(rest, columns: pad) else { break }
                    rest = rest[next...]
                }
                depth += 1
            }
            if depth != containers.count {
                containers.removeSubrange(depth...)
                fence = nil
                inIndentedCode = false
                flush()
            }
            if let open = fence {
                if isFenceClose(rest, char: open.char, count: open.count) { fence = nil }
                i += 1
                continue
            }
            if inIndentedCode {
                if isBlank(rest) || isIndentedFour(rest) != nil {
                    i += 1
                    continue
                }
                inIndentedCode = false
            }
            while containers.count < maxDepth {
                if let next = matchQuotePrefix(rest) {
                    flush()
                    containers.append(0)
                    rest = rest[next...]
                } else if let item = matchListItem(rest), item.indent <= 3, !isBlank(item.content),
                          (inline.isEmpty || !item.ordered || item.number == 1
                           || depth != containers.count || rest.startIndex == lines[i].start) {
                    flush()
                    containers.append(item.contentColumn)
                    rest = item.content
                } else {
                    break
                }
            }
            let defMatch = matchFootnoteDef(rest)
            if let defMatch, collectDefinitions, containers.isEmpty {
                flush()
                let (nextIdx, note) = parseNote(lines: lines, at: i, marker: defMatch)
                definitions.append(note)
                i = nextIdx
                continue
            }
            if let opened = matchFenceOpen(rest) {
                fence = opened
                flush()
            } else if isBlank(rest) {
                flush()
            } else if inline.isEmpty, isIndentedFour(rest) != nil {
                inIndentedCode = true
                flush()
            } else if isThematicBreak(rest) {
                flush()
            } else if let headingText = matchATXHeading(rest) {
                flush()
                if !headingText.isEmpty {
                    inline.append((headingText.startIndex, headingText))
                    flush()
                }
            } else if let defMatch {
                // Literal footnote definition inside a quote, list item, or note.
                flush()
                literalDefBrackets.append(defMatch.bracketStart)
                let after = rest[defMatch.markerEnd...]
                if !after.isEmpty {
                    inline.append((after.startIndex, after))
                    flush()
                }
            } else if isLinkRefDef(rest) {
                flush()
            } else {
                inline.append((rest.startIndex, rest))
            }
            i += 1
        }
        flush()
        let closingFence = fence.map { open in
            containers.map { $0 == 0 ? "> " : String(repeating: " ", count: $0) }.joined()
                + String(repeating: String(UnicodeScalar(open.char)), count: open.count)
        }
        return ScanResult(definitions: definitions, refs: refs, literalDefBrackets: literalDefBrackets,
                          closingFence: closingFence)
    }

    private static func parseNote(lines: [Line], at startIdx: Int,
                                  marker: DefMatch) -> (nextIdx: Int, note: Note) {
        let firstLine = lines[startIdx]
        let firstContent = trimLeadingHorizontalSpace(firstLine.content[marker.markerEnd...])
        var bodyLines: [Substring] = firstContent.isEmpty ? [] : [firstContent]
        var endIndex = firstLine.lineEnd
        var pendingBlanks = 0
        var fence: (char: UInt8, count: Int)?

        func checkParagraph(_ line: Substring) -> Bool {
            if let open = fence {
                if isFenceClose(line, char: open.char, count: open.count) { fence = nil }
                return false
            }
            if let opened = matchFenceOpen(line) {
                fence = opened
                return false
            }
            return !isBlank(line) && !startsBlock(line) && matchListItem(line) == nil
                && !isLinkRefDef(line) && matchFootnoteDef(line) == nil && isIndentedFour(line) == nil
        }

        var lazy = checkParagraph(firstContent)
        var i = startIdx + 1
        while i < lines.count {
            let line = lines[i].content
            if isBlank(line) {
                pendingBlanks += 1
                i += 1
                continue
            }
            if let dedentIdx = isIndentedFour(line) {
                if pendingBlanks > 0, !bodyLines.isEmpty {
                    for _ in 0..<pendingBlanks { bodyLines.append("") }
                }
                pendingBlanks = 0
                let dedented = line[dedentIdx...]
                bodyLines.append(dedented)
                endIndex = lines[i].lineEnd
                lazy = checkParagraph(dedented)
                i += 1
            } else if pendingBlanks == 0, lazy, checkParagraph(line), !isTableStart(lines, at: i) {
                bodyLines.append(line)
                endIndex = lines[i].lineEnd
                lazy = true
                i += 1
            } else {
                break
            }
        }
        let nextIdx = i - pendingBlanks
        let content = bodyLines.joined(separator: "\n")
        let note = Note(key: marker.label.lowercased(), start: firstLine.start, end: endIndex,
                        bracketStart: marker.bracketStart, text: content)
        return (nextIdx, note)
    }

    // MARK: - Inline reference matching

    private static func scanInline(_ content: Substring, in text: String, base: String.Index) -> [Ref] {
        var refs: [Ref] = []
        let offsets = scanInlineOffsets(String(content))
        for (relStart, relEnd, key) in offsets {
            let absStart = text.utf8.index(base, offsetBy: relStart)
            let absEnd = text.utf8.index(absStart, offsetBy: relEnd - relStart)
            refs.append(Ref(start: absStart, end: absEnd, key: key))
        }
        return refs
    }

    private static func scanInlineOffsets(_ text: String) -> [(Int, Int, String)] {
        let utf8 = text.utf8
        var backtickRuns: [Int: [String.Index]] = [:]
        if utf8.contains(0x60) {
            var j = utf8.startIndex
            while j < utf8.endIndex {
                if utf8[j] == 0x60 {
                    let start = j
                    var len = 0
                    while j < utf8.endIndex, utf8[j] == 0x60 {
                        len += 1
                        j = utf8.index(after: j)
                    }
                    backtickRuns[len, default: []].append(start)
                } else {
                    j = utf8.index(after: j)
                }
            }
        }

        var refs: [(Int, Int, String)] = []
        var i = utf8.startIndex
        let start = utf8.startIndex
        while i < utf8.endIndex {
            let b = utf8[i]
            if b == 0x5C { // backslash escape
                let next = utf8.index(after: i)
                if next < utf8.endIndex, utf8[next] != 0x0A {
                    i = text.unicodeScalars.index(after: next)
                } else {
                    i = next
                }
                continue
            }
            if b == 0x60 { // backtick code span
                let runStart = i
                var size = 0
                while i < utf8.endIndex, utf8[i] == 0x60 {
                    size += 1
                    i = utf8.index(after: i)
                }
                if let candidates = backtickRuns[size], let closeStart = firstIndex(after: runStart, in: candidates) {
                    i = utf8.index(closeStart, offsetBy: size)
                }
                continue
            }
            if b == 0x5B { // '['
                let afterOpen = utf8.index(after: i)
                if afterOpen < utf8.endIndex, utf8[afterOpen] == 0x5E { // '^'
                    let labelStart = utf8.index(after: afterOpen)
                    if let (labelEnd, afterClose) = scanLabel(in: text, from: labelStart) {
                        let startOffset = utf8.distance(from: start, to: i)
                        let endOffset = utf8.distance(from: start, to: afterClose)
                        refs.append((startOffset, endOffset, text[labelStart..<labelEnd].lowercased()))
                        i = afterClose
                        continue
                    }
                }
            }
            i = utf8.index(after: i)
        }
        return refs
    }

    private static func firstIndex(after target: String.Index, in sorted: [String.Index]) -> String.Index? {
        var lo = 0
        var hi = sorted.count
        while lo < hi {
            let mid = lo + (hi - lo) / 2
            if sorted[mid] <= target {
                lo = mid + 1
            } else {
                hi = mid
            }
        }
        return lo < sorted.count ? sorted[lo] : nil
    }

    private static func scanLabel(in text: String, from start: String.Index) -> (String.Index, String.Index)? {
        let scalars = text.unicodeScalars
        var i = start
        while i < scalars.endIndex {
            let scalar = scalars[i]
            if scalar == "]" {
                guard i > start else { return nil }
                return (i, scalars.index(after: i))
            }
            if scalar == "[" || scalar == "\\" || isWhitespaceScalar(scalar) {
                return nil
            }
            i = scalars.index(after: i)
        }
        return nil
    }

    private static func isWhitespaceScalar(_ scalar: UnicodeScalar) -> Bool {
        scalar.properties.isWhitespace || scalar.value == 0x0B || scalar.value == 0x0C
    }

    // MARK: - Drawn output formatting

    private static func formatNotes(_ notes: [String]) -> String {
        var out: [String] = []
        out.reserveCapacity(notes.count)
        for (index, rawNote) in notes.enumerated() {
            let number = index + 1
            let note = AgentMarkdown.normalizedBody(rawNote)
            if note.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                out.append("\(number). \u{00A0}")
                continue
            }
            let marker = "\(number). "
            let pad = String(repeating: " ", count: marker.count)
            var noteLines = note.components(separatedBy: "\n")
            // Close any fence left open inside the note so later notes stay outside the code block.
            var openFence: (char: UInt8, count: Int)?
            for line in noteLines {
                let sub = Substring(line)
                if let open = openFence {
                    if isFenceClose(sub, char: open.char, count: open.count) { openFence = nil }
                } else if let opened = matchFenceOpen(sub) {
                    openFence = opened
                }
            }
            if let open = openFence {
                noteLines.append(String(repeating: String(UnicodeScalar(open.char)), count: open.count))
            }
            let first = Substring(noteLines[0])
            let startsWithBlock = matchFenceOpen(first) != nil || matchListItem(first) != nil
                || matchQuotePrefix(first) != nil || matchATXHeading(first) != nil
                || isThematicBreak(first) || isIndentedFour(first) != nil
                || (noteLines.count > 1 && (isSetextUnderline(Substring(noteLines[1]))
                    || (first.contains("|") && isTableSeparator(Substring(noteLines[1])))))
            if startsWithBlock {
                out.append(marker + "\u{00A0}")
                out.append("")
                for line in noteLines {
                    out.append(line.isEmpty ? "" : pad + line)
                }
            } else {
                out.append(marker + noteLines[0])
                for line in noteLines.dropFirst() {
                    out.append(line.isEmpty ? "" : pad + line)
                }
            }
        }
        return out.joined(separator: "\n")
    }

    // MARK: - Line-level Markdown predicates

    private struct DefMatch {
        let label: Substring
        let bracketStart: String.Index
        let markerEnd: String.Index
    }

    private struct ListItemMatch {
        let indent: Int
        let ordered: Bool
        let number: Int?
        let contentColumn: Int
        let content: Substring
    }

    private static func isBlank(_ s: Substring) -> Bool {
        s.unicodeScalars.allSatisfy(isWhitespaceScalar)
    }

    private static func trimLeadingHorizontalSpace(_ s: Substring) -> Substring {
        var i = s.utf8.startIndex
        while i < s.utf8.endIndex, s.utf8[i] == 0x20 || s.utf8[i] == 0x09 {
            i = s.utf8.index(after: i)
        }
        return s[i...]
    }

    /// Leading ASCII spaces (up to 3), returning `(spaceCount, nextIndex)`. Returns nil if 4+ spaces or a tab leads.
    private static func leadingUpToThreeSpaces(_ s: Substring) -> (Int, String.Index)? {
        var i = s.utf8.startIndex
        var count = 0
        while i < s.utf8.endIndex, s.utf8[i] == 0x20 {
            count += 1
            if count > 3 { return nil }
            i = s.utf8.index(after: i)
        }
        if i < s.utf8.endIndex, s.utf8[i] == 0x09 { return nil }
        return (count, i)
    }

    private static func isIndentedFour(_ s: Substring) -> String.Index? {
        var i = s.utf8.startIndex
        var col = 0
        while i < s.utf8.endIndex, col < 4 {
            let b = s.utf8[i]
            if b == 0x20 {
                col += 1
                i = s.utf8.index(after: i)
            } else if b == 0x09 {
                col += 4 - (col % 4)
                i = s.utf8.index(after: i)
            } else {
                return nil
            }
        }
        return col >= 4 ? i : nil
    }

    private static func stripIndent(_ s: Substring, columns: Int) -> String.Index? {
        var i = s.utf8.startIndex
        var col = 0
        while i < s.utf8.endIndex, col < columns {
            let b = s.utf8[i]
            if b == 0x20 {
                col += 1
                i = s.utf8.index(after: i)
            } else if b == 0x09 {
                col += 4 - (col % 4)
                i = s.utf8.index(after: i)
            } else {
                return nil
            }
        }
        return col >= columns ? i : nil
    }

    private static func matchFootnoteDef(_ s: Substring) -> DefMatch? {
        guard let (_, bracketStart) = leadingUpToThreeSpaces(s) else { return nil }
        let utf8 = s.utf8
        guard bracketStart < utf8.endIndex, utf8[bracketStart] == 0x5B else { return nil }
        let caret = utf8.index(after: bracketStart)
        guard caret < utf8.endIndex, utf8[caret] == 0x5E else { return nil }
        let labelStart = utf8.index(after: caret)
        let scalars = s.unicodeScalars
        var i = labelStart
        while i < scalars.endIndex {
            let scalar = scalars[i]
            if scalar == "]" {
                guard i > labelStart else { return nil }
                let colon = scalars.index(after: i)
                guard colon < utf8.endIndex, utf8[colon] == 0x3A else { return nil }
                return DefMatch(label: s[labelStart..<i], bracketStart: bracketStart,
                                markerEnd: utf8.index(after: colon))
            }
            if scalar == "[" || scalar == "\\" || isWhitespaceScalar(scalar) { return nil }
            i = scalars.index(after: i)
        }
        return nil
    }

    private static func matchFenceOpen(_ s: Substring) -> (char: UInt8, count: Int)? {
        guard let (_, start) = leadingUpToThreeSpaces(s) else { return nil }
        let utf8 = s.utf8
        guard start < utf8.endIndex else { return nil }
        let ch = utf8[start]
        guard ch == 0x60 || ch == 0x7E else { return nil }
        var i = start
        var count = 0
        while i < utf8.endIndex, utf8[i] == ch {
            count += 1
            i = utf8.index(after: i)
        }
        guard count >= 3 else { return nil }
        if ch == 0x60 {
            var j = i
            while j < utf8.endIndex {
                if utf8[j] == 0x60 { return nil }
                j = utf8.index(after: j)
            }
        }
        return (ch, count)
    }

    private static func isFenceClose(_ s: Substring, char: UInt8, count: Int) -> Bool {
        guard let (_, start) = leadingUpToThreeSpaces(s) else { return false }
        let utf8 = s.utf8
        var i = start
        var run = 0
        while i < utf8.endIndex, utf8[i] == char {
            run += 1
            i = utf8.index(after: i)
        }
        guard run >= count else { return false }
        while i < utf8.endIndex {
            let b = utf8[i]
            if b != 0x20 && b != 0x09 { return false }
            i = utf8.index(after: i)
        }
        return true
    }

    private static func isThematicBreak(_ s: Substring) -> Bool {
        guard let (_, start) = leadingUpToThreeSpaces(s) else { return false }
        let utf8 = s.utf8
        guard start < utf8.endIndex else { return false }
        let ch = utf8[start]
        guard ch == 0x2D || ch == 0x2A || ch == 0x5F else { return false } // '-', '*', '_'
        var count = 0
        var i = start
        while i < utf8.endIndex {
            let b = utf8[i]
            if b == ch {
                count += 1
            } else if b != 0x20 && b != 0x09 {
                return false
            }
            i = utf8.index(after: i)
        }
        return count >= 3
    }

    private static func isSetextUnderline(_ s: Substring) -> Bool {
        guard let (_, start) = leadingUpToThreeSpaces(s) else { return false }
        let utf8 = s.utf8
        guard start < utf8.endIndex, utf8[start] == 0x3D else { return false } // '='
        var i = start
        while i < utf8.endIndex, utf8[i] == 0x3D { i = utf8.index(after: i) }
        while i < utf8.endIndex {
            if utf8[i] != 0x20 && utf8[i] != 0x09 { return false }
            i = utf8.index(after: i)
        }
        return true
    }

    private static func matchATXHeading(_ s: Substring) -> Substring? {
        guard let (_, start) = leadingUpToThreeSpaces(s) else { return nil }
        let utf8 = s.utf8
        var i = start
        var hashes = 0
        while i < utf8.endIndex, utf8[i] == 0x23 {
            hashes += 1
            if hashes > 6 { return nil }
            i = utf8.index(after: i)
        }
        guard hashes >= 1 else { return nil }
        if i == utf8.endIndex { return s[i..<i] }
        guard utf8[i] == 0x20 || utf8[i] == 0x09 else { return nil }
        while i < utf8.endIndex, utf8[i] == 0x20 || utf8[i] == 0x09 {
            i = utf8.index(after: i)
        }
        return s[i...]
    }

    private static func matchQuotePrefix(_ s: Substring) -> String.Index? {
        guard let (_, start) = leadingUpToThreeSpaces(s) else { return nil }
        let utf8 = s.utf8
        guard start < utf8.endIndex, utf8[start] == 0x3E else { return nil } // '>'
        let after = utf8.index(after: start)
        if after < utf8.endIndex, utf8[after] == 0x20 {
            return utf8.index(after: after)
        }
        return after
    }

    private static func matchListItem(_ s: Substring) -> ListItemMatch? {
        let utf8 = s.utf8
        var i = utf8.startIndex
        var indent = 0
        while i < utf8.endIndex, utf8[i] == 0x20 {
            indent += 1
            i = utf8.index(after: i)
        }
        guard i < utf8.endIndex else { return nil }
        let markerStart = i
        var ordered = false
        var number: Int?
        var markerWidth = 0
        let first = utf8[i]
        if first == 0x2D || first == 0x2A || first == 0x2B { // '-', '*', '+'
            i = utf8.index(after: i)
            markerWidth = 1
        } else if s[i...].hasPrefix("•") {
            i = s.index(after: i)
            markerWidth = 1
        } else if first >= 0x30 && first <= 0x39 {
            var digits = 0
            while i < utf8.endIndex, utf8[i] >= 0x30 && utf8[i] <= 0x39 {
                digits += 1
                if digits > 9 { return nil }
                i = utf8.index(after: i)
            }
            guard i < utf8.endIndex, utf8[i] == 0x2E || utf8[i] == 0x29 else { return nil } // '.' or ')'
            number = Int(s[markerStart..<i])
            i = utf8.index(after: i)
            ordered = true
            markerWidth = digits + 1
        } else {
            return nil
        }
        var sepWidth = 0
        while i < utf8.endIndex, utf8[i] == 0x20 || utf8[i] == 0x09 {
            sepWidth += utf8[i] == 0x09 ? 4 - ((indent + markerWidth + sepWidth) % 4) : 1
            i = utf8.index(after: i)
        }
        guard sepWidth > 0 || i == utf8.endIndex else { return nil }
        let col = indent + markerWidth + (i == utf8.endIndex ? 1 : sepWidth)
        return ListItemMatch(indent: indent, ordered: ordered, number: number, contentColumn: col, content: s[i...])
    }

    // Keep the destination and optional title in sync with _DEFINITION in supervisor/web_md.py.
    private static let linkDefinition: NSRegularExpression = {
        let url = #"[^\s()<>\uE000\uE001]"#
        let destination = #"\#(url)*+(?:\(\#(url)*+\)\#(url)*+)*+"#
        return try! NSRegularExpression(
            pattern: #"\A {0,3}\[(?!\^)(?:\\.|[^\\\[\]]){1,999}\]:[ \t]*(?:<[^<>\s]*>|\#(destination))(?:[ \t]+(?:"(?:\\.|[^\\"])*"|'(?:\\.|[^\\'])*'|\((?:\\.|[^\\()])*\)))?[ \t]*\z"#)
    }()

    private static func isLinkRefDef(_ s: Substring) -> Bool {
        guard let (_, start) = leadingUpToThreeSpaces(s), start < s.endIndex, s.utf8[start] == 0x5B,
              !s[start...].hasPrefix("[^") else { return false }
        let line = String(s)
        return linkDefinition.firstMatch(in: line, range: NSRange(line.startIndex..., in: line)) != nil
    }

    private static func isTableStart(_ lines: [Line], at index: Int) -> Bool {
        guard index + 1 < lines.count else { return false }
        let row = lines[index].content
        let sep = lines[index + 1].content
        guard row.contains("|"), sep.contains("-") else { return false }
        return isTableSeparator(sep)
    }

    private static func isTableSeparator(_ s: Substring) -> Bool {
        var trimmed = trimLeadingHorizontalSpace(s)
        while let last = trimmed.utf8.last, last == 0x20 || last == 0x09 {
            trimmed = trimmed[..<trimmed.utf8.index(before: trimmed.utf8.endIndex)]
        }
        if trimmed.hasPrefix("|") { trimmed = trimmed.dropFirst() }
        if trimmed.hasSuffix("|") { trimmed = trimmed.dropLast() }
        guard !trimmed.isEmpty else { return false }
        var hasDash = false
        for part in trimmed.split(separator: "|", omittingEmptySubsequences: false) {
            var cell = trimLeadingHorizontalSpace(part)
            while let last = cell.utf8.last, last == 0x20 || last == 0x09 {
                cell = cell[..<cell.utf8.index(before: cell.utf8.endIndex)]
            }
            if cell.hasPrefix(":") { cell = cell.dropFirst() }
            if cell.hasSuffix(":") { cell = cell.dropLast() }
            guard !cell.isEmpty, cell.utf8.allSatisfy({ $0 == 0x2D }) else { return false }
            hasDash = true
        }
        return hasDash
    }

    private static func startsBlock(_ s: Substring) -> Bool {
        if matchFenceOpen(s) != nil || isThematicBreak(s) || isSetextUnderline(s)
            || matchQuotePrefix(s) != nil || matchATXHeading(s) != nil {
            return true
        }
        if let item = matchListItem(s), item.indent <= 3, !isBlank(item.content),
           (!item.ordered || item.number == 1) {
            return true
        }
        return false
    }
}
