import Foundation
import Testing
@testable import SHAFTKit

// Words over the speech that are nearly the ones being played: its own voice misheard, or the operator. They stop nothing
// and are not lost: the speech waits, they go to the reply under way, and it goes on. Invented text.

private let reply = "3f0c9e21a4b7d658"

private func heard(_ text: String, _ audio: ClosedRange<TimeInterval>, final: Bool = false) -> VoiceInput {
    .transcript(TranscriptEvent(text: text, isFinal: final, at: audio.upperBound + 0.4, audio: audio))
}

struct VoiceAlikeTests {
    /// Speaking since 3; the reply is still under way.
    private func speaking(_ text: String = "Domani hai la riunione con il gruppo alle nove, poi il pranzo con i colleghi.",
                          autoSend: Bool = true, endpointS: TimeInterval? = nil) -> VoiceTurn {
        var tuning = testTuning
        if let endpointS { tuning.endpointS = endpointS }
        tuning.autoSend = autoSend
        var turn = VoiceTurn(tuning: tuning, language: .it, instanceName: "Tundra", chunker: { SpeechChunker(language: .it) })
        _ = turn.run(.start(at: 0), heard("Cosa ho domani", 0.1...0.8, final: true), .submit(at: 1),
                     .stream(ChatStreamEvent(seq: 0, type: .draft, reply: reply, text: text), at: 2),
                     .stream(ChatStreamEvent(seq: 0, type: .stepEnd, reply: reply, answer: true), at: 2.1),
                     .speechStarted(id: 1, at: 3))
        _ = turn.takeSoundRows()
        precondition(turn.state == .speaking)
        return turn
    }
    private func ticks(_ turn: inout VoiceTurn, _ from: Double, _ to: Double) -> [VoiceAction] {
        stride(from: from, through: to, by: 0.1).flatMap { turn.handle(.tick(at: $0)) }
    }

    /// Bug: its own voice, misheard at the last word, stopped the reply and the work under way.
    @Test(arguments: [("Domani hai la riunione con il gruppo alle nove, poi il pranzo.", "hai la visione", 3.4...4.8, "visione"),
                      ("Allora apro la porta grande del garage qui sotto.", "apro la posta", 3.4...4.4, "posta"),
                      ("We can work together now and see how it goes.", "work to get paid now", 3.5...5, "work to get paid now")]
          as [(String, String, ClosedRange<TimeInterval>, String)])
    func theSpeechWaitsAndGoesOnAndTheWordsReachTheReply(_ row: (String, String, ClosedRange<TimeInterval>, String)) {
        var turn = speaking(row.0)
        var actions = turn.handle(heard(row.1, row.2, final: true))
        #expect(actions.first == .holdSpeaking(true))
        actions += ticks(&turn, row.2.upperBound + 0.5, row.2.upperBound + 5)
        #expect(actions.filter { $0 == .sendAddition(text: row.3) }.count == 1)
        #expect(actions.filter { $0 == .holdSpeaking(false) }.count == 1)
        #expect(!actions.contains(.stopSpeaking) && !actions.contains(.stopReply))
        #expect(turn.state == .speaking)
        #expect(turn.takeSoundRows().map(\.kind) == [.add])
    }

    @Test func aLaterResultThatIsItsOwnVoiceSendsNothing() {
        var turn = speaking()
        #expect(turn.handle(heard("la visione con il grippo", 3.6...5.6)).first == .holdSpeaking(true))
        var actions = turn.handle(heard("la riunione con il gruppo", 3.6...5.6, final: true))
        #expect(actions.contains(.holdSpeaking(false)))
        actions += ticks(&turn, 6.1, 11)
        #expect(!actions.contains(.stopSpeaking) && !actions.contains(.stopReply))
        #expect(!actions.contains { if case .sendAddition = $0 { true } else if case .send = $0 { true } else { false } })
        #expect(turn.state == .speaking)
    }

