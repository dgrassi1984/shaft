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

    /// 2027-01-02: Send disables the field while it waits for the last words, and iOS then accepts its suggestion. That
    /// change passed for the operator's: late words and the server's refinement were dropped without a word.
    func testASystemChangeWhileSendWaitsLosesNoWords() {
        var text = DictationText(base: "")
        text.apply(event("teh second line", final: false))
        let changed = "the second line"

        // Taken for the operator's edit, it ends the span, and the refinement with it.
        var lost = text.span
        lost.trackFieldEdit(to: changed)
        XCTAssertFalse(lost.isIntact)
        XCTAssertNil(lost.apply(refined: "The second line, please.", to: changed))

        var held = HeldFieldText()
        held.hold(text.text)
        XCTAssertEqual(held.restored(from: changed), "teh second line")
        XCTAssertNil(held.restored(from: text.text))

        // The words that come late are written, and are then what the field should read.
        text.apply(event("teh second line please", final: true))
        held.wrote(text.text)
        XCTAssertNil(held.restored(from: text.text))
        let field = held.restored(from: changed)
        XCTAssertEqual(field, "teh second line please")
        var span = text.span
        span.trackFieldEdit(to: field ?? changed)
        XCTAssertEqual(span.apply(refined: "The second line, please.", to: field ?? changed), "The second line, please.")
    }

    /// With no Send waiting, every change that dictation did not write is the operator's.
    func testAnEditWithNoSendWaitingIsKept() {
        var held = HeldFieldText()
        XCTAssertNil(held.restored(from: "typed"))
        held.wrote("dictated")
        XCTAssertNil(held.restored(from: "typed"))
        held.hold("dictated")
        held.release()
        XCTAssertNil(held.restored(from: "typed"))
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

    func testCaretPositionsAndClamping() {
        let cases = [(-1, "new left right"), (0, "new left right"), (4, "left new right"),
                     (10, "left right new"), (99, "left right new")]
        for (caret, expected) in cases {
            var text = DictationText(base: "left right", caret: caret)
            text.apply(event("new", final: true))
            XCTAssertEqual(text.text, expected, "caret \(caret)")
        }
    }

    func testCaretRoundsDownInsideAnEmoji() {
        var surrogate = DictationText(base: "A🙂B", caret: 2)
        surrogate.apply(event("new", final: true))
        XCTAssertEqual(surrogate.text, "A new 🙂B")

        var cluster = DictationText(base: "A👩‍🚀B", caret: 3)
        cluster.apply(event("new", final: true))
        XCTAssertEqual(cluster.text, "A new 👩‍🚀B")
    }

    func testVolatileAndFinalResultsBeforeAComma() {
        let base = "Pack, please"
        var text = DictationText(base: base, caret: 4)
        XCTAssertEqual(text.text, base)
        text.apply(event("a", final: false))
        XCTAssertEqual(text.text, "Pack a, please")
        text.apply(event("a blue", final: false))
        XCTAssertEqual(text.text, "Pack a blue, please")
        text.apply(event("a green bag", final: true))
        XCTAssertEqual(text.text, "Pack a green bag, please")
        text.apply(event("today", final: true))
        XCTAssertEqual(text.text, "Pack a green bag today, please")
        XCTAssertEqual(text.base, base)
    }

    func testEndCountsUTF16AndExcludesTheTrailingSeparator() {
        var text = DictationText(base: "🙂bag", caret: 2)
        XCTAssertEqual(text.end, 2)
        XCTAssertEqual(text.span.end, 2)
        text.apply(event("blue", final: true))
        XCTAssertEqual(text.text, "🙂 blue bag")
        XCTAssertEqual(text.end, 7)
        XCTAssertEqual(text.span.end, 7)
    }

    func testRefinementReplacesOnlyTheMiddleSpanAfterAnEditBeyondTheComma() {
        var text = DictationText(base: "Pack, please", caret: 4)
        text.apply(event("the bag", final: true))
        var span = text.span
        let edited = "Pack the bag, please!"
        span.trackEdit(to: edited)
        XCTAssertEqual(span.end, 12)
        XCTAssertEqual(span.apply(refined: "a blue bag", to: edited), "Pack a blue bag, please!")
        XCTAssertEqual(span.refinedEnd, 15)
    }

    func testTypingAgainstTheMiddleSpanDropsIt() {
        var text = DictationText(base: "Pack, please", caret: 4)
        text.apply(event("the bag", final: true))
        var span = text.span
        let edited = "Pack the bags, please"
        span.trackEdit(to: edited)
        XCTAssertFalse(span.isIntact)
        XCTAssertNil(span.end)
        XCTAssertNil(span.apply(refined: "a blue bag", to: edited))
    }

    func testEmptyMiddleSpanTracksEditsAndRefinesAtItsPlace() {
        let base = "Pack, please"
        var span = DictationText(base: base, caret: 4).span
        span.trackFieldEdit(to: base)
        XCTAssertEqual(span.end, 4)
        span.trackFieldEdit(to: "Pack, please!")
        XCTAssertEqual(span.end, 4)
        let edited = "🙂 Pack, please!"
        span.trackFieldEdit(to: edited)
        XCTAssertEqual(span.end, 7)
        XCTAssertEqual(span.apply(refined: "the bag", to: edited), "🙂 Pack the bag, please!")
    }

    /// The caret goes after the refined words, before the space put in after them: the next word typed must not join the
    /// one that follows.
    func testRefinedEndStopsBeforeTheSeparator() {
        var span = DictationText(base: "🙂 left right", caret: 8).span
        XCTAssertEqual(span.apply(refined: "new", to: "🙂 left right"), "🙂 left new right")
        XCTAssertEqual(span.refinedEnd, 11)
    }

    func testEmptySpanMovesToTheEndAfterAnEditAcrossItsPlace() {
        var span = DictationText(base: "Pack, please", caret: 4).span
        span.trackFieldEdit(to: "Wait here")
        XCTAssertEqual(span.end, 9)
    }
}
