@testable import SHAFTKit
import XCTest

final class DictationTextTests: XCTestCase {
    private func event(_ text: String, final: Bool) -> TranscriptEvent {
        TranscriptEvent(text: text, isFinal: final, at: 0)
    }

    func testNothingHeardKeepsTheDraftAsItWas() {
        XCTAssertEqual(DictationText(base: "").text, "")
        XCTAssertEqual(DictationText(base: "Hello").text, "Hello")
    }

    func testVolatileReplacesAndFinalsAccumulate() {
        var text = DictationText(base: "")
        text.apply(event("Ciao", final: false))
        XCTAssertEqual(text.text, "Ciao")
        text.apply(event("Ciao come", final: false))
        XCTAssertEqual(text.text, "Ciao come")
        text.apply(event("Ciao, come stai?", final: true))
        XCTAssertEqual(text.text, "Ciao, come stai?")
        text.apply(event("Tutto", final: false))
        XCTAssertEqual(text.text, "Ciao, come stai? Tutto")
        text.apply(event(" Tutto bene. ", final: true))
        XCTAssertEqual(text.text, "Ciao, come stai? Tutto bene.")
    }

    /// Dictating after typed text: one space between, never glued to the last word, never doubled after a space or a
    /// new line.
    func testSeparatorAfterTheDraft() {
        var glued = DictationText(base: "See this")
        glued.apply(event("and that", final: false))
        XCTAssertEqual(glued.text, "See this and that")
        var spaced = DictationText(base: "See this ")
        spaced.apply(event("and that", final: true))
        XCTAssertEqual(spaced.text, "See this and that")
        var line = DictationText(base: "First\n")
        line.apply(event("second", final: true))
        XCTAssertEqual(line.text, "First\nsecond")
    }

    /// An empty final (nothing more was heard) clears the volatile text and adds no stray space.
    func testEmptyFinalAddsNothing() {
        var text = DictationText(base: "")
        text.apply(event("one", final: true))
        text.apply(event("tw", final: false))
        text.apply(event("  ", final: true))
        XCTAssertEqual(text.text, "one")
        XCTAssertEqual(text.finals, ["one"])
    }

    func testTypingWhileNoWordsWereRecognizedKeepsRefinement() {
        var span = DictationText(base: "").span
        span.trackFieldEdit(to: "x")
        XCTAssertTrue(span.isIntact)
        XCTAssertEqual(span.apply(refined: "dictated words", to: "x"), "x dictated words")
    }
}