    @Test func wordsOfYoursAfterThemStopIt() {
        var turn = speaking()
        _ = turn.handle(heard("la visione con il grippo", 3.6...5.6))
        var actions = turn.handle(heard("la visione con il grippo spostala a venerdì", 3.6...7))
        #expect(actions.contains(.stopSpeaking) && actions.contains(.stopReply) && actions.contains(.holdSpeaking(false)))
        actions += ticks(&turn, 7.5, 12)
        #expect(actions.contains(.send(text: "la visione con il grippo spostala a venerdì")))
    }

    /// The speech is silent and the microphone still hears a voice: it is you.
    @Test func aVoiceOnceTheSpeechIsSilentStopsIt() {
        var turn = speaking()
        _ = turn.handle(heard("hai la visione", 3.4...4.8, final: true))             // held at 5.2
        #expect(!turn.handle(.voiced(until: 5.4)).contains(.stopSpeaking))             // the last of the speech, on its way
        #expect(turn.handle(.voiced(until: 6.1)).contains(.stopSpeaking))
        #expect(ticks(&turn, 6.2, 9).contains(.send(text: "visione")))
    }

    /// Bug found in review: with the voice still going on and no new words yet, they were sent half a second later.
    @Test func thePauseCountsFromTheVoiceThatProvedIt() {
        var turn = speaking(endpointS: 1.5)
        _ = turn.handle(heard("hai la visione", 3.4...4.8, final: true))
        var actions = turn.handle(.voiced(until: 6.1))
        #expect(actions.contains(.stopSpeaking))
        actions = ticks(&turn, 6.2, 7.5)
        #expect(!actions.contains(.send(text: "visione")))
        #expect(ticks(&turn, 7.6, 9.5).filter { $0 == .send(text: "visione") }.count == 1)
    }

    /// The end-of-turn pause is the usual one.
    @Test func theWordsWaitForThePause() {
        var turn = speaking(endpointS: 1.5)
        _ = turn.handle(heard("hai la visione", 3.4...4.8, final: true))
        #expect(!ticks(&turn, 5.3, 6.2).contains(.holdSpeaking(false)))
        #expect(ticks(&turn, 6.3, 9).filter { $0 == .sendAddition(text: "visione") }.count == 1)
    }

    /// Bug found in review: its own words, left out before yours, made the late final look like new words, sent again.
    @Test func aLateFinalWithItsOwnWordsFirstSendsNothingAgain() {
        var turn = speaking()
        _ = turn.handle(heard("domani hai la visione kon", 3...5))
        #expect(ticks(&turn, 5.5, 8).filter { $0 == .sendAddition(text: "visione kon") }.count == 1)
        var actions = turn.handle(.transcript(TranscriptEvent(text: "domani hai la visione kon", isFinal: true, at: 8.1, audio: 3...5)))
        actions += ticks(&turn, 8.2, 13)
        #expect(!actions.contains { if case .sendAddition = $0 { true } else if case .send = $0 { true } else { false } })
        #expect(!actions.contains(.stopSpeaking) && !actions.contains(.stopReply))
    }

    /// Bug found in review: with its own words gone from the next result, the ones left out before were still counted, and a
    /// new word of yours was lost.
    @Test func aNewWordInTheLateFinalIsNotLost() {
        var turn = speaking()
        _ = turn.handle(heard("domani hai la visione kon", 3...5))
        _ = turn.handle(heard("visione kon", 3...5.1))
        _ = ticks(&turn, 5.6, 8)
        var actions = turn.handle(.transcript(TranscriptEvent(text: "visione kon oggi", isFinal: true, at: 8.1, audio: 3...5.6)))
        actions += ticks(&turn, 8.2, 13)
        #expect(actions.contains { if case .sendAddition(let text) = $0 { text == "oggi" } else if case .send(let text) = $0 { text == "oggi" } else { false } })
    }

