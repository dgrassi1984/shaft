import AppKit
import SHAFTKit
import Testing

/// A document's text selected in place on the Mac (DocumentMarkdown over MessageTextView): what the page draws
/// (MarkdownAttributed with `comments`) and the anchor a selection there makes in the rendered text the server and the
/// other apps anchor in. Until v0.90.1 a document on the Mac could not be selected at all, and its only way to comment on
/// a passage (⋯ → Select text) vanished from the toolbar beside a long document name.
@MainActor
struct DocumentSelectionTests {
    private let source = """
    # Ledger

    Net daily totals are rounded once, at the end.

    | Account | Total |
    | --- | --- |
    | Operating | 12,401.19 |
    | Reserve | 3,050.00 |

    - reconcile the accounts
    - publish

    Net daily totals again, later.
    """

    private func shown(_ source: String) -> String {
        MarkdownAttributed.render(source, comments: true).text.string
    }

    private func anchor(_ exact: String, occurrence: Int = 0) -> CommentAnchor? {
        let shown = shown(source) as NSString
        var range = shown.range(of: exact)
        for _ in 0..<occurrence {
            range = shown.range(of: exact, range: NSRange(location: NSMaxRange(range),
                                                          length: shown.length - NSMaxRange(range)))
        }
        return DocumentSelection.anchor(selecting: range, in: shown as String, rendered: RenderedText.plain(source))
    }

    /// The anchor is a range of the rendered text with what surrounds it there, as Select text would make it.
    private func expectRendered(_ anchor: CommentAnchor?, _ exact: String) throws {
        let anchor = try #require(anchor)
        #expect(anchor.exact == exact)
        let rendered = RenderedText.plain(source) as NSString
        let range = try #require(Anchoring.locate(anchor, in: rendered as String))
        #expect(rendered.substring(with: range) == exact)
        #expect(anchor.start == range.location)
        #expect(rendered.substring(to: range.location).hasSuffix(anchor.prefix))
    }

    @Test func aSelectionInAParagraphAnchorsInTheRenderedText() throws {
        try expectRendered(anchor("rounded once"), "rounded once")
    }

    @Test func aSelectionInATableCellOrAListItemAnchors() throws {
        try expectRendered(anchor("12,401.19"), "12,401.19")
        try expectRendered(anchor("reconcile the accounts"), "reconcile the accounts")
    }

    @Test func theSecondOccurrenceSelectedIsTheOneAnchored() throws {
        let first = try #require(anchor("Net daily totals"))
        let second = try #require(anchor("Net daily totals", occurrence: 1))
        #expect(second.start > first.start)
        let rendered = RenderedText.plain(source) as NSString
        #expect(second.start == rendered.range(of: "Net daily totals", options: .backwards).location)
    }

