import Testing
@testable import SHAFTKit

struct CoworkSpeechTests {
    private func draft(_ text: String) -> ChatStreamEvent {
        ChatStreamEvent(seq: 1, type: .draft, reply: "reply", text: text)
    }

    private func end(answer: Bool) -> ChatStreamEvent {
        ChatStreamEvent(seq: 2, type: .stepEnd, reply: "reply", answer: answer)
    }

    @Test func splitTagsAndOpeningThenAnswer() throws {
        var speech = CoworkSpeech(language: .en)
        for part in [" ", "*", "*[vo", "ce]", "*", "*", " Checking."] {
            speech.receive(draft(part), at: 1)
        }
        speech.receive(end(answer: false), at: 2)
        let opening = try #require(speech.pending.first)
        #expect(opening.text == "Checking.")
        speech.start(opening)
        speech.receive(draft("[voice] All clear. Another"), at: 3)
        let first = try #require(speech.pending.first)
        #expect(first.text == "All clear.")
        speech.start(first)
        speech.receive(draft(" sentence."), at: 4)
        speech.receive(end(answer: true), at: 4)
        #expect(speech.complete(body: "All clear. Another sentence.", kind: .voice, at: 5) == .spoken)
        #expect(speech.pending.map(\.text) == ["Another sentence."])
    }

    @Test func nonVoiceStepsNeverSpeakLive() {
        for tag in ["", "[note]", "[done]", "**[nota]**", "[fatto]"] {
            var speech = CoworkSpeech(language: .en)
            speech.receive(draft(tag + " Checking. Done."), at: 1)
            speech.receive(end(answer: true), at: 2)
            #expect(speech.pending.isEmpty)
            #expect(speech.complete(body: "Checking. Done.", kind: .note, at: 3) == .regular)
        }
    }

    @Test func anOpeningExpiresAndIsOvertaken() throws {
        var speech = CoworkSpeech(language: .en)
        speech.receive(draft("[voice] Checking."), at: 1)
        speech.receive(end(answer: false), at: 1)
        let opening = try #require(speech.pending.first)
        #expect(speech.canStart(opening, at: 8.9))
        #expect(!speech.canStart(opening, at: 9))
        speech.receive(draft("[voice] Done."), at: 3)
        #expect(!speech.canStart(opening, at: 3))
        speech.receive(end(answer: true), at: 4)
        #expect(speech.pending.map(\.text) == ["Done."])
    }

    @Test func completionBeforeStepEndKeepsOnlyUnsaidText() throws {
        var speech = CoworkSpeech(language: .en)
        speech.receive(draft("[voice] First. Sec"), at: 1)
        speech.start(try #require(speech.pending.first))
        #expect(speech.complete(body: "First. Second.", kind: .voice, at: 2) == .spoken)
        #expect(speech.pending.map(\.text) == ["Second."])
    }

    /// Completing a streamed voice reply from its saved speech must leave the screen-only note out of the queue.
    @Test func completionKeepsOnlyUnsaidSpeechBeforeTheNote() throws {
        var speech = CoworkSpeech(language: .en)
        speech.receive(draft("[voice] First. Second."), at: 1)
        speech.receive(end(answer: true), at: 2)
        speech.start(try #require(speech.pending.first))
        let aloud = "First. Second."
        #expect(speech.complete(body: aloud, kind: .voice, at: 3) == .spoken)
        #expect(speech.pending.map(\.text) == ["Second."])
    }

    @Test func interruptedOrFailedAfterSpeechDoesNotRepeat() throws {
        for interrupted in [true, false] {
            var speech = CoworkSpeech(language: .en)
            speech.receive(draft("[voice] First. Second"), at: 1)
            speech.start(try #require(speech.pending.first))
            if interrupted { speech.interrupt() } else { speech.streamFailed() }
            #expect(speech.complete(body: "First. Second.", kind: .voice, at: 2) == .note)
        }
        var silent = CoworkSpeech(language: .en)
        silent.receive(draft("[voice] First. Second"), at: 1)
        silent.streamFailed()
        #expect(silent.complete(body: "First. Second.", kind: .voice, at: 2) == .regular)
    }

    /// Bug guarded (Grok review): after its opening sentence was heard, an answer sentence that could not be played
    /// made the whole answer a notification, never said.
    @Test func anAnswerNotYetHeardIsSaidWholeWhateverTheOpeningSaid() throws {
        var speech = CoworkSpeech(language: .en)
        speech.receive(draft("[voice] Checking."), at: 1)
        speech.receive(end(answer: false), at: 1)
        speech.start(try #require(speech.pending.first))
        speech.receive(draft("[voice] First. Second"), at: 3)
        let first = try #require(speech.pending.first)
        speech.start(first)
        speech.didNotSpeak(first)
        speech.didNotSpeak(first)                     // told twice: nothing left to take back
        speech.interrupt()
        #expect(speech.complete(body: "First. Second.", kind: .voice, at: 4) == .regular)
    }
}