    /// Bug found in review: the words left out were counted though the late final did not have them, so a new word of yours
    /// was taken for one already sent, and the speech went on over it. Each stops it or is sent, as over any speech.
    @Test(arguments: ["stop", "basta", "aspetta", "no", "martedì", "chiama Anna"], ["visione kon ", "domani hai la visione kon ", "domani hai la ", "visione "])
    func aNewWordInALateFinalStopsItOrIsSent(word: String, before: String) {
        var turn = speaking()
        _ = turn.handle(heard("domani hai la visione kon", 3...5))
        #expect(ticks(&turn, 5.5, 8).contains(.sendAddition(text: "visione kon")))
        var actions = turn.handle(.transcript(TranscriptEvent(text: before + word, isFinal: true, at: 8.1, audio: 3...7.6)))
        actions += ticks(&turn, 8.2, 13)
        let sent = actions.contains {
            if case .send(let text) = $0 { text.hasSuffix(word) } else if case .sendAddition(let text) = $0 { text.hasSuffix(word) } else { false }
        }
        #expect(sent || actions.contains(.stopReply), "\(actions)")
        if VoiceTurn.isStopWord(word), before.hasSuffix("kon ") { #expect(actions.contains(.stopReply) && !sent) }
    }

    /// Bugs found in review: a word like the one sent in its place, and one written together with a word already sent.
    @Test(arguments: [("domani hai la missione", "missione"), ("domani hai la visione,stop", "stop")])
    func aWordInPlaceOfOneSentIsNotLost(text: String, word: String) {
        var turn = speaking()
        _ = turn.handle(heard("domani hai la visione kon", 3...5))
        _ = ticks(&turn, 5.5, 8)
        var actions = turn.handle(.transcript(TranscriptEvent(text: text, isFinal: true, at: 8.1, audio: 3...7.6)))
        actions += ticks(&turn, 8.2, 13)
        if word == "stop" { #expect(actions.contains(.stopReply)) }
        #expect(actions.contains(.stopReply) || actions.contains {
            if case .send(let text) = $0 { text.hasSuffix(word) } else if case .sendAddition(let text) = $0 { text.hasSuffix(word) } else { false }
        }, "\(actions)")
    }

    /// The same from a source that does not say when it was said.
    @Test func aStopWrittenTogetherWithAWordSentStopsItWithoutTimes() {
        var turn = speaking()
        _ = turn.handle(.transcript(TranscriptEvent(text: "domani hai la visione kon", isFinal: false, at: 5.4)))
        #expect(ticks(&turn, 5.5, 8).contains(.sendAddition(text: "visione kon")))
        #expect(turn.handle(.transcript(TranscriptEvent(text: "domani hai la visione kon,stop", isFinal: true, at: 8.1))).contains(.stopReply))
    }

    /// Bug found in review: a "stop" not final yet, then a final result without it: nothing stopped.
    @Test func aStopTakenBackStillStopsIt() {
        var turn = speaking()
        _ = turn.handle(heard("domani hai la visione kon", 3...5))
        #expect(turn.handle(heard("stop", 3...5.4)).contains(.stopReply))
        _ = turn.handle(heard("domani hai la riunione", 3...5.5, final: true))
        #expect(!ticks(&turn, 6, 11).contains(.sendAddition(text: "stop")))
    }

    /// Bug found comparing with the rule before: "piove" sounds like the "nove" already sent, and was taken for it.
    @Test func aNewWordLikeOneSentIsNotLost() {
        var turn = speaking()
        _ = turn.handle(heard("kon il gruppo alle nove", 4.7...6.5))
        #expect(ticks(&turn, 7, 12).contains(.sendAddition(text: "kon il gruppo alle nove")))
        var actions = turn.handle(.transcript(TranscriptEvent(text: "nove piove", isFinal: true, at: 12.1, audio: 4.7...9)))
        actions += ticks(&turn, 12.2, 17)
        #expect(actions.contains { if case .send(let text) = $0 { text == "piove" } else if case .sendAddition(let text) = $0 { text == "piove" } else { false } })
    }