    /// The review's case: past a list's markers (a bullet and a tab each, in the Mac's text only) the selection's offset
    /// drifted onto a later "X", and the comment was saved on the wrong passage.
    @Test func theOccurrenceSelectedPastAListsMarkersIsTheOneAnchored() throws {
        let source = "- padding\n- padding\n- X\n\nX later"
        let shown = MarkdownAttributed.render(source, comments: true).text.string as NSString
        let rendered = RenderedText.plain(source) as NSString
        let listX = shown.range(of: "X")
        let anchor = try #require(DocumentSelection.anchor(selecting: listX, in: shown as String, rendered: rendered as String))
        #expect(anchor.start == rendered.range(of: "X").location)
        #expect(anchor.start != rendered.range(of: "X later").location)
        let laterX = shown.range(of: "X later")
        let later = try #require(DocumentSelection.anchor(selecting: NSRange(location: laterX.location, length: 1),
                                                          in: shown as String, rendered: rendered as String))
        #expect(later.start == rendered.range(of: "X later").location)
    }

    @Test func aRepeatedPassageWithTheSameSurroundingsKeepsItsPlace() throws {
        let unit = String(repeating: "A", count: 32) + " needle " + String(repeating: "B", count: 32)
        let source = unit + " " + unit
        let shown = MarkdownAttributed.render(source, comments: true).text.string as NSString
        let second = shown.range(of: "needle", options: .backwards)
        let anchor = try #require(DocumentSelection.anchor(selecting: second, in: shown as String,
                                                           rendered: RenderedText.plain(source)))
        #expect(anchor.start == (RenderedText.plain(source) as NSString).range(of: "needle", options: .backwards).location)
    }

    @Test func blankAroundTheSelectionIsLeftOut() throws {
        let shown = shown(source) as NSString
        let words = shown.range(of: "rounded once, at the end.")
        let withBreak = NSRange(location: words.location - 1, length: words.length + 2)
        let anchor = DocumentSelection.anchor(selecting: withBreak, in: shown as String,
                                              rendered: RenderedText.plain(source))
        try expectRendered(anchor, "rounded once, at the end.")
    }

    @Test func anEmptyOrBlankSelectionMakesNoAnchor() {
        let shown = shown(source)
        #expect(DocumentSelection.anchor(selecting: NSRange(location: 3, length: 0), in: shown,
                                         rendered: RenderedText.plain(source)) == nil)
        let space = (shown as NSString).range(of: " ")
        #expect(DocumentSelection.anchor(selecting: space, in: shown, rendered: RenderedText.plain(source)) == nil)
    }

    /// A commented passage draws as a soft highlight that opens its threads, never as a strikethrough; a real
    /// strikethrough and a real link keep theirs, since the document's text view draws no link style of its own.
    @Test func aPassageIsAHighlightNotAStrikethrough() throws {
        let marked = "Net [~~daily totals~~](shaft-comment:c1) and ~~gone~~, see [notes](https://example.com)."
        let text = MarkdownAttributed.render(marked, comments: true).text
        let string = text.string as NSString
        let passage = text.attributes(at: string.range(of: "daily").location, effectiveRange: nil)
        #expect(passage[.strikethroughStyle] == nil)
        #expect((passage[.link] as? URL)?.scheme == CommentHighlight.scheme)
        #expect(passage[.backgroundColor] as? NSColor == MacColor.passage)
        let gone = text.attributes(at: string.range(of: "gone").location, effectiveRange: nil)
        #expect(gone[.strikethroughStyle] as? Int == NSUnderlineStyle.single.rawValue)
        let link = text.attributes(at: string.range(of: "notes").location, effectiveRange: nil)
        #expect(link[.foregroundColor] as? NSColor == MacColor.brand)
        #expect(link[.underlineStyle] as? Int == NSUnderlineStyle.single.rawValue)
        // A message draws the same Markdown as before: no passage, its links styled by the text view.
        let message = MarkdownAttributed.render(marked).text
        #expect(message.attributes(at: string.range(of: "daily").location, effectiveRange: nil)[.link] == nil)
    }
}

/// An inspector page's title in the toolbar (InspectorHeader): it gives way to the page's actions. A long document name
/// at the inspector's narrowest (320 pt) took the toolbar's room and AppKit dropped the pencil and ⋯ with no overflow,
/// so Select text (the one way to comment on a passage then) could not be reached.
struct InspectorTitleLimitTests {
    @Test func theTitleLeavesRoomForBackAndActionsAtTheNarrowestInspector() {
        let limit = MacChrome.inspectorTitleLimit(width: 320, buttons: 1, menus: 1)
        #expect(limit > 60)                       // a few letters of the name still show
        #expect(limit < 320 - 44 - 2 * Design.Header.height)
        #expect(MacChrome.inspectorTitleLimit(width: 320, buttons: 2, menus: 1) < limit)
    }

    @Test func beforeTheFirstMeasureTheTitleIsNotCut() {
        #expect(MacChrome.inspectorTitleLimit(width: 0, buttons: 1, menus: 1) == .infinity)
        #expect(MacChrome.inspectorTitleLimit(width: 100, buttons: 3, menus: 1) == 0)
    }
}
