import Darwin
import Foundation
import Testing
@testable import SHAFTKit

struct AgentMarkdownTests {
    /// A page that shows a document's title above its text said it twice.
    @Test func aFirstHeadingThatRepeatsTheTitleIsLeftOut() {
        func rest(_ source: String, _ title: String = "Roof quotes") -> String { AgentMarkdown.splitTitle(source, title: title).text }
        #expect(rest("# Roof quotes\n\nText") == "\n\nText")
        #expect(rest("---\na: b\n---\n\n# **roof**  Quotes #\r\nText") == "\r\nText")
        #expect(rest("# Roof quotes") == "")
        #expect(AgentMarkdown.documentBody(rest("# Roof quotes\n---\nText\n---\nMore")) == "\n---\nText\n---\nMore")
        for kept in ["# Roof quotes 2026\n\nText", "## Roof quotes\n\nText", "Roof quotes\n\nText", "", "---\na: b\n---\nText",
                     "# [Roof quotes](https://example.com)\n\nText", "    # Roof quotes\n\nText", "\t# Roof quotes\n\nText"] {
            #expect(rest(kept) == kept)
        }
        #expect(rest("# Report\n\nText", "# Report") == "# Report\n\nText")
        #expect(!AgentMarkdown.repeats("# roof quotes", title: "Roof quotes"))     // a line of code, in rendered text
        #expect(AgentMarkdown.repeats(" Roof  quotes ", title: "Roof quotes"))
        #expect(!AgentMarkdown.repeats("Roof quotes are in", title: "Roof quotes"))
    }

    /// Words cited in a page without its heading were sent with nothing before them, and the heading has them too.
    @Test func wordsCitedUnderAHiddenHeadingAreFoundInTheWholeDocument() throws {
        let source = "# Report\n\nReport\n\nA line long enough to fill what is kept around the words.\n\nReport"
        let whole = RenderedText.plain(source) as NSString
        let (heading, text) = AgentMarkdown.splitTitle(source, title: "Report")
        let shown = RenderedText.plain(text)
        let first = try #require(Anchoring.anchor(in: shown, range: (shown as NSString).range(of: "Report")))
        let last = try #require(Anchoring.anchor(in: shown, range: (shown as NSString).range(of: "Report", options: .backwards)))
        for (made, at) in [(first, 7), (last, whole.range(of: "Report", options: .backwards).location)] {
            let placed = Anchoring.anchor(made, under: heading, placed: true)
            #expect(placed.start == at)
            #expect(Anchoring.locate(placed, in: whole as String)?.location == at)
            var unplaced = made
            unplaced.start = 0
            unplaced = Anchoring.anchor(unplaced, under: heading, placed: false)
            #expect(unplaced.start == 0)
            #expect(Anchoring.locate(unplaced, in: whole as String)?.location == at)
        }
        #expect(Anchoring.anchor(first, under: "", placed: true) == first)
        let pictures = "Report " + String(repeating: "👨‍👩‍👧‍👦", count: 20)
        #expect(Anchoring.anchor(first, under: pictures, placed: false).prefix.unicodeScalars.count == 32)
    }

    /// What the operator approves reaches the renderer as the server wrote it.
    @Test func aLiteralBlockIsNeverRewritten() {
        let block = "````literal\n• one · two · three\n1. x\n2. y\n| a | b |\n|---|---|\nsee[^1]\n\n[^1]: note\n```\n[a](https://example.org)\n````"
        let source = "**Do it?**\n\n\(block)\n\nAnswer below."
        #expect(AgentMarkdown.normalized(source) == source)
        let mail = "https://mail.google.com/mail/u/0/#inbox/0123456789abcdef"
        #expect(MailLinks.split("Look:\n\n\(mail)").boxes.count == 1)
        #expect(MailLinks.split("Look:\n\n```literal\n\(mail)").boxes.isEmpty)
    }

    @Test func ordinaryRuleKeepsNumberedSectionContinuation() {
        let source = "1. First\n\n---\n\nResearch\n2. Second"
        #expect(AgentMarkdown.normalized(source) == "1. First\n\n---\n\nResearch\n\n2. Second")
    }