    /// Bug found in review: a word of yours it was not sure of was added with them, and the speech went on over you.
    @Test func aWordOfYoursBeforeThemStopsIt() {
        var turn = speaking()
        var actions = turn.handle(.transcript(TranscriptEvent(text: "piove", isFinal: true, at: 4, audio: 3.2...3.6, confidence: 0.2)))
        actions += turn.handle(heard("hai la visione", 3.7...4.8, final: true))
        #expect(actions.contains(.stopSpeaking) && !actions.contains { if case .sendAddition = $0 { true } else { false } })
    }

    /// Bug found in review: taken back by the transcriber and then no microphone: it stayed your turn for ever.
    @Test func wordsTakenBackBeforeTheMicrophoneIsLostEndTheWait() {
        var turn = speaking()
        _ = turn.handle(heard("la visione con il grippo", 3.6...5.6))
        _ = turn.handle(heard("", 3.6...5.8))
        let actions = turn.handle(.captureUnavailable)
        #expect(actions.filter { $0 == .holdSpeaking(false) }.count == 1)
        #expect(turn.state == .speaking)
    }

    @Test func sendMakesThemYourTurn() {
        var turn = speaking()
        _ = turn.handle(heard("hai la visione", 3.4...4.8, final: true))
        let actions = turn.handle(.submit(at: 5.3))
        #expect(actions.contains(.stopSpeaking) && actions.contains(.send(text: "visione")))
    }

    /// Nothing more will be heard: what was heard is not lost, and the speech does not stay held.
    @Test func aLostMicrophoneSendsThem() {
        var turn = speaking()
        _ = turn.handle(heard("hai la visione", 3.4...4.8, final: true))
        let actions = turn.handle(.captureUnavailable)
        #expect(actions.contains(.sendAddition(text: "visione")) && actions.contains(.holdSpeaking(false)))
        #expect(turn.state == .speaking)
    }

    /// Bug found in review: with nothing to end the wait, the speech stayed held for ever.
    @Test func autoSendSwitchedOffDoesNotLeaveItHeld() {
        var turn = speaking()
        _ = turn.handle(heard("hai la visione", 3.4...4.8, final: true))
        #expect(turn.handle(.autoSend(false, at: 5.3)).contains(.stopSpeaking))
        #expect(turn.handle(.submit(at: 7)).contains(.send(text: "visione")))
    }

    /// Bug found in review: a "stop" whose final result the reset took away was sent as a message.
    @Test(arguments: [false, true]) func aStopBeforeACaptureResetStopsIt(voiced: Bool) {
        var turn = speaking()
        _ = turn.handle(heard("hai la visione kon", 3.4...5))
        var actions = turn.handle(heard("stop", 3.4...5.4))
        if voiced { actions += turn.handle(.voiced(until: 6.3)) }
        actions += turn.handle(.captureReset)
        #expect(actions.contains(.stopSpeaking) && actions.contains(.stopReply))
        actions += ticks(&turn, 6.4, 11)
        #expect(!actions.contains { if case .sendAddition = $0 { true } else if case .send = $0 { true } else { false } })
    }

    /// A day, a number, a word people interrupt with, or a word that sounds like none of its own: yours, as before.
    @Test(arguments: ["gruppo alle otto", "hai la riunione martedì", "hai la riunione aspetta", "hai la spostala"])
    func whatSaysSomethingElseStopsIt(text: String) {
        var turn = speaking()
        #expect(turn.handle(heard(text, 3.6...6, final: true)).contains(.stopSpeaking))
    }

    /// Without auto-send nothing would end the wait.
    @Test func withoutAutoSendTheyStopItAsBefore() {
        var turn = speaking(autoSend: false)
        #expect(turn.handle(heard("hai la visione", 3.4...4.8, final: true)).contains(.stopSpeaking))
    }
}
