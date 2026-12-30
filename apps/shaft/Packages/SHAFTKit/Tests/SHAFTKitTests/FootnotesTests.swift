import Darwin
import Foundation
import Testing
@testable import SHAFTKit

struct FootnotesTests {
    private struct Suite: Decodable {
        struct Vector: Decodable {
            let name: String
            let markdown: String
            let body: String
            let notes: [String]
        }
        let cases: [Vector]
    }

    private static var vectorsURL: URL {
        URL(filePath: #filePath)
            .deletingLastPathComponent()  // SHAFTKitTests
            .deletingLastPathComponent()  // Tests
            .deletingLastPathComponent()  // SHAFTKit
            .deletingLastPathComponent()  // Packages
            .deletingLastPathComponent()  // shaft
            .deletingLastPathComponent()  // apps
            .deletingLastPathComponent()  // repository
            .appending(path: "supervisor/tests/footnotes.json")
    }

    @Test func sharedTestVectorsMatchTheSpecAndStayIdempotent() throws {
        let data = try Data(contentsOf: Self.vectorsURL)
        let suite = try JSONDecoder().decode(Suite.self, from: data)
        #expect(!suite.cases.isEmpty)
        for vector in suite.cases {
            let parsed = Footnotes.parse(vector.markdown)
            #expect(parsed.body == vector.body, "\(vector.name): body")
            #expect(parsed.notes == vector.notes, "\(vector.name): notes")
            let drawn = Footnotes.drawn(vector.markdown)
            #expect(Footnotes.drawn(drawn) == drawn, "\(vector.name): drawn idempotency")
            let normalized = AgentMarkdown.normalized(vector.markdown)
            #expect(AgentMarkdown.normalized(normalized) == normalized, "\(vector.name): normalized idempotency")
        }
    }

    @Test func textWithoutFootnoteMarkersExitsEarlyAndStaysByteIdentical() {
        for source in [
            "",
            "Plain prose with [3] and [12].\n\n[3]: https://example.com\n",
            "CRLF\r\nlines [1] and 12 m².\r\n",
        ] {
            #expect(Footnotes.parse(source) == Footnotes.Parsed(body: source, notes: []))
            #expect(Footnotes.drawn(source) == source)
        }
    }

    @Test func crlfFootnotesParseAndDrawCleanly() {
        let source = "A[^1].\r\n\r\n[^1]: First\r\n    Second.\r\n"
        let parsed = Footnotes.parse(source)
        #expect(parsed.body == "A⟦1⟧.\n\n")
        #expect(parsed.notes == ["First\nSecond."])
        let drawn = Footnotes.drawn(source)
        #expect(drawn == "A[¹](shaft-footnote:1).\n\n\(Footnotes.rule)\n\n1. First\n   Second.\n")
        #expect(Footnotes.drawn(drawn) == drawn)
    }

    @Test func literalDefinitionsAreEscapedSoMarkdownDoesNotEatThem() {
        let orphan = "Text.\n\n[^1]: Orphan.\n"
        #expect(Footnotes.drawn(orphan) == "Text.\n\n\\[^1]: Orphan.\n")
        #expect(Footnotes.drawn(Footnotes.drawn(orphan)) == "Text.\n\n\\[^1]: Orphan.\n")
        #expect(RenderedText.plain(orphan).contains("[^1]: Orphan."))

        let duplicate = "A[^1].\n\n[^1]: One.\n[^1]: Two.\n"
        #expect(Footnotes.drawn(duplicate) == "A[¹](shaft-footnote:1).\n\n\\[^1]: Two.\n\n\(Footnotes.rule)\n\n1. One.\n")
        #expect(RenderedText.plain(duplicate).contains("[^1]: Two."))

        #expect(Footnotes.drawn("> [^1]: Quoted.\n") == "> \\[^1]: Quoted.\n")
        #expect(Footnotes.drawn("- [^1]: Listed.\n") == "- \\[^1]: Listed.\n")
    }

    @Test func notesTenAndAboveAndBlockStartingNotesIndentToListContent() {
        var refs = ""
        var defs = ""
        for k in 1...12 {
            refs += "w\(k)[^n\(k)] "
            defs += "[^n\(k)]: First \(k).\n\n    Second \(k).\n"
        }
        let drawn = Footnotes.drawn(refs + "\n\n" + defs)
        #expect(drawn.contains("[¹⁰](shaft-footnote:10)"))
        #expect(drawn.contains("[¹²](shaft-footnote:12)"))
        #expect(drawn.contains("9. First 9.\n\n   Second 9."))
        #expect(drawn.contains("10. First 10.\n\n    Second 10."))
        #expect(Footnotes.drawn(drawn) == drawn)

        let blocks = """
        A[^l] B[^f] C[^e] D[^u].

        [^l]:
            - x
            - y
        [^f]:
            ```swift
            let x = 1
            ```
        [^e]:
        [^u]:
            ```
            unclosed

        After.
        """
        let drawnBlocks = Footnotes.drawn(blocks)
        #expect(drawnBlocks.contains("1. \u{00A0}\n\n   - x\n   - y\n"))
        #expect(drawnBlocks.contains("2. \u{00A0}\n\n   ```swift\n   let x = 1\n   ```\n"))
        #expect(drawnBlocks.contains("3. \u{00A0}\n"))
        #expect(drawnBlocks.contains("4. \u{00A0}\n\n   ```\n   unclosed\n   ```"))
        #expect(Footnotes.drawn(drawnBlocks) == drawnBlocks)
        #expect(AgentMarkdown.normalized(drawnBlocks) == drawnBlocks)
    }

    @Test func agentMarkdownDoesNotMergeOrRenumberATrailingNumberedList() throws {
        let source = "1. First[^1]\n2. Second\n\n[^1]: Note one.\n"
        let normalized = AgentMarkdown.normalized(source)
        #expect(normalized == "1. First[¹](shaft-footnote:1)\n2. Second\n\n\(Footnotes.rule)\n\n1. Note one.\n")
        #expect(AgentMarkdown.normalized(normalized) == normalized)

        let options = AttributedString.MarkdownParsingOptions(interpretedSyntax: .full,
                                                              failurePolicy: .returnPartiallyParsedIfPossible)
        let parsed = try AttributedString(markdown: normalized, options: options)
        var listIDs: [Int] = []
        var ordinals: [Int: [Int]] = [:]
        for run in parsed.runs {
            guard let components = run.presentationIntent?.components, components.count >= 2,
                  case .orderedList = components.last?.kind,
                  case .listItem(let ordinal) = components[components.count - 2].kind else { continue }
            let id = components.last!.identity
            if !listIDs.contains(id) { listIDs.append(id) }
            if ordinals[id, default: []].last != ordinal { ordinals[id, default: []].append(ordinal) }
        }
        #expect(listIDs.count == 2)
        #expect(ordinals[listIDs[0]] == [1, 2])
        #expect(ordinals[listIDs[1]] == [1])

        let withEmpty = "1. One[^1] and[^2]\n\n[^1]:\n[^2]: Two.\n"
        let normalizedEmpty = AgentMarkdown.normalized(withEmpty)
        #expect(normalizedEmpty == "1. One[¹](shaft-footnote:1) and[²](shaft-footnote:2)\n\n\(Footnotes.rule)\n\n1. \u{00A0}\n2. Two.\n")
        #expect(AgentMarkdown.normalized(normalizedEmpty) == normalizedEmpty)
    }

    @Test func renderedTextDropsFootnoteNumbersAndKeepsNoteTextAndRealSuperscripts() {
        let without = "Rome fell in 476. Area is 12 m².\n"
        let with = "Rome fell[^1] in 476. Area is 12 m².\n\n[^1]: Western Empire.\n"
        let plainWith = RenderedText.plain(with)
        #expect(plainWith.hasPrefix(RenderedText.plain(without)))
        #expect(!plainWith.contains("¹"))
        #expect(plainWith.contains("12 m²"))
        #expect(plainWith.contains("Western Empire."))
    }

    @Test func renderedTextOmitsOnlyTheFootnoteRule() {
        let body = "Before\n\n---\n\nA"
        let source = body + "[^x]\n\n[^x]: N N"
        #expect(RenderedText.plain(source) == RenderedText.plain(body) + "\nN N")
        #expect(RenderedText.plain("A[^x]\n\n[^x]: N N") == "A\nN N")
    }

    @Test func unnotedBracketCaretsStayLiteralAndLinksStayLinks() throws {
        for source in ["use [^abc] here", "regex [^a-z]+", "[^1]"] {
            #expect(Footnotes.drawn(source) == source)
            #expect(AgentMarkdown.normalized(source) == source)
            #expect(RenderedText.plain(source) == source)
        }

        let orphan = "[^1]: no reference"
        #expect(Footnotes.drawn(orphan) == "\\[^1]: no reference")
        #expect(AgentMarkdown.normalized(orphan) == "\\[^1]: no reference")
        #expect(Footnotes.drawn(Footnotes.drawn(orphan)) == "\\[^1]: no reference")
        #expect(RenderedText.plain(orphan) == orphan)

        let link = "[^1](https://x.example)"
        #expect(Footnotes.drawn(link) == link)
        #expect(AgentMarkdown.normalized(link) == link)
        #expect(RenderedText.plain(link) == "^1")
        let options = AttributedString.MarkdownParsingOptions(interpretedSyntax: .full,
                                                              failurePolicy: .returnPartiallyParsedIfPossible)
        let parsedLink = try AttributedString(markdown: AgentMarkdown.normalized(link), options: options)
        let linkRuns = parsedLink.runs.map { (String(parsedLink[$0.range].characters), $0.link) }
        #expect(linkRuns.count == 1)
        #expect(linkRuns.first?.0 == "^1")
        #expect(linkRuns.first?.1 == URL(string: "https://x.example"))

        let mixed = "A[^1] b[^x].\n\n[^1]: Note."
        let drawnMixed = "A[¹](shaft-footnote:1) b[^x].\n\n\(Footnotes.rule)\n\n1. Note."
        #expect(Footnotes.drawn(mixed) == drawnMixed)
        #expect(AgentMarkdown.normalized(mixed) == drawnMixed)
        #expect(Footnotes.drawn(drawnMixed) == drawnMixed)
        #expect(RenderedText.plain(mixed) == "A b[^x].\nNote.")

        for (source, expectedPlain) in [
            ("inline `[^abc]` code", "inline [^abc] code"),
            ("```\n[^abc]\n```", "[^abc]\n"),
            ("- item [^abc]", "item [^abc]"),
            ("| col |\n| --- |\n| [^abc] |", "col\n[^abc]"),
            ("# Heading [^abc]", "Heading [^abc]"),
        ] {
            #expect(Footnotes.drawn(source) == source)
            #expect(AgentMarkdown.normalized(source) == source)
            #expect(RenderedText.plain(source) == expectedPlain)
        }
    }

    @Test func unfinishedBodyFenceClosesBeforeTheFootnoteRule() {
        for fence in ["````swift", "~~~"] {
            let source = "A[^x]\n\n[^x]: Note\n\n\(fence)\ncode"
            let closing = String(fence.prefix { $0 == fence.first })
            let normalized = AgentMarkdown.normalized(source)
            #expect(normalized.hasSuffix("code\n\(closing)\n\n\(Footnotes.rule)\n\n1. Note"))
            #expect(RenderedText.plain(source).hasSuffix("\nNote"))
            #expect(AgentMarkdown.normalized(normalized) == normalized)
        }
    }

    @Test func adjacentExclamationCannotTurnAReferenceIntoAnImage() {
        for source in ["Important![^1]", "Important\\![^1]"] {
            let markdown = source + "\n\n[^1]: Note"
            #expect(Footnotes.drawn(markdown).hasPrefix("Important\\![¹](shaft-footnote:1)"))
            #expect(RenderedText.plain(markdown) == "Important!\nNote")
        }
        let nested = "A[^1]\n\n[^1]: Important![^2]\n[^2]: Note"
        #expect(Footnotes.drawn(nested).contains("Important\\![²](shaft-footnote:2)"))
        #expect(RenderedText.plain(nested) == "A\nImportant!\nNote")
    }

    @Test func everyBlockStartingNoteHasANumberBeforeItsBlock() throws {
        for block in ["- item", "2. item", "~~~\ncode\n~~~", "> quote", "# Heading",
                      "Heading\n===", "| A | B |\n| --- | --- |\n| C | D |", "---", "    code"] {
            let indented = block.components(separatedBy: "\n").map { "    " + $0 }.joined(separator: "\n")
            let source = "A[^x]\n\n[^x]:\n" + indented
            let drawn = Footnotes.drawn(source)
            #expect(drawn.contains("\n\n1. \u{00A0}\n\n" + block.components(separatedBy: "\n")
                .map { "   " + $0 }.joined(separator: "\n")))
            let parsed = try AttributedString(markdown: drawn)
            #expect(parsed.runs.contains { run in
                guard case .orderedList = run.presentationIntent?.components.last?.kind else { return false }
                return String(parsed[run.range].characters) == "\u{00A0}"
            })
        }
    }

    @Test func onlyMatchingSuperscriptsAreRemovedFromAnchorText() {
        let links = "[important](shaft-footnote:abc) [important](shaft-footnote:1) [²](shaft-footnote:1)"
        let source = links + "[^x][^x]\n\n[^x]: Note"
        #expect(RenderedText.plain(source) == "important important ²\nNote")
        #expect(Footnotes.splitDrawn(links + "\n\n\(Footnotes.rule)\n\n1. unrelated") == nil)
    }

    @Test func definitionLikeProseStillResolvesReferences() {
        let source = "[a]: two words[^x]\n\n[^x]: N"
        #expect(Footnotes.parse(source) == Footnotes.Parsed(body: "[a]: two words⟦1⟧\n\n", notes: ["N"]))
        for line in ["[a]: two \"title[^x]\"", "[a]: <two> 'title[^x]'", "[a]: path(one) (title[^x])"] {
            let source = line + "\n\n[^x]: N"
            #expect(Footnotes.parse(source) == Footnotes.Parsed(body: source, notes: []))
        }
    }

    @Test func leadingBlankNoteLinesAreLinear() {
        let source = "A[^x]\n\n[^x]:\n" + String(repeating: "\n", count: 100_000) + "    N"
        let start = clock_gettime_nsec_np(CLOCK_THREAD_CPUTIME_ID)
        let parsed = Footnotes.parse(source)
        #expect(clock_gettime_nsec_np(CLOCK_THREAD_CPUTIME_ID) - start < 200_000_000)
        #expect(parsed == Footnotes.Parsed(body: "A⟦1⟧\n\n", notes: ["N"]))
    }

    @Test func unclosedBackticksBracketsAndDeepQuotesStayCheap() {
        let ticks = (1...350).map { String(repeating: "`", count: $0) }.joined(separator: " ")
        let brackets = String(repeating: "[^", count: 100_000)
        let quotes = String(repeating: ">", count: 100_000)
        for prefix in ["Ticks " + ticks, brackets, quotes] {
            let source = prefix + " A[^x]\n\n[^x]: N"
            let start = clock_gettime_nsec_np(CLOCK_THREAD_CPUTIME_ID)
            let parsed = Footnotes.parse(source)
            #expect(clock_gettime_nsec_np(CLOCK_THREAD_CPUTIME_ID) - start < 200_000_000)
            #expect(parsed == Footnotes.Parsed(body: prefix + " A⟦1⟧\n\n", notes: ["N"]))
        }
    }

    @Test func footnoteLinkNumberParsing() {
        #expect(Footnotes.number(in: URL(string: "shaft-footnote:1")) == 1)
        #expect(Footnotes.number(in: URL(string: "shaft-footnote:12")) == 12)
        #expect(Footnotes.number(in: URL(string: "shaft-footnote:0")) == nil)
        #expect(Footnotes.number(in: URL(string: "shaft-footnote:abc")) == nil)
        #expect(Footnotes.number(in: URL(string: "https://example.com")) == nil)
        #expect(Footnotes.number(in: nil) == nil)
    }

    @Test func largeDocumentsStayLinear() {
        let plain = String(repeating: "Plain text with [3] and [12] references.\n", count: 20_000)
        let withRefs = String(repeating: "Word[^a] and `[^a]` and \\[^a] in prose.\n", count: 20_000) + "\n[^a]: Note.\n"
        let start = clock_gettime_nsec_np(CLOCK_THREAD_CPUTIME_ID)
        #expect(Footnotes.drawn(plain) == plain)
        #expect(Footnotes.drawn(withRefs).contains("[¹](shaft-footnote:1)"))
        #expect(clock_gettime_nsec_np(CLOCK_THREAD_CPUTIME_ID) - start < 2_000_000_000)
    }
}