    @Test func footnoteBodyAndNotesNormalizeIndependentlyAndOnlyOnce() {
        let source = "1. First[^x]\n\nResearch\n2. Second\n\n[^x]: Topics: a · b · c\n\n"
            + "    1. In the note\n\n    Research\n    2. Continued"
        let normalized = AgentMarkdown.normalized(source)
        #expect(normalized == "1. First[¹](shaft-footnote:1)\n\nResearch\n\n2. Second\n\n\(Footnotes.rule)\n\n"
            + "1. Topics:\n\n   - a\n   - b\n   - c\n\n   1. In the note\n\n   Research\n\n   2. Continued")
        #expect(AgentMarkdown.normalized(normalized) == normalized)
    }

    @Test func yamlFrontMatterDoesNotAppearInTheDocumentBody() {
        #expect(AgentMarkdown.documentBody("--- \t\r\ntitle: X\r\n\r\n---\t\r\n# Body") == "# Body")
        #expect(AgentMarkdown.documentBody("---\ntitle: X\n---") == "")
        for source in ["---\n \t\nBody\n---", "---\ntitle: X", "\n---\ntitle: X\n---"] {
            #expect(AgentMarkdown.documentBody(source) == source)
        }
    }

    struct Example: Sendable {
        let source: String
        let expected: String

        init(_ source: String, _ expected: String? = nil) {
            self.source = source
            self.expected = expected ?? source
        }
    }

    private static let examples: [String: [Example]] = {
        var groups: [String: [Example]] = [:]
        groups["bulletsAfterAHeadingLineBecomeMarkdownBullets"] = [
            Example("AGENDA\n• a\n• b", "AGENDA\n- a\n- b"),
            Example("•\n• "),
        ]
        do {
            var cases: [Example] = []
            let source = "NEWS\nSoftware\n1. Item one text.\nhttps://example.com/one\n\nResearch\n2. Item two text.\nhttps://example.com/two\n\nTools\n3. Item three text."
            cases.append(Example(source, source
                .replacingOccurrences(of: "Research\n2.", with: "Research\n\n2.")
                .replacingOccurrences(of: "Tools\n3.", with: "Tools\n\n3.")))
            groups["numberedSectionsKeepTheirWrittenSequence"] = cases
        }
        groups["aNumberWithNoPredecessorStaysInItsParagraph"] = [
            Example("In 2026\n3. not a list"),
            Example("In 2026\n3. not a list\n\nResearch\n4. still text"),
        ]
        do {
            var cases: [Example] = []
            for source in ["1. a\n2. b", "5. five\n6. six", "1. a\n   continuation\n2. b", "1. a\nlazy continuation\n2. b"] {
                cases.append(Example(source))
            }
            groups["contiguousNumberedListsStayTightAtAnyStartingNumber"] = cases
        }
        do {
            var cases: [Example] = []
            for fence in ["```", "~~~~"] {
                let source = "\(fence)\n• a\nLead: a · b · c\n1. code\n\(fence)\nResearch\n2. still text"
                cases.append(Example(source))
                cases.append(Example("\(fence)\n• a\nLead: a · b · c"))
            }
            cases.append(Example("````\n```\n• a\n````"))
            groups["fencesShieldBulletsPointsAndNumberedPredecessors"] = cases
        }
        do {
            var cases: [Example] = []
            for source in ["    • code", "    Lead: a · b · c", "| Lead: a · b · c |\n|---|", "    1. code\n\nResearch\n2. text"] {
                cases.append(Example(source))
            }
            groups["indentedCodeAndTableRowsStayUntouched"] = cases
        }
        do {
            var cases: [Example] = []
            cases.append(Example("Lead: a · b · c", "Lead:\n\n- a\n- b\n- c"))
            cases.append(Example("Lead: a | b · c · d", "Lead:\n\n- a | b\n- c\n- d"))
            for source in ["Lead: a · b", "a · b · c", "## Lead: a · b · c"] {
                cases.append(Example(source))
            }
            cases.append(Example("- Lead: a · b · c", "- Lead:\n  - a\n  - b\n  - c"))
            cases.append(Example("  5. Lead: a · b · c", "  5. Lead:\n     - a\n     - b\n     - c"))
            groups["pointsBecomeALeadAndAtLeastThreeBullets"] = cases
        }
        do {
            var cases: [Example] = []
            for point in ["`a · b`", "(a · (b · c))", "[a · b](https://example.com)", "<https://example.com/a>"] {
                cases.append(Example("Lead: \(point) · two · three", "Lead:\n\n- \(point)\n- two\n- three"))
            }
            cases.append(Example("Lead: `a · b · c`"))
            cases.append(Example("Lead: (a · b · c)"))
            cases.append(Example("Lead: [a · b · c](https://example.com)"))
            groups["codeLinksAndNestedAsidesDoNotCutPoints"] = cases
        }
        groups["quotePrefixesStayOnEveryGeneratedLine"] = [
            Example("> AGENDA\n> • a", "> AGENDA\n> - a"),
            Example("> > Lead: a · b · c", "> > Lead:\n> > \n> > - a\n> > - b\n> > - c"),
            Example("> 1. a\n>\n> Research\n> 2. b", "> 1. a\n>\n> Research\n> \n> 2. b"),
            Example("> ```\n> • a\n> ```"),
        ]
        do {
            var cases: [Example] = []
            for source in ["", "Just **text**.\nAnother line.\n", "The date is 2026.", "a • b"] {
                cases.append(Example(source))
            }
            groups["emptyAndOrdinaryTextStayIdentical"] = cases
        }
        groups["expandedPointsOpenAListOnTheFirstPass"] = [
            Example("Lead: a · b · c\n    • x", "Lead:\n\n- a\n- b\n- c\n    - x"),
        ]
        do {
            var cases: [Example] = []
            for source in [
                "- text\n\n    ```\n    • a\n    ```",
                "10. text\n    ```\n    • a\n    ```",
                "1. item\n\n        • bullet in code",
                "- item\n\n        Lead: a · b · c",
                "10. text\n    ```\n    1. code\n    ```\n\nResearch\n2. still text",
                "- item\n\n        1. this is code\n\nLater\n2. real"
            ] {
                cases.append(Example(source))
            }
            groups["fencesAndIndentedCodeUseTheListContentColumn"] = cases
        }
        do {
            var cases: [Example] = []
            for source in [
                "```\n> ```\n• hidden\n```",
                "1. before\n\n```\n> ```\nparagraph\n2. inside\n```",
                "> ```\n> > ```\n> • hidden\n> ```",
                "> > ```\n> > • hidden\n> • visible",
                "> ```\n• visible"
            ] {
                let expected = source.replacingOccurrences(of: "• visible", with: "- visible")
                cases.append(Example(source, expected))
            }
            groups["openFencesUseTheirOpeningQuoteDepth"] = cases
        }
        do {
            var cases: [Example] = []
            for source in ["<div>\n1. stays\n</div>", "Intro\n1. First"] {
                cases.append(Example(source))
            }
            groups["oneAlreadyInterruptsAParagraphWithoutAnInsertedBlank"] = cases
        }
        groups["equalsOnlyFormsASetextUnderlineAfterPlainText"] = [
            Example("1. first\n\n====\n2. second", "1. first\n\n====\n\n2. second"),
            Example("1. first\n\nTitle\n====\n2. second"),
        ]
        groups["carriageReturnsAreNormalizedOnlyWhenScanning"] = [
            Example("• a\r\n• b\r• c", "- a\n- b\n- c"),
            Example("Intro\r\n1. First", "Intro\n1. First"),
            Example("Just text\r\nMore text\r"),
        ]
        groups["leadingTabsCountAsFourIndentColumns"] = [
            Example("\tLead: a · b · c"),
            Example("\t• code"),
        ]
        groups["backticksInTheInfoStringPreventABacktickFence"] = [
            Example("``` foo `bar\n• a", "``` foo `bar\n- a"),
            Example("~~~ foo `bar\n• a\n~~~"),
        ]
        do {
            var cases: [Example] = []
            for source in [
                "[Lead: a · b · c]: https://example.com",
                "[foo]: https://example.com \"title: one · two · three\""
            ] {
                cases.append(Example(source))
            }
            groups["linkReferenceDefinitionsAreNeverPointsLines"] = cases
        }
        groups["pointsThenANumberKeepTheirExistingSeparation"] = [
            Example("1. first\n\nLead: a · b · c\n2. second", "1. first\n\nLead:\n\n- a\n- b\n- c\n2. second"),
        ]
        groups["longPlainRepliesAndNestedAsidesStayCheap"] = [
            Example(String(repeating: "Just a plain paragraph.\n\n", count: 4_000)),
            Example("Lead: " + String(repeating: "(", count: 4_000) + "a · b · c" + String(repeating: ")", count: 4_000))
        ]
        return groups
    }()

    private func check(_ name: String) {
        for example in Self.examples[name]! {
            #expect(AgentMarkdown.normalized(example.source) == example.expected)
        }
    }

    @Test func bulletsAfterAHeadingLineBecomeMarkdownBullets() { check("bulletsAfterAHeadingLineBecomeMarkdownBullets") }
    @Test func numberedSectionsKeepTheirWrittenSequence() { check("numberedSectionsKeepTheirWrittenSequence") }
    @Test func aNumberWithNoPredecessorStaysInItsParagraph() { check("aNumberWithNoPredecessorStaysInItsParagraph") }
    @Test func contiguousNumberedListsStayTightAtAnyStartingNumber() { check("contiguousNumberedListsStayTightAtAnyStartingNumber") }
    @Test func fencesShieldBulletsPointsAndNumberedPredecessors() { check("fencesShieldBulletsPointsAndNumberedPredecessors") }
    @Test func indentedCodeAndTableRowsStayUntouched() { check("indentedCodeAndTableRowsStayUntouched") }
    @Test func pointsBecomeALeadAndAtLeastThreeBullets() { check("pointsBecomeALeadAndAtLeastThreeBullets") }
    @Test func codeLinksAndNestedAsidesDoNotCutPoints() { check("codeLinksAndNestedAsidesDoNotCutPoints") }
    @Test func quotePrefixesStayOnEveryGeneratedLine() { check("quotePrefixesStayOnEveryGeneratedLine") }
    @Test func emptyAndOrdinaryTextStayIdentical() { check("emptyAndOrdinaryTextStayIdentical") }
    @Test func expandedPointsOpenAListOnTheFirstPass() { check("expandedPointsOpenAListOnTheFirstPass") }
    @Test func fencesAndIndentedCodeUseTheListContentColumn() { check("fencesAndIndentedCodeUseTheListContentColumn") }
    @Test func openFencesUseTheirOpeningQuoteDepth() { check("openFencesUseTheirOpeningQuoteDepth") }
    @Test func oneAlreadyInterruptsAParagraphWithoutAnInsertedBlank() { check("oneAlreadyInterruptsAParagraphWithoutAnInsertedBlank") }
    @Test func equalsOnlyFormsASetextUnderlineAfterPlainText() { check("equalsOnlyFormsASetextUnderlineAfterPlainText") }
    @Test func carriageReturnsAreNormalizedOnlyWhenScanning() { check("carriageReturnsAreNormalizedOnlyWhenScanning") }
    @Test func leadingTabsCountAsFourIndentColumns() { check("leadingTabsCountAsFourIndentColumns") }
    @Test func backticksInTheInfoStringPreventABacktickFence() { check("backticksInTheInfoStringPreventABacktickFence") }
    @Test func linkReferenceDefinitionsAreNeverPointsLines() { check("linkReferenceDefinitionsAreNeverPointsLines") }
    @Test func pointsThenANumberKeepTheirExistingSeparation() { check("pointsThenANumberKeepTheirExistingSeparation") }

    @Test func longPlainRepliesAndNestedAsidesStayCheap() {
        // Thread CPU time excludes time spent waiting for the scheduler.
        let start = clock_gettime_nsec_np(CLOCK_THREAD_CPUTIME_ID)
        check("longPlainRepliesAndNestedAsidesStayCheap")
        #expect(clock_gettime_nsec_np(CLOCK_THREAD_CPUTIME_ID) - start < 2_000_000_000)
    }

    @Test func normalizationIsIdempotentForEveryTestInput() {
        for example in Self.examples.values.flatMap({ $0 }) {
            let once = AgentMarkdown.normalized(example.source)
            #expect(AgentMarkdown.normalized(once) == once, "Input: \(example.source)")
        }
    }
}
