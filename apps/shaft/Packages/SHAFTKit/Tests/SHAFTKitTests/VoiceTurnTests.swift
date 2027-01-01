import Foundation
import Testing
@testable import SHAFTKit

/// A tiny sentence chunker for these tests, so VoiceTurn is tested without the real markdown one: a sentence ends at
/// ".", "?" or "!"; `finish` gives what is still open.
struct TestChunker: SpeechChunking {
    private var open = ""

    mutating func feed(_ markdown: String) -> [String] {
        var sentences: [String] = []
        for character in markdown {
            open.append(character)
            if ".?!".contains(character) {
                let sentence = open.trimmingCharacters(in: .whitespaces)
                if !sentence.isEmpty { sentences.append(sentence) }
                open = ""
            }
        }
        return sentences
    }

    mutating func finish() -> [String] {
        defer { open = "" }
        let rest = open.trimmingCharacters(in: .whitespaces)
        return rest.isEmpty ? [] : [rest]
    }
}

private let r1 = "3f0c9e21a4b7d658"
private let r2 = "7a1e5c9b2d4f6083"
private let waitingPhase = "waiting: tundra is pausing its cycle for you (live-20261109)"

// MARK: - Scripted inputs (invented text)

private func vol(_ text: String, _ at: TimeInterval, _ audio: ClosedRange<TimeInterval>? = nil) -> VoiceInput {
    .transcript(TranscriptEvent(text: text, isFinal: false, at: at, audio: audio))
}
private func fin(_ text: String, _ at: TimeInterval, _ audio: ClosedRange<TimeInterval>? = nil) -> VoiceInput {
    .transcript(TranscriptEvent(text: text, isFinal: true, at: at, audio: audio))
}
private func tick(_ at: TimeInterval) -> VoiceInput { .tick(at: at) }
private func started(_ id: Int, _ at: TimeInterval) -> VoiceInput { .speechStarted(id: id, at: at) }
private func finished(_ id: Int, _ at: TimeInterval) -> VoiceInput { .speechFinished(id: id, at: at) }

private func event(_ type: ChatStreamEvent.Kind, _ reply: String, text: String? = nil, answer: Bool? = nil,
                   phase: String? = nil, detail: String? = nil, name: String? = nil, ok: Bool? = nil,
                   failure: String? = nil) -> ChatStreamEvent {
    ChatStreamEvent(seq: 0, type: type, reply: reply, text: text, answer: answer, phase: phase, detail: detail,
                    name: name, ok: ok, failure: failure)
}
private func draft(_ text: String, _ at: TimeInterval, _ reply: String = r1) -> VoiceInput {
    .stream(event(.draft, reply, text: text), at: at)
}
private func stepEnd(answer: Bool, _ at: TimeInterval, _ reply: String = r1) -> VoiceInput {
    .stream(event(.stepEnd, reply, answer: answer), at: at)
}
private func status(_ phase: String?, _ detail: String?, _ at: TimeInterval, _ reply: String = r1) -> VoiceInput {
    .stream(event(.status, reply, phase: phase, detail: detail), at: at)
}
private func toolStart(_ name: String, _ at: TimeInterval, _ reply: String = r1) -> VoiceInput {
    .stream(event(.toolStart, reply, name: name), at: at)
}
private func toolEnd(_ name: String, _ at: TimeInterval, _ reply: String = r1) -> VoiceInput {
    .stream(event(.toolEnd, reply, name: name, ok: true), at: at)
}
private func answer(_ text: String, _ at: TimeInterval, _ reply: String = r1) -> VoiceInput {
    .stream(event(.answer, reply, text: text), at: at)
}
private func end(_ failure: String?, _ at: TimeInterval, _ reply: String = r1) -> VoiceInput {
    .stream(event(.end, reply, failure: failure), at: at)
}

/// The timings these tests were written with: a 0.8 s end-of-turn wait (the default before 2026-12-02), the rest
/// default. Each test reads in round numbers on it; `theDefaultEndOfTurnWaitLetsYouPauseToThink` covers the default.
let testTuning = VoiceTuning(endpointS: 0.8)

private func makeTurn(_ language: VoiceLanguage = .en, tuning: VoiceTuning = testTuning) -> VoiceTurn {
    VoiceTurn(tuning: tuning, language: language, instanceName: "Tundra", chunker: { TestChunker() })
}

/// Listening, then "What is the weather?" heard and sent at 2.5 (default tuning: endpoint 0.8 s, barge-in 2 words,
/// filler 3 s, working sound on with 0.6 s of grace).
private func thinkingTurn(_ language: VoiceLanguage = .en, tuning: VoiceTuning = testTuning) -> VoiceTurn {
    var turn = makeTurn(language, tuning: tuning)
    let actions = turn.run(.start(at: 0), vol("what is the", 1.0), fin("What is the weather?", 1.5), tick(2.5))
    precondition(actions == [.state(.listening), .state(.userTalking), .showTranscript("what is the"),
                             .showTranscript("What is the weather?"), .send(text: "What is the weather?"),
                             .showTranscript(""), .state(.thinking)], "\(actions)")
    return turn
}

extension VoiceTurn {
    mutating func run(_ inputs: VoiceInput...) -> [VoiceAction] {
        var actions: [VoiceAction] = []
        for input in inputs { actions += handle(input) }
        return actions
    }
}

/// The working sound alternates on, off, on…: never two ons (or two offs) in a row.
private func workingAlternates(_ actions: [VoiceAction]) -> Bool {
    var on = false
    for action in actions {
        if case .workingSound(let value) = action {
            if value == on { return false }
            on = value
        }
    }
    return true
}

struct VoiceTurnTests {
    // MARK: Start, your turn, end of turn

    @Test func startListensOnceAndNothingHappensBeforeIt() {
        var turn = makeTurn()
        #expect(turn.state == .idle)
        #expect(turn.run(vol("hello there", 0.5), fin("Hello there.", 0.6), tick(5), draft("Hi.", 5.1),
                         started(1, 5.2), .sendFailed(message: "no", at: 5.3)) == [])
        #expect(turn.state == .idle)
        #expect(turn.handle(.start(at: 6)) == [.state(.listening)])
        #expect(turn.handle(.start(at: 7)) == [])
        #expect(turn.state == .listening)
    }

    @Test func aTranscriptWhileListeningShowsYouTalkingAndTheLiveTextIsFinalsSoFarPlusTheVolatile() {
        var turn = makeTurn()
        _ = turn.handle(.start(at: 0))
        #expect(turn.handle(vol("what", 1.0)) == [.state(.userTalking), .showTranscript("what")])
        #expect(turn.handle(vol("what is the", 1.2)) == [.showTranscript("what is the")])
        #expect(turn.handle(vol("what is the", 1.3)) == [])
        #expect(turn.handle(fin("What is the weather?", 1.5)) == [.showTranscript("What is the weather?")])
        #expect(turn.handle(vol("in Milan", 1.8)) == [.showTranscript("What is the weather? in Milan")])
        #expect(turn.state == .userTalking)
    }

    @Test func theTurnEndsAfterEndpointOfSilenceAfterTheLastFinalAndSendsAllItsFinalText() {
        var turn = makeTurn()
        _ = turn.run(.start(at: 0), vol("what is", 1.0), fin("What is the weather?", 1.5), fin("In Milan.", 2.0))
        #expect(turn.handle(tick(2.7)) == [])
        #expect(turn.handle(tick(2.9)) == [.send(text: "What is the weather? In Milan."), .showTranscript(""),
                                           .state(.thinking)])
        #expect(turn.handle(tick(3.5)) == [])
        #expect(turn.state == .thinking)
    }

    @Test func aNewerResultHoldsTheEndOfTurn() {
        var turn = makeTurn()
        _ = turn.run(.start(at: 0), fin("What is the weather?", 1.5))
        #expect(turn.handle(vol("and", 2.0)) == [.showTranscript("What is the weather? and")])
        #expect(turn.handle(tick(2.4)) == [])
        #expect(turn.handle(tick(3.0)) == [])
        #expect(turn.handle(fin("and tomorrow?", 3.1)) == [.showTranscript("What is the weather? and tomorrow?")])
        #expect(turn.handle(tick(3.8)) == [])
        #expect(turn.handle(tick(4.0)) == [.send(text: "What is the weather? and tomorrow?"), .showTranscript(""),
                                           .state(.thinking)])
    }

    @Test func aVolatileResultWithNoNewWordsCountsAsFinalAndItsLateFinalIsNotHeardTwice() {
        var turn = makeTurn()
        _ = turn.handle(.start(at: 0))
        #expect(turn.handle(vol("turn on the lights", 1.0)) == [.state(.userTalking),
                                                                 .showTranscript("turn on the lights")])
        #expect(turn.handle(vol("turn on the lights", 2.0)) == [])     // unchanged: the wait does not restart
        #expect(turn.handle(vol("turn on the lights.", 2.5)) == [.showTranscript("turn on the lights.")])   // nor a full stop
        #expect(turn.handle(tick(2.7)) == [])
        #expect(turn.handle(tick(2.9)) == [.send(text: "turn on the lights."), .showTranscript(""),
                                           .state(.thinking)])
        // The transcriber's own final for the same words comes late: not a second turn, not a barge-in.
        #expect(turn.handle(fin("Turn on the lights.", 3.6)) == [])
        #expect(turn.handle(tick(5.0)) == [])
        #expect(turn.state == .thinking)
    }

    /// Bug (2026-12-10): the transcriber confirms an Italian sentence 2.8 to 4.7 s after its last word, and the end of
    /// the turn waited for that, then `endpointS` more: every spoken turn left 4.5 to 6 s late. The results below are
    /// the ones it gave for this sentence, with the times they came.
    @Test func theTurnEndsFromYourLastWordsNotFromTheTranscribersLateFinal() {
        var turn = makeTurn(.it, tuning: VoiceTuning())
        _ = turn.run(.start(at: 0), vol("Cosa ho in agenda", 1.1), vol("Cosa ho in agenda oggi pomeriggio", 1.9))
        let sent = stride(from: 2.0, through: 8.0, by: 0.1).first { at in
            turn.handle(tick(at)).contains(.send(text: "Cosa ho in agenda oggi pomeriggio"))
        }
        #expect(sent.map { $0 <= 4.5 } == true, "\(String(describing: sent))")
        #expect(turn.handle(fin("Cosa ho in agenda oggi pomeriggio?", 4.9)) == [])
        #expect(turn.state == .thinking)
    }

    /// A pause as long as `endpointS` shows as a second more between two volatile results: still your turn.
    @Test func aPauseToThinkBetweenTwoVolatileResultsDoesNotEndTheTurn() {
        var turn = makeTurn(.it, tuning: VoiceTuning())
        _ = turn.run(.start(at: 0), vol("Metti la riunione con Marco", 2.0))
        #expect(turn.handle(tick(4.4)) == [])
        _ = turn.handle(vol("Metti la riunione con Marco e poi avvisa anche Giulia", 4.45))
        #expect(turn.handle(tick(6.9)) == [])
        #expect(turn.handle(tick(7.0)).first == .send(text: "Metti la riunione con Marco e poi avvisa anche Giulia"))
    }

    /// Bug (2026-12-19): a turn went 2.5 s after its last word, a second of it only because the transcriber's results
    /// come a second apart. The microphone knows when you stopped.
    @Test func theTurnEndsFromTheSilenceTheMicrophoneHears() {
        var turn = makeTurn(.it, tuning: VoiceTuning())
        _ = turn.run(.start(at: 0), vol("Che impegni ho", 1.0, 0...1), .voiced(until: 1.6), tick(1.6),
                     vol("Che impegni ho domani", 2.0, 0...1.9))
        #expect(turn.handle(tick(3.0)) == [])                     // 1.4 s of silence: not yet
        #expect(turn.handle(tick(3.15)).first == .send(text: "Che impegni ho domani"))
        #expect(turn.handle(draft("Due riunioni.\n", 4.0)) != [])
        #expect(turn.handle(started(1, 4.6)).contains(where: {
            guard case .waited(let turnEnd, let total) = $0 else { return false }
            return abs(turnEnd - 1.55) < 0.001 && abs(total - 3.0) < 0.001
        }))
    }

    /// Guarded: words not written down yet (the voice went on after the last result's audio), or a voice still going
    /// on, must not end the turn early; nor may a noise after the last word hold it for ever.
    @Test func silenceCountsOnlyOnceTheTranscriberHasCaughtUp() {
        var behind = makeTurn(.it, tuning: VoiceTuning())
        _ = behind.run(.start(at: 0), vol("Metti la riunione", 1.0, 0...1), .voiced(until: 1.8))
        #expect(behind.handle(tick(3.4)) == [])                   // its last 0.8 s of voice has no words yet
        #expect(behind.handle(tick(3.6)).first == .send(text: "Metti la riunione"))   // the words' own rule, as before

        // Review: a final has no volatile after it, and was taken to cover whatever the microphone heard later.
        var going = makeTurn(.it, tuning: VoiceTuning())
        _ = going.run(.start(at: 0), fin("Chiama Marco.", 2.0, 0...1.2), .voiced(until: 1.8))
        #expect(going.handle(tick(3.4)) == [])
        // And a voice the microphone lost early ("Chiama…", then too faint) does not cut the words that follow.
        var lost = makeTurn(.it, tuning: VoiceTuning())
        _ = lost.run(.start(at: 0), .voiced(until: 1.0), vol("Chiama Marco domani", 2.2, 0...2.1))
        #expect(lost.handle(tick(2.6)) == [])

        var talking = makeTurn(.it, tuning: VoiceTuning())
        _ = talking.run(.start(at: 0), vol("Metti la riunione", 1.0, 0...1), .voiced(until: 2.4))
        #expect(talking.handle(tick(2.5)) == [])
    }

    /// Bug (2026-12-31): a requested photo went at the shutter, and the words said just before it, not written down
    /// yet, went alone in the next message.
    @Test(arguments: [true, false])
    func aRequestedPhotoWaitsForTheWordsBeingSaid(autoSend: Bool) {
        func photo(_ turn: inout VoiceTurn, _ input: VoiceInput) -> [VoiceAction] {
            turn.handle(input, endpointing: true, hasPhotos: true, answeringPhoto: true)
        }
        var turn = makeTurn(tuning: VoiceTuning(endpointS: 0.8, autoSend: autoSend))
        _ = turn.run(.start(at: 0), vol("This is the", 1.0, 0...1), .voiced(until: 1.6))
        #expect(photo(&turn, .photoTaken(at: 1.6)) == [])
        #expect(photo(&turn, tick(1.7)) == [])
        _ = photo(&turn, vol("This is the back label", 2.0, 0...1.6))
        #expect(photo(&turn, tick(2.3)) == [])
        #expect(photo(&turn, tick(2.5)).first == .send(text: "This is the back label"))

        // A voice with no word yet: its first words are waited for.
        var early = makeTurn(tuning: VoiceTuning(endpointS: 0.8, autoSend: autoSend))
        _ = early.run(.start(at: 0), .voiced(until: 1.0))
        #expect(photo(&early, .photoTaken(at: 1.0)) == [])
        _ = photo(&early, vol("Here", 1.9, 0.6...1.0))
        #expect(photo(&early, tick(2.4)).first == .send(text: "Here"))

        // A noise has none, and does not hold the photo for ever.
        var noise = makeTurn(tuning: VoiceTuning(endpointS: 0.8, autoSend: autoSend))
        _ = noise.run(.start(at: 0), .voiced(until: 1.0))
        #expect(photo(&noise, .photoTaken(at: 1.0)) == [])
        _ = photo(&noise, .voiced(until: 5.0))
        #expect(photo(&noise, tick(3.5)) == [])
        #expect(photo(&noise, tick(3.7)).contains(.send(text: "")))

        // Silent: at once. Muted while it waits: with the words there are.
        var silent = makeTurn(tuning: VoiceTuning(endpointS: 0.8, autoSend: autoSend))
        _ = silent.handle(.start(at: 0))
        #expect(photo(&silent, .photoTaken(at: 5)).contains(.send(text: "")))
        var muted = makeTurn(tuning: VoiceTuning(endpointS: 0.8, autoSend: autoSend))
        _ = muted.run(.start(at: 0), vol("This one", 1.0, 0...1))
        #expect(photo(&muted, .photoTaken(at: 1.1)) == [])
        #expect(photo(&muted, .mute(true, at: 1.2)).contains(.send(text: "This one")))
        #expect(!photo(&muted, tick(4)).contains { if case .send = $0 { true } else { false } })

        // The photo went with the words a mute ended, before the shutter was told: nothing more goes.
        #expect(muted.handle(.photoTaken(at: 4.1)) == [])

        // Over its answer: the first words, not written down yet, are waited for.
        var over = makeTurn(tuning: VoiceTuning(endpointS: 0.8, autoSend: autoSend))
        _ = over.run(.start(at: 0), fin("Look at this", 1.0, 0...1), .submit(at: 1.1), draft("Show me the label. ", 3.0),
                     started(1, 3.2))
        #expect(photo(&over, .photoTaken(at: 6)) == [])
        _ = photo(&over, vol("Now you can read its number", 6.9, 5.8...6.8))
        let sent = [8.0, 8.8, 9.6].flatMap { photo(&over, tick($0)) }
        #expect(sent.filter { $0 == .send(text: "Now you can read its number") }.count == 1)

        // Bug (2026-12-31): Add, the shutter, then "Stop" not written down for good yet: it went as text with the photo.
        var added = makeTurn(tuning: VoiceTuning(endpointS: 0.8, autoSend: autoSend))
        _ = added.run(.start(at: 0), fin("Look at this", 1.0, 0...1), .submit(at: 1.1), draft("Show me the label. ", 3.0),
                      started(1, 3.2), .add(at: 4), .voiced(until: 5))
        #expect(photo(&added, .photoTaken(at: 5)) == [])
        let stopped = photo(&added, vol("Stop", 5.6, 5.1...5.5)) + [6.5, 7.5].flatMap { photo(&added, tick($0)) }
        #expect(stopped.contains(.stopReply))
        #expect(!stopped.contains { action in
            switch action {
            case .send(let text), .sendAddition(let text): !text.isEmpty
            default: false
            }
        })
        let alone = stopped + photo(&added, tick(9))
        #expect(alone.filter { $0 == .send(text: "") }.count == 1)       // the photo, by itself
    }

    /// Bug (2026-12-19): "Guardo il calendario." was said only when the tool call after it had been written, seconds
    /// later: the chunker waits for what follows a full stop to be sure of it.
    @Test func aFinishedSentenceIsSaidWithoutWaitingForWhatFollows() {
        var turn = VoiceTurn(tuning: VoiceTuning(), language: .it, instanceName: "Tundra",
                             chunker: { SpeechChunker(language: .it) })
        _ = turn.run(.start(at: 0), fin("Che impegni ho?", 1.0), tick(2.6))
        #expect(turn.handle(draft("Guardo il calendario.", 4.0)).allSatisfy { if case .speak = $0 { false } else { true } })
        #expect(turn.handle(tick(4.2)) == [])
        #expect(turn.handle(tick(4.45)).contains(.speak(id: 1, text: "Guardo il calendario.", isStatus: false)))
        #expect(turn.handle(tick(5.0)) == [])
        // The text that comes after it is said once, and a number is not cut at its point.
        #expect(turn.handle(draft(" Costa 3.", 5.1)).isEmpty)
        #expect(turn.handle(tick(6.0)).isEmpty)
        #expect(turn.handle(draft("5 euro. ", 6.1)).contains(.speak(id: 2, text: "Costa 3.5 euro.", isStatus: false)))
    }

    @Test(arguments: [60, 300, 600, 1200] as [TimeInterval])
    func silenceClosesTheConversationAtItsLimit(limit: TimeInterval) {
        let minutes = Int(limit / 60)
        for language in VoiceLanguage.allCases {
            var turn = makeTurn(language, tuning: VoiceTuning(idleS: limit))
            let expiry = 1 + limit
            _ = turn.run(.start(at: 0), tick(1))
            #expect(turn.handle(tick(expiry - 0.25)) == [])
            let english = minutes == 1 ? "a minute" : "\(minutes) minutes"
            let italian = minutes == 1 ? "un minuto" : "\(minutes) minuti"
            let notice = language == .en ? "I have not heard anything for \(english), so I am closing the conversation."
                                         : "Non sento niente da \(italian), quindi chiudo la conversazione."
            #expect(turn.handle(tick(expiry)) == [.speak(id: 1, text: notice, isStatus: true), .state(.speaking)])
            let afterNotice = expiry + 5
            _ = turn.run(started(1, expiry + 0.5), tick(expiry + 3), finished(1, afterNotice), tick(afterNotice))
            #expect(turn.handle(tick(afterNotice + 3.75)) == [])
            #expect(turn.handle(tick(afterNotice + 4)) == [.hangUp])
        }
    }

    @Test func wordsOrAReplyKeepTheConversationOpen() {
        var turn = makeTurn(.it, tuning: VoiceTuning())
        _ = turn.run(.start(at: 0), tick(1), tick(61.1), started(1, 61.5))
        _ = turn.run(fin("aspetta un attimo", 62.5), tick(64.1))          // said over it: a turn like any other
        #expect(turn.state == .thinking)
        #expect(!turn.handle(tick(200)).contains(.hangUp))                 // a long reply is not a silence
    }

    // MARK: What comes outside your turns (#686, #689)

    private func said(_ actions: [VoiceAction]) -> [String] {
        actions.compactMap { if case .speak(_, let text, false) = $0 { text } else { nil } }
    }

    /// Bug (#689): after an approval by tap nothing was said, since only the replies to your words were followed.
    @Test func aReplyStartedByACardIsSpoken() {
        var turn = makeTurn()
        _ = turn.run(.start(at: 0), .replyExpected(at: 1))
        #expect(said(turn.run(draft("It is in the cart.", 2), stepEnd(answer: true, 2.1), answer("It is in the cart.", 2.1),
                              end(nil, 2.2))) == ["It is in the cart."])
        #expect(said(turn.run(started(1, 2.3), finished(1, 3), tick(20), tick(40))) == [])
        #expect(turn.state == .listening)
    }

    /// Begun while you talk, it is not said over you nor lost: it comes once, after the answer to what you said.
    @Test(arguments: [false, true])
    func aCardsReplyBegunWhileYouTalkIsSaidOnceAfter(typedOnly: Bool) {
        var turn = makeTurn()
        _ = turn.run(.start(at: 0), vol("and now the", 1), .replyExpected(at: 1.1))
        if !typedOnly { #expect(said(turn.run(draft("It is in the cart.", 1.2), stepEnd(answer: true, 1.3))) == []) }
        #expect(said(turn.run(answer("It is in the cart.", 1.4), end(nil, 1.5), tick(1.6))) == [])
        #expect(turn.state == .userTalking)
        let sent = turn.run(fin("And now the weather?", 2), tick(3))
        #expect(sent.contains(.send(text: "And now the weather?")))
        #expect(said(sent) == [])
        #expect(said(turn.run(draft("Sunny.", 4, r2), stepEnd(answer: true, 4.1, r2), end(nil, 4.2, r2), tick(4.3))) == ["Sunny."])
        #expect(said(turn.run(started(1, 4.4), tick(4.5), finished(1, 5))) == [])
        #expect(said(turn.handle(tick(5.1))) == ["It is in the cart."])
        #expect(said(turn.run(started(2, 5.2), finished(2, 6), tick(7), tick(20))) == [])
        #expect(turn.state == .listening)
    }

    @Test func aResultIsSaidInTheNextSilenceAndOnlyOnce() {
        var turn = thinkingTurn()
        #expect(said(turn.run(.arrived(id: "m1", text: "The battery fits.", at: 3), tick(3.1))) == [])
        #expect(said(turn.run(draft("Sunny.", 4), end(nil, 4.1), tick(4.2))) == ["Sunny."])
        #expect(said(turn.run(started(1, 4.3), finished(1, 5), tick(5.1))) == ["The battery fits."])
        #expect(turn.state == .speaking)
        #expect(said(turn.run(.arrived(id: "m1", text: "The battery fits.", at: 5.2), started(2, 5.3), finished(2, 6),
                              tick(7))) == [])
        // A reply already followed here is not said again when the chat brings it too.
        #expect(said(turn.run(.arrived(id: r1, text: "Sunny.", at: 8), tick(9))) == [])
    }

    /// Idle, it starts by itself; two are two, so that you can talk between them.
    @Test func resultsAreSaidOneAtATimeAndYourVoiceComesFirst() {
        var turn = makeTurn()
        _ = turn.run(.start(at: 0), .arrived(id: "a", text: "First.", at: 1), .arrived(id: "b", text: "Second.", at: 1))
        #expect(said(turn.run(.voiced(until: 1.1), tick(1.2))) == [])        // a voice whose words are still to come
        #expect(said(turn.handle(tick(3))) == ["First."])
        #expect(said(turn.run(started(1, 3.1), finished(1, 4))) == [])
        _ = turn.handle(vol("wait a moment", 4.05))
        #expect(said(turn.handle(tick(4.1))) == [])
        #expect(turn.state == .userTalking)
    }

    /// A noise that never stops and brings no word does not silence a result for ever.
    @Test func aConstantNoiseDoesNotHoldAResultForEver() {
        var turn = makeTurn()
        _ = turn.run(.start(at: 0), .arrived(id: "a", text: "First.", at: 1))
        var at = 1.0, lines: [String] = []
        while at < 12, lines.isEmpty { at += 0.5; lines = said(turn.run(.voiced(until: at), tick(at))) }
        #expect(lines == ["First."])
        #expect(at > 5)
    }

    /// Talked over, a result stops like any speech, and no reply of the server is stopped for it.
    @Test func talkingOverAResultCutsItOnly() {
        var turn = makeTurn()
        _ = turn.run(.start(at: 0), .arrived(id: "a", text: "The first. The second.", at: 1), tick(2), started(1, 2.1))
        let cut = turn.run(vol("no wait please", 3, 2.5...3), fin("No wait please.", 3.4, 2.5...3.4), tick(6))
        #expect(cut.contains(.stopSpeaking))
        #expect(!cut.contains(.stopReply))
        #expect(cut.contains(.send(text: "No wait please.")))
    }

    /// #686: what was said is told once, so that it is not notified too; what End cut short, or nobody heard, is not.
    @Test func aResultIsToldAsSaidOnlyOnceHeard() {
        func told(_ actions: [VoiceAction]) -> [String] {
            actions.compactMap { if case .resultSaid(let id, _) = $0 { id } else { nil } }
        }
        var turn = makeTurn()
        #expect(told(turn.run(.start(at: 0), .arrived(id: "a", text: "The first. The second.", at: 1), tick(2),
                              started(1, 2.1), finished(1, 3), started(2, 3.1))) == [])
        #expect(told(turn.run(finished(2, 4), tick(5))) == ["a"])

        var cut = makeTurn()                    // you talk over it: you heard what it is about
        _ = cut.run(.start(at: 0), .arrived(id: "a", text: "The first. The second.", at: 1), tick(2), started(1, 2.1))
        #expect(told(cut.run(vol("no wait please", 3, 2.5...3), fin("No wait please.", 3.4, 2.5...3.4), tick(6))) == ["a"])

        var closed = makeTurn()                 // End in the middle of it
        _ = closed.run(.start(at: 0), .arrived(id: "a", text: "The first. The second.", at: 1), tick(2), started(1, 2.1))
        closed.beginClosing()
        #expect(told(closed.run(finished(1, 2.5), finished(2, 2.5), .end(at: 3))) == [])

        var lost = makeTurn()                   // the network fails while you talk: the server may notify it
        _ = lost.run(.start(at: 0), vol("so I was", 0.9, 0.5...0.9), .arrived(id: "a", text: "The first.", at: 1),
                     .withdrawn(ids: ["a"]), fin("So I was.", 1.4, 0.5...1.4))
        #expect(!lost.hasArrivals)
        _ = lost.run(.arrived(id: "a", text: "The first.", at: 2))
        #expect(lost.hasArrivals)               // the server still had it to say

        var empty = makeTurn()                  // nothing in it can be said
        #expect(told(empty.run(.start(at: 0), .arrived(id: "a", text: " ", at: 1), tick(2), tick(3))) == [])
    }

    /// The server may take longer than the silence limit to act on an answer: Talk does not close under it, and the
    /// silence is counted from its end.
    @Test func talkDoesNotCloseWhileACardsAnswerIsOnItsWay() {
        var turn = makeTurn(.it, tuning: VoiceTuning())
        _ = turn.run(.start(at: 0), tick(1), tick(59), .cardSending(true, at: 60))
        #expect(turn.run(tick(61.5), tick(130), tick(200)) == [])
        #expect(turn.run(.cardSending(false, at: 200), tick(200.1), tick(259)) == [])
        #expect(turn.handle(tick(260.2)).contains(.state(.speaking)))
    }

    /// Given as a result first, then followed as a stream: said once, and not lost when you are talking as it comes.
    @Test(arguments: [false, true], [false, true])
    func aResultWhoseStreamComesLaterIsSaidOnce(alreadySaid: Bool, talking: Bool) {
        var turn = makeTurn()
        _ = turn.handle(.start(at: 0))
        var lines: [String] = [], spoken = 0
        func play(_ actions: [VoiceAction], _ at: TimeInterval) {
            lines += said(actions)
            while spoken < lines.count {
                spoken += 1
                lines += said(turn.run(started(spoken, at), finished(spoken, at + 0.5)))
            }
        }
        if alreadySaid { play(turn.run(.arrived(id: r1, text: "It fits.", at: 1), tick(1.1)), 1.2) }
        if talking { play(turn.handle(vol("and the", 2)), 2) }
        if !alreadySaid { play(turn.handle(.arrived(id: r1, text: "It fits.", at: 2.05)), 2.05) }
        play(turn.run(draft("It fits.", 2.1), stepEnd(answer: true, 2.2), answer("It fits.", 2.2), end(nil, 2.3)), 2.3)
        if talking {
            #expect(lines == (alreadySaid ? ["It fits."] : []))
            play(turn.run(fin("And the weather?", 3), tick(5)), 5)
            play(turn.run(draft("Sunny.", 6, r2), stepEnd(answer: true, 6.1, r2), end(nil, 6.2, r2)), 6.3)
        }
        play(turn.handle(tick(9)), 9)
        play(turn.handle(tick(15)), 15)
        #expect(lines.filter { $0 == "It fits." }.count == 1)
        #expect(lines.count == (talking ? 2 : 1))
    }

    /// Bug (Grok review of #689): the chat brought the awaited answer before its stream, which was then ignored: the turn
    /// waited on, the answer stayed queued, and its goodbye was lost.
    @Test func theAwaitedAnswerGivenByTheChatFirstIsSaidByItsStream() {
        var turn = thinkingTurn()
        #expect(said(turn.run(.arrived(id: r1, text: "Goodbye.", at: 3), tick(3.1))) == [])
        var over = event(.end, r1)
        over.closesTalk = true
        let actions = turn.run(draft("Goodbye.", 4), stepEnd(answer: true, 4.1), .stream(over, at: 4.2), .streamClosed(message: nil, at: 4.3))
        #expect(said(actions) == ["Goodbye."])
        #expect(!actions.contains(.followNext))
        let after = turn.run(started(1, 4.4), finished(1, 5), tick(5.1), tick(7))
        #expect(said(after) == [])
        #expect(after.contains(.hangUp))
    }

    /// Its stream began while you talked and goes on after you sent: the result is said whole, not the end of the stream.
    @Test func aStreamPassedOverWhileYouTalkedStaysPassedOver() {
        var turn = makeTurn()
        _ = turn.run(.start(at: 0), vol("and the", 1), .arrived(id: r1, text: "It fits. Well.", at: 1.1), draft("It fits. ", 1.2))
        var lines = said(turn.run(fin("And the weather?", 2), tick(4)))
        lines += said(turn.run(draft("Well.", 4.1), stepEnd(answer: true, 4.2), end(nil, 4.3)))
        #expect(lines == [])
        lines += said(turn.run(draft("Sunny.", 5, r2), stepEnd(answer: true, 5.1, r2), end(nil, 5.2, r2)))
        lines += said(turn.run(started(1, 5.3), finished(1, 6), tick(6.1)))
        #expect(lines == ["Sunny.", "It fits. Well."] || lines == ["Sunny.", "It fits.", "Well."])
    }

    /// Stopped by you before it began, an answer the chat had already brought is not said after all.
    @Test func aStoppedAnswerIsNotSaidAsAResult() {
        var turn = thinkingTurn()
        _ = turn.run(.arrived(id: r1, text: "Sunny.", at: 3), .replyStopped(id: r1, at: 3.1))
        #expect(said(turn.run(.streamClosed(message: nil, at: 3.2), .streamClosed(message: nil, at: 3.3), .streamClosed(message: nil, at: 3.4),
                              .streamClosed(message: nil, at: 3.5), .streamClosed(message: nil, at: 3.6), tick(5), tick(9))) == [])
    }

    /// Queued first, then taken by its stream, which could not be said over a voice: still said, whole, afterwards.
    @Test func aQueuedResultHeldBackInItsStreamIsNotLost() {
        var turn = makeTurn()
        _ = turn.run(.start(at: 0), .replyExpected(at: 1), .voiced(until: 1.9), .arrived(id: r1, text: "It fits.", at: 2))
        #expect(said(turn.run(draft("It fits.", 2.1), stepEnd(answer: true, 2.2), answer("It fits.", 2.2), end(nil, 2.3),
                              tick(2.4))) == [])
        #expect(said(turn.run(tick(12), tick(21))) == ["It fits."])
    }

    /// Brought by the chat with nothing expected, then streamed, while a voice has no words yet: not said over it.
    @Test func aResultsStreamDoesNotStartOverAVoice() {
        var turn = makeTurn()
        _ = turn.run(.start(at: 0), .voiced(until: 2), .arrived(id: r1, text: "Done.", at: 2.05))
        #expect(said(turn.run(draft("Done.", 2.1), stepEnd(answer: true, 2.2), end(nil, 2.3), tick(2.4))) == [])
        #expect(said(turn.run(tick(12), tick(21))) == ["Done."])
    }

    /// The awaited answer came by the chat, and its stream ended before a word of it: the chat's text is said, once.
    @Test(arguments: [.streamClosed(message: "No connection", at: 3.2), .streamClosed(message: nil, at: 3.2),
                      .stream(event(.end, r1, failure: "error: example"), at: 3.2)] as [VoiceInput])
    func theAwaitedAnswerIsSaidWhenItsStreamBreaks(over: VoiceInput) {
        var turn = thinkingTurn()
        _ = turn.run(.arrived(id: r1, text: "Sunny.", at: 3), .stream(event(.status, r1), at: 3.1), over)
        #expect(said(turn.run(tick(4), started(1, 4.1), finished(1, 5), tick(6), tick(12))) == ["Sunny."])
    }

    /// The first letters of a card's reply came, then a voice: nothing had been said yet, so it waits too.
    @Test func aCardsReplyBegunInWritingWaitsForAVoice() {
        var turn = makeTurn()
        _ = turn.run(.start(at: 0), .replyExpected(at: 1))
        #expect(said(turn.run(draft("It", 1.5), .voiced(until: 2), draft(" fits.", 2.1), tick(2.6), stepEnd(answer: true, 2.7),
                              answer("It fits.", 2.7), end(nil, 2.8), tick(2.9))) == [])
        #expect(said(turn.run(tick(12), tick(21))) == ["It fits."])
    }

    /// A turn that failed before its reply began left the next reply to be dropped: a card's was, in silence.
    @Test func aCardsReplyIsSaidAfterATurnThatFailed() {
        var turn = thinkingTurn()
        _ = turn.run(.streamClosed(message: "No connection", at: 3), .replyExpected(at: 5))
        #expect(said(turn.run(draft("Done.", 6), stepEnd(answer: true, 6.1), end(nil, 6.2))) == ["Done."])
    }

    /// The same the other way round: the card first, then a turn that fails, or that you stop before its reply begins.
    @Test(arguments: [false, true])
    func aCardsReplyIsSaidAfterALaterTurnThatCameToNothing(stopped: Bool) {
        var turn = makeTurn()
        _ = turn.run(.start(at: 0), .replyExpected(at: 0.5), vol("what is the", 1), fin("What is the weather?", 1.5), tick(2.5))
        #expect(turn.state == .thinking)
        if stopped {
            #expect(turn.run(fin("Stop.", 3), tick(4.5)).contains(.stopReply))
            _ = turn.handle(.replyStopped(id: r1, at: 4.6))
        } else {
            _ = turn.handle(.streamClosed(message: "No connection", at: 3))
        }
        #expect(said(turn.run(draft("Done.", 9, r2), stepEnd(answer: true, 9.1, r2), end(nil, 9.2, r2))) == ["Done."])
    }

    /// The reply to your words begins while a card's answer is on its way, or its reply still to come: Talk waits for both.
    @Test(arguments: [false, true])
    func yourOwnReplyDoesNotEndTheWaitForACard(sent: Bool) {
        var turn = thinkingTurn()
        _ = turn.handle(.cardSending(true, at: 3))
        if sent { _ = turn.run(.cardSending(false, at: 3.1), .replyExpected(at: 3.1)) }
        var over = event(.end, r1)
        over.closesTalk = true
        _ = turn.run(draft("Sunny.", 4), stepEnd(answer: true, 4.1), .stream(over, at: 4.2), started(1, 4.3), finished(1, 5))
        #expect(!turn.run(tick(5.1), tick(8), tick(20), tick(32)).contains(.hangUp))
        if !sent { _ = turn.run(.cardSending(false, at: 32.1), .replyExpected(at: 32.1)) }
        #expect(said(turn.run(draft("Done.", 32.5, r2), stepEnd(answer: true, 32.6, r2), end(nil, 32.7, r2))) == ["Done."])
    }

    /// Two cards: what ends the wait for one leaves the other's.
    @Test func twoCardsAreWaitedForEachOnItsOwn() {
        var turn = makeTurn(tuning: VoiceTuning(idleS: 10))
        _ = turn.run(.start(at: 0), .replyExpected(at: 1), .cardSending(true, at: 2))
        _ = turn.run(draft("One.", 3), stepEnd(answer: true, 3.1), end(nil, 3.2), started(1, 3.3), finished(1, 4))
        #expect(turn.run(tick(5), tick(20), tick(40)) == [])                  // the second is still being acted on
        _ = turn.run(.replyExpected(at: 41), .replyExpected(at: 41), .cardSending(false, at: 41.1))
        _ = turn.run(draft("Two.", 42, r2), stepEnd(answer: true, 42.1, r2), end(nil, 42.2, r2), started(2, 42.3), finished(2, 43))
        #expect(turn.run(tick(44), tick(56), tick(70)) == [])                 // and a third reply still to begin
        #expect(turn.run(tick(72), tick(83)).contains(.state(.speaking)))
    }

    /// A voice was heard and its words are still to come: a card's reply that begins then is said after, not over it.
    @Test(arguments: [false, true])
    func aCardsReplyDoesNotStartOverAVoiceWithNoWordsYet(typedOnly: Bool) {
        var turn = makeTurn()
        _ = turn.run(.start(at: 0), .replyExpected(at: 1), .voiced(until: 2))
        if !typedOnly { #expect(said(turn.run(draft("Done.", 2.1), stepEnd(answer: true, 2.2))) == []) }
        #expect(said(turn.run(answer("Done.", 2.2), end(nil, 2.3), tick(2.4))) == [])
        #expect(said(turn.run(tick(12), tick(21))) == ["Done."])
    }

    /// The word that a card's answer is over can be lost: the microphone does not stay on for ever.
    @Test func aCardsAnswerThatNeverEndsHoldsTalkForAFewMinutesOnly() {
        var turn = makeTurn(tuning: VoiceTuning())
        _ = turn.run(.start(at: 0), .cardSending(true, at: 10))
        #expect(turn.run(tick(11), tick(300)) == [])
        #expect(turn.run(tick(311), tick(370)) == [])
        #expect(turn.handle(tick(371.5)).contains(.state(.speaking)))
    }

    /// Approved on another device just before the limit: Talk waits for the reply, and not for ever when none comes.
    @Test(arguments: [false, true])
    func talkWaitsForTheReplyToACard(closing: Bool) {
        var turn = makeTurn(tuning: VoiceTuning())
        _ = turn.run(.start(at: 0), tick(1))
        if closing { _ = turn.run(tick(61), started(1, 61.1), finished(1, 63), tick(63.1)) } else { _ = turn.handle(tick(60)) }
        let at: TimeInterval = closing ? 64 : 60.5
        #expect(turn.run(.replyExpected(at: at), tick(at + 1), tick(at + 10), tick(at + 29)) == [])
        var answered = turn
        #expect(said(answered.run(draft("Done.", at + 29.1), stepEnd(answer: true, at + 29.2), end(nil, at + 29.3))) == ["Done."])
        #expect(turn.run(tick(at + 31), tick(at + 90)) == [])
        #expect(turn.handle(tick(at + 92)).contains(.state(.speaking)))
    }

    /// With no silence limit only the goodbye closes Talk: a result, or a card's answer that ends, does not take it back.
    @Test(arguments: ["result", "sent", "reply"])
    func aGoodbyeStandsAfterWhatYouDidNotAskFor(what: String) {
        var turn = goodbyeTurn()
        _ = turn.handle(.idleLimit(0, at: 5))
        switch what {
        case "result": _ = turn.run(.arrived(id: "m", text: "It fits.", at: 6), finished(1, 9), tick(9.1), started(2, 9.2), finished(2, 10))
        case "sent": _ = turn.run(.cardSending(false, at: 6), finished(1, 9))
        default: _ = turn.run(.replyExpected(at: 6), finished(1, 9), draft("Done.", 9.1, r2), stepEnd(answer: true, 9.2, r2),
                              end(nil, 9.3, r2), started(2, 9.4), finished(2, 10))
        }
        #expect(turn.state == .listening)
        #expect(turn.run(tick(10.1), tick(11), tick(12), tick(18)).contains(.hangUp))
    }

    /// #686: told as said before Talk closes, or it would be notified too.
    @Test func aResultAfterTheGoodbyeIsToldAsSaidBeforeTalkCloses() {
        var turn = goodbyeTurn()
        let actions = turn.run(.arrived(id: "m", text: "It fits.", at: 6), finished(1, 9), tick(9.1), started(2, 9.2),
                               finished(2, 10), tick(10.1), tick(11), tick(12), tick(18))
        let told = actions.firstIndex { if case .resultSaid("m", _) = $0 { true } else { false } }
        let closed = actions.firstIndex(of: .hangUp)
        #expect(told != nil && closed != nil && told! < closed!)
    }

    @Test func speechBeforeTheLimitKeepsTalkOpenAndPlaybackStartsAFreshInterval() {
        var turn = makeTurn(tuning: VoiceTuning())
        _ = turn.run(.start(at: 0), tick(1), tick(60.5), fin("Keep going", 60.75))
        #expect(turn.handle(tick(61)) == [])
        #expect(turn.handle(tick(62.5)).contains(.send(text: "Keep going")))
        #expect(!turn.handle(tick(200)).contains(.hangUp))
        _ = turn.run(draft("Here is the answer.", 201), started(1, 202), stepEnd(answer: true, 203), end(nil, 204))
        #expect(turn.state == .speaking)
        #expect(turn.handle(tick(300)) == [])
        _ = turn.run(finished(1, 301), tick(302))
        #expect(turn.state == .listening)
        #expect(turn.handle(tick(361.75)) == [])
        #expect(turn.handle(tick(362)).contains(.state(.speaking)))
    }

    @Test func neverKeepsListeningUntilEnd() {
        var turn = makeTurn(tuning: VoiceTuning(idleS: 0))
        _ = turn.handle(.start(at: 0))
        for second in 0...1500 {
            #expect(turn.handle(tick(TimeInterval(second))) == [])
        }
        #expect(turn.state == .listening)
        #expect(turn.handle(.end(at: 1501)).last == .state(.ended))
    }

    @Test func changingTheSilenceLimitStartsAFreshInterval() {
        var turn = makeTurn(tuning: VoiceTuning(idleS: 300))
        _ = turn.run(.start(at: 0), tick(1), tick(299), .idleLimit(60, at: 300), tick(300))
        #expect(turn.handle(tick(359.75)) == [])
        #expect(turn.handle(tick(360)).contains(.state(.speaking)))
    }

    /// Shortened too: choosing a limit while the close is being announced is a sign of life.
    @Test func shorteningTheSilenceLimitCancelsTheClose() {
        var turn = makeTurn(tuning: VoiceTuning(idleS: 300))
        _ = turn.run(.start(at: 0), tick(1), tick(301), started(1, 302), .idleLimit(60, at: 303), finished(1, 304), tick(305))
        #expect(turn.handle(tick(310)) == [])
        #expect(turn.handle(tick(364.75)) == [])
        #expect(turn.handle(tick(365)).contains(.state(.speaking)))
    }

    @Test(arguments: [300, 0] as [TimeInterval])
    func raisingOrDisablingTheSilenceLimitCancelsTheClose(limit: TimeInterval) {
        var turn = makeTurn(tuning: VoiceTuning())
        _ = turn.run(.start(at: 0), tick(1), tick(61), started(1, 62))
        #expect(turn.state == .speaking)
        _ = turn.run(.idleLimit(limit, at: 63), finished(1, 64), tick(65))
        #expect(turn.state == .listening)
        #expect(turn.handle(tick(69)) == [])
        #expect(turn.handle(tick(364.75)) == [])
        #expect(turn.handle(tick(365)).contains(.state(.speaking)) == (limit > 0))
    }

    // MARK: The end of the conversation (#663, #664)

    /// Bug (#663): End pressed right after the last word left it in the message box, and nothing answered it.
    @Test func endSendsWhatYouJustSaidOnce() {
        var turn = makeTurn(.it)
        _ = turn.run(.start(at: 0), vol("mandala domani", 1.0, 0...1))
        let actions = turn.endTurn(at: 1.1, sending: true)
        #expect(actions.filter { $0 == .send(text: "mandala domani") }.count == 1)
        #expect(turn.endTurn(at: 1.2, sending: true) == [])
        #expect(turn.takeUnsentText() == "")
        #expect(turn.handle(.end(at: 1.3)).last == .state(.ended))
    }

    @Test func endLeavesWordsForTheMessageBoxWhereOnlySendSends() {
        var turn = makeTurn(.it, tuning: VoiceTuning(autoSend: false))
        _ = turn.run(.start(at: 0), fin("mandala domani", 1.0, 0...1))
        #expect(turn.endTurn(at: 1.1, sending: false) == [])
        #expect(turn.takeUnsentText() == "mandala domani")
    }

    /// Bug (Codex review of #663): the transcriber writes the last words down after End. Taken for an interruption, they
    /// stopped the reply under way.
    @Test(arguments: [false, true])
    func wordsWrittenDownAfterEndDoNotStopTheReply(sending: Bool) {
        for var turn in [thinkingTurn(), speakingTurn()] {
            turn.beginClosing()
            let actions = turn.handle(fin("and bring the red folder", 5)) + turn.endTurn(at: 5.1, sending: sending)
            #expect(!actions.contains(.stopReply))
            #expect(actions.contains(.sendAddition(text: "and bring the red folder")) == sending)
            #expect(turn.takeUnsentText() == (sending ? "" : "and bring the red folder"))
        }
        var stop = speakingTurn()
        stop.beginClosing()
        #expect((stop.handle(fin("Stop.", 5)) + stop.endTurn(at: 5.1, sending: true)).contains(.stopReply))
        // The transcriber may end a sentence after its first word: "stop" was then not all of it.
        var more = speakingTurn()
        more.beginClosing()
        let actions = more.run(fin("Stop", 5), fin("the timer in the kitchen", 5.1)) + more.endTurn(at: 5.2, sending: true)
        #expect(!actions.contains(.stopReply) && actions.contains(.sendAddition(text: "Stop the timer in the kitchen")))
    }

    /// Bug (Codex review of #663): End breaks the speech off, and that dropped the words still in doubt over it, or took
    /// those after a sentence for an interruption of the reply.
    @Test(arguments: [2.0, 4.4])
    func theSpeechBreakingOffAtEndNeitherDropsYourWordsNorStopsTheReply(from: Double) {
        var turn = speakingTurn()
        turn.beginClosing()
        let actions = turn.run(vol("bring the red folder", 4.9, from + 0.1...4.8), finished(1, 5),
                               fin("bring the red folder", 5.1, from + 0.1...4.8)) + turn.endTurn(at: 5.2, sending: true)
        #expect(!actions.contains(.stopReply))
        #expect(actions.filter { $0 == .sendAddition(text: "bring the red folder") }.count == 1, "\(actions)")

        var word = speakingTurn()
        word.beginClosing()
        #expect((word.run(finished(1, 5), fin("aspetta", 5.1, 4.4...4.9)) + word.endTurn(at: 5.2, sending: true))
            .contains(.sendAddition(text: "aspetta")))
    }

    /// End is no "stop": a reply being thought of or read goes on at the server.
    @Test func endNeverStopsTheReply() {
        var thinking = thinkingTurn()
        #expect(thinking.endTurn(at: 3, sending: true) == [])
        #expect(!thinking.handle(.end(at: 3)).contains(.stopReply))

        var speaking = speakingTurn()
        #expect(speaking.endTurn(at: 5, sending: true) == [])
        #expect(!speaking.handle(.end(at: 5)).contains(.stopReply))

        // A word over the speech, not settled when End is pressed: it goes to that reply, which is not cut short.
        var unsure = speakingTurn()
        #expect(unsure.handle(vol("grazie", 4.6)).contains(.holdSpeaking(true)))
        let actions = unsure.endTurn(at: 4.7, sending: true)
        #expect(actions.contains(.sendAddition(text: "grazie")))
        #expect(!actions.contains(.stopReply))

        var cough = speakingTurn()
        _ = cough.handle(vol("ehm", 4.6))
        #expect(!cough.endTurn(at: 4.7, sending: true).contains { if case .sendAddition = $0 { true } else { false } })
    }

    @Test func stopSaidJustBeforeEndStillStops() {
        var turn = speakingTurn()
        _ = turn.handle(vol("stop", 4.6))
        let actions = turn.endTurn(at: 4.7, sending: true)
        #expect(actions.contains(.stopReply))
        #expect(!actions.contains { if case .send = $0 { true } else { false } })
    }

    /// "A long reply." being read, from 3.5 on.
    private func speakingTurn() -> VoiceTurn {
        var turn = thinkingTurn()
        let actions = turn.run(draft("A long reply.", 3), started(1, 3.5))
        precondition(actions.contains(.state(.speaking)), "\(actions)")
        return turn
    }

    /// One reply read to its end, which said goodbye.
    private func goodbyeTurn(closes: Bool? = true, failure: String? = nil) -> VoiceTurn {
        var turn = speakingTurn()
        var over = event(.end, r1, failure: failure)
        over.closesTalk = closes
        _ = turn.run(stepEnd(answer: true, 4.6), .stream(over, at: 4.7))
        return turn
    }

    @Test(arguments: [60, 0] as [TimeInterval])
    func aGoodbyeClosesTheConversationOnceItWasHeard(limit: TimeInterval) {
        var turn = goodbyeTurn()
        _ = turn.handle(.idleLimit(limit, at: 5))
        #expect(!turn.handle(tick(8)).contains(.hangUp))              // still being said
        #expect(turn.handle(finished(1, 9)).contains(.state(.listening)))
        #expect(turn.isGoodbye)
        #expect(turn.handle(tick(9.1)) == [])
        #expect(turn.handle(tick(10.5)) == [])
        #expect(turn.handle(tick(10.7)) == [.hangUp])
        #expect(turn.handle(tick(10.8)) == [])                        // once
    }

    @Test(arguments: [nil, false] as [Bool?])
    func anyOtherReplyLeavesItOpen(closes: Bool?) {
        var turn = goodbyeTurn(closes: closes)
        _ = turn.run(finished(1, 9), tick(9.1))
        #expect(!turn.isGoodbye)
        #expect(turn.handle(tick(20)) == [])
    }

    @Test func aGoodbyeThatFailedLeavesItOpen() {
        var turn = goodbyeTurn(failure: "error: example")
        _ = turn.run(finished(1, 9), tick(9.1))
        #expect(turn.handle(tick(20)) == [])
    }

    @Test func talkingOverTheGoodbyeOrRightAfterItKeepsTheConversationOpen() {
        var over = goodbyeTurn()
        #expect(over.handle(fin("wait one more thing", 6)).contains(.state(.userTalking)))
        #expect(over.handle(tick(7.5)).contains(.send(text: "wait one more thing")))
        #expect(!over.handle(tick(30)).contains(.hangUp))

        // The voice is heard before its words are written down.
        var after = goodbyeTurn()
        _ = after.run(finished(1, 9), tick(9.1), .voiced(until: 9.9), tick(10.0))
        #expect(after.handle(tick(10.7)) == [])
        #expect(after.handle(vol("aspetta", 10.9, 9.5...10.8)).contains(.state(.userTalking)))
        #expect(after.handle(tick(13)).contains(.send(text: "aspetta")))
        #expect(!after.handle(tick(30)).contains(.hangUp))
    }

    /// Bug (Grok review of #664): one word said over the end of the goodbye and written down after it was dropped as a
    /// piece of the speech, and the conversation closed on you. One in Italian may be written down seconds later.
    @Test func oneLateWordKeepsTheConversationOpen() {
        var over = goodbyeTurn()
        _ = over.run(finished(1, 9), tick(9.1))
        #expect(over.handle(fin("aspetta", 10, 8.5...8.9)).contains(.state(.userTalking)))
        #expect(!over.handle(tick(30)).contains(.hangUp))

        var late = goodbyeTurn()
        _ = late.run(finished(1, 9), tick(9.1), .voiced(until: 9.9))
        #expect(late.handle(tick(13)) == [])
        #expect(late.handle(fin("aspetta", 13.5, 9.4...9.8)).contains(.state(.userTalking)))
    }

    @Test func aNoiseAfterTheGoodbyeDoesNotHoldTheMicrophone() {
        var once = goodbyeTurn()
        _ = once.run(finished(1, 9), tick(9.1), .voiced(until: 9.8))
        #expect(once.handle(tick(14.2)) == [])
        #expect(once.handle(tick(14.4)) == [.hangUp])

        var always = goodbyeTurn()
        _ = always.run(finished(1, 9), tick(9.1))
        var closedAt: TimeInterval?
        for tenth in 92...200 where closedAt == nil {
            let at = Double(tenth) / 10
            if always.run(.voiced(until: at), tick(at)).contains(.hangUp) { closedAt = at }
        }
        #expect(closedAt.map { abs($0 - 17.1) < 0.15 } == true)

        // A cough over it: the goodbye goes on, and then closes.
        var cough = goodbyeTurn()
        #expect(cough.handle(vol("ehm", 6)).contains(.holdSpeaking(true)))
        #expect(cough.handle(tick(6.8)).contains(.holdSpeaking(false)))
        _ = cough.run(finished(1, 9), tick(9.1))
        #expect(cough.handle(tick(10.7)) == [.hangUp])
    }

    /// Bug guarded: a turn cut off at "…e poi" while you look for the next word.
    @Test func aSentenceLeftHangingWaitsLonger() {
        var turn = makeTurn(.it, tuning: VoiceTuning())
        _ = turn.run(.start(at: 0), vol("Chiama Marco e poi", 1.4, 0...1.4), .voiced(until: 1.3))
        #expect(turn.handle(tick(3.7)) == [])
        #expect(turn.handle(tick(3.85)).first == .send(text: "Chiama Marco e poi"))
    }

    /// Bug guarded: sent from its volatile result, a turn whose late final corrects a word ("nove", then "9") was heard
    /// as new speech: the reply just started was stopped and the same sentence went again.
    @Test func aLateFinalThatCorrectsATurnAlreadySentIsNotNewSpeech() {
        var turn = makeTurn(.it)
        _ = turn.run(.start(at: 0), vol("chiama Marco alle nove", 1.0, 0...2))
        #expect(turn.handle(tick(2.9)).first == .send(text: "chiama Marco alle nove"))
        #expect(turn.handle(vol("Chiama Marco alle 9", 3.0, 0...3)) == [])
        #expect(turn.handle(fin("Chiama Marco alle 9.", 4.0, 0...4)) == [])
        #expect(turn.state == .thinking)
        // Speech after that audio is yours again, however much it sounds like it.
        #expect(turn.handle(fin("Chiama Marco.", 6.0, 5...6)).contains(.showTranscript("Chiama Marco.")))
    }

    /// Bugs (review, 2026-12-10): a final that corrected the sent turn's last word into two ("Giampaolo", "Gian Paolo")
    /// left a word that stopped the reply; one that corrected it before the turn went started the wait again.
    @Test func aFinalsOwnWordTimesTellACorrectionFromNewSpeech() {
        func words(_ pieces: (String, ClosedRange<TimeInterval>)...) -> [TranscriptEvent.Word] {
            pieces.map { .init(text: $0.0, said: $0.1) }
        }
        var turn = makeTurn(.it)
        _ = turn.run(.start(at: 0), vol("Avvisa Giampaolo", 2.0, 0...2), tick(3.9))
        #expect(turn.state == .thinking)
        #expect(turn.handle(.transcript(TranscriptEvent(
            text: "Avvisa Gian Paolo.", isFinal: true, at: 5, audio: 0...4.5,
            words: words(("Avvisa", 0.2...0.8), (" Gian", 0.8...1.1), (" Paolo.", 1.1...1.6))))) == [])
        #expect(turn.state == .thinking)

        var slow = makeTurn(.it, tuning: VoiceTuning(endpointS: 3))
        _ = slow.run(.start(at: 0), vol("alle nove", 1.0, 0...1))
        _ = slow.handle(.transcript(TranscriptEvent(text: "Alle 9.", isFinal: true, at: 3.4, audio: 0...3.4,
                                                    words: words(("Alle", 0.2...0.5), (" 9.", 0.5...0.9)))))
        #expect(slow.handle(tick(4.8)) == [])
        #expect(slow.handle(tick(5.0)).first == .send(text: "Alle 9."))
    }

    /// Bug (review, 2026-12-10): words said again after a mute, or after the sent ones, were taken for the late result
    /// of the sent ones: a "basta" did not stop the reply.
    @Test func theSameWordsSaidAgainAreHeard() {
        for muted in [false, true] {
            var turn = makeTurn(.it)
            _ = turn.run(.start(at: 0), vol("basta", 1.0, 0...1), tick(2.9), draft("Va bene, allora ti racconto.", 3.0), started(1, 3.1))
            #expect(turn.state == .speaking)
            if muted { _ = turn.run(.mute(true, at: 3.2), .mute(false, at: 3.4)) }
            #expect(turn.handle(fin("Basta.", 6.0, 5...6)).contains(.stopReply))
        }
    }

    /// Words said after the turn went, in a result that still carries the turn's own: only they are new.
    @Test func wordsAddedToTheSameResultAfterTheTurnWentAreATurnOfTheirOwn() {
        var turn = makeTurn(.it)
        _ = turn.run(.start(at: 0), vol("Chiama Marco alle nove", 1.0, 0...2), tick(2.9))
        #expect(turn.handle(vol("Chiama Marco alle nove anzi", 3.0, 0...4)).contains(.showTranscript("anzi")))
        #expect(turn.handle(vol("Chiama Marco alle nove, anzi alle dieci", 3.5, 0...5)) == [.showTranscript("anzi alle dieci")])
        #expect(turn.handle(tick(5.4)).first == .send(text: "anzi alle dieci"))
        #expect(turn.handle(fin("Chiama Marco alle nove, anzi alle dieci.", 6.0, 0...6)) == [])
    }

    /// Bug (M2 end-to-end): a stale volatile was sent after a wait, then the transcriber's late final with the
    /// missing words was taken as new speech and sent whole — the same sentence twice.
    @Test func aLateFinalThatExtendsATurnAlreadySentCountsOnlyItsNewWords() {
        var turn = makeTurn()
        _ = turn.run(.start(at: 0), vol("wait what about the lantern by the", 1.0), tick(1.9))
        #expect(turn.handle(tick(3.9)) == [.send(text: "wait what about the lantern by the"), .showTranscript(""),
                                           .state(.thinking)])
        // One word more while it is still silently thinking: the turn was cut off, and its last word talks over the
        // reply (which stops) and goes as a turn of its own, right after the first part.
        #expect(turn.handle(fin("Wait, what about the lantern by the door?", 4.0)) == [
            .stopSpeaking, .stopReply, .state(.userTalking), .showTranscript("door?")])
        #expect(turn.handle(tick(5.5)) == [.send(text: "door?"), .showTranscript(""), .state(.thinking)])

        var again = makeTurn()
        _ = again.run(.start(at: 0), vol("wait what about the lantern", 1.0), tick(1.9), tick(3.5))
        let late = again.handle(fin("Wait, what about the lantern and the gate by the door?", 4.0))
        #expect(late.contains(.showTranscript("and the gate by the door?")))
        let sent = again.run(tick(4.9)).compactMap { if case .send(let t) = $0 { t } else { nil } }
        #expect(sent == ["and the gate by the door?"])
    }

    @Test func blankResultsAreNotSpeechAndDoNotHoldTheEndOfTurn() {
        var turn = makeTurn()
        _ = turn.handle(.start(at: 0))
        #expect(turn.handle(vol("", 1.0)) == [])
        #expect(turn.state == .listening)
        #expect(turn.handle(fin("What time is it?", 1.5)) == [.state(.userTalking),
                                                               .showTranscript("What time is it?")])
        #expect(turn.handle(vol("", 2.0)) == [])        // the volatile starting again empty is not a newer result
        #expect(turn.handle(tick(2.4)) == [.send(text: "What time is it?"), .showTranscript(""),
                                           .state(.thinking)])
    }

    @Test func aTurnTheTranscriberTakesBackIsDroppedWithoutSending() {
        var turn = makeTurn()
        _ = turn.handle(.start(at: 0))
        #expect(turn.handle(vol("um", 1.0)) == [.state(.userTalking), .showTranscript("um")])
        #expect(turn.handle(vol("", 1.2)) == [.showTranscript("")])
        #expect(turn.handle(tick(3.3)) == [])
        #expect(turn.handle(tick(3.5)) == [.state(.listening)])
    }

    /// Bug (in the car, 2026-12-02): 0.8 s after the last final result cut a turn off while you paused to think.
    @Test func theDefaultEndOfTurnWaitLetsYouPauseToThink() {
        #expect(VoiceTuning().endpointS >= 1.5)
        var turn = makeTurn(tuning: VoiceTuning())
        _ = turn.run(.start(at: 0), fin("Tell me about", 1.0))
        #expect(turn.handle(tick(2.2)) == [])                     // a 1.2 s pause: still your turn
        #expect(turn.handle(fin("the weather in Rome.", 2.3)) == [.showTranscript("Tell me about the weather in Rome.")])
        #expect(turn.handle(tick(3.7)) == [])
        #expect(turn.handle(tick(3.8)) == [.send(text: "Tell me about the weather in Rome."), .showTranscript(""),
                                           .state(.thinking)])
    }

    // MARK: Send (without sending on a pause)

    @Test func withoutAutoSendAPauseNeverSendsAndSendSendsWhatWasSaidVolatileIncluded() {
        var turn = makeTurn(tuning: VoiceTuning(endpointS: 0.8, autoSend: false))
        #expect(!turn.autoSend)
        _ = turn.run(.start(at: 0), fin("Tell me about", 1.0), tick(10), vol("the weather", 10.5), tick(30))
        #expect(turn.state == .userTalking)
        #expect(turn.handle(.submit(at: 31)) == [.send(text: "Tell me about the weather"), .showTranscript(""),
                                                 .state(.thinking)])
        // The transcriber's own final for the volatile sent comes late: not heard twice.
        #expect(turn.handle(fin("the weather.", 31.2)) == [])
        #expect(turn.state == .thinking)
    }

    /// Bug (Codex review): without autoSend a noise while it spoke was kept, so two of them seconds apart made two words
    /// and stopped the reply, or rode along in your next turn. It is still dropped at its pause.
    @Test func withoutAutoSendANoiseWhileItSpeaksIsStillDroppedAtItsPause() {
        var turn = thinkingTurn()
        _ = turn.run(.autoSend(false, at: 2.6), draft("It is sunny in Milan.", 3.0), started(1, 3.1))
        #expect(turn.handle(fin("ehm", 3.5)) == [.holdSpeaking(true)])
        #expect(turn.handle(tick(4.5)) == [.holdSpeaking(false)])   // dropped, not sent
        #expect(turn.handle(fin("mmh", 6.0)) == [.holdSpeaking(true)])
        #expect(turn.state == .speaking)
        _ = turn.run(tick(7.0), answer("It is sunny in Milan.", 7.1), end(nil, 7.2), finished(1, 7.3))
        #expect(turn.state == .listening)
        _ = turn.handle(fin("Thanks.", 8.0))
        #expect(turn.handle(.submit(at: 8.5)) == [.send(text: "Thanks."), .showTranscript(""), .state(.thinking)])
    }

    @Test(arguments: [false, true])
    func oneWordAtSpeechEndIsKeptOnlyIfItExtendsPastSpeech(overlaps: Bool) {
        var turn = thinkingTurn()
        _ = turn.run(draft("It is sunny.", 3.0), started(1, 3.1), answer("It is sunny.", 3.2), end(nil, 3.3))
        _ = turn.handle(vol("Tomorrow.", 4.1, 3.8...(overlaps ? 4.2 : 3.9)))
        _ = turn.handle(finished(1, 4.0))
        #expect(turn.handle(tick(8)).contains(.send(text: "Tomorrow.")) == overlaps)
        if !overlaps {
            _ = turn.handle(fin("Tomorrow.", 8.1, 3.8...3.9))
            #expect(!turn.handle(tick(12)).contains(.send(text: "Tomorrow.")))
        }
    }

    @Test(arguments: [false, true], [false, true])
    func overlappingEchoIsDroppedEvenWhenTheFinalArrivesLate(late: Bool, replyEnded: Bool) {
        var turn = thinkingTurn()
        _ = turn.run(draft("It is sunny.", 3.0), started(1, 3.1), answer("It is sunny.", 3.2))
        if replyEnded { _ = turn.handle(end(nil, 3.3)) }
        if late { #expect(!turn.handle(finished(1, 4.0)).contains(.stopReply)) }
        #expect(!turn.handle(fin("Sunny!", 4.1, 3.8...4.2)).contains(.stopReply))
        if !late { #expect(!turn.handle(finished(1, 4.0)).contains(.stopReply)) }
        #expect(turn.state != .userTalking)
        if !replyEnded { _ = turn.handle(end(nil, 4.3)) }
        #expect(turn.state == .listening)
        #expect(!turn.handle(tick(6)).contains(.send(text: "Sunny!")))
        _ = turn.handle(fin("Sunny!", 6.1, 6.0...6.1))
        #expect(turn.handle(tick(8)).contains(.send(text: "Sunny!")))
    }

    @Test func aVolatileEchoCanEndInTheMiddleOfAWord() {
        var turn = thinkingTurn(.it)
        _ = turn.run(draft("Aggiunto pane morbido alla lista Spesa.", 3.0), started(1, 3.1))
        #expect(turn.handle(vol("pane mor", 4.3, 3.7...4.3)) == [])
        #expect(turn.state == .speaking)
        #expect(turn.handle(vol("pane morbido", 4.6, 3.7...4.6)) == [])
        #expect(turn.state == .speaking)
    }

    @Test(arguments: ["no aspetta", "pane morbido no aspetta"])
    func yourWordsStillStopItAtOnce(text: String) {
        var turn = thinkingTurn(.it)
        _ = turn.run(draft("Aggiunto pane morbido alla lista Spesa.", 3.0), started(1, 3.1))
        #expect(turn.handle(vol(text, 4.8, 3.7...4.8)) == [
            .stopSpeaking, .stopReply, .state(.userTalking), .showTranscript("no aspetta")])
    }

    @Test func sendWithNothingSaidDoesNothing() {
        var turn = makeTurn(tuning: VoiceTuning(endpointS: 0.8, autoSend: false))
        _ = turn.handle(.start(at: 0))
        #expect(turn.handle(.submit(at: 1)) == [])
        #expect(turn.state == .listening)
    }

    @Test func sendWorksWithAutoSendTooWithoutWaitingForThePause() {
        var turn = makeTurn()
        _ = turn.run(.start(at: 0), fin("What time is it?", 1.0))
        #expect(turn.handle(.submit(at: 1.1)) == [.send(text: "What time is it?"), .showTranscript(""),
                                                  .state(.thinking)])
        #expect(turn.handle(tick(3)) == [])                        // sent once
    }

    @Test func autoSendTurnedOnMidTurnSendsAtTheNextTickOnceThePauseIsLongEnough() {
        var turn = makeTurn(tuning: VoiceTuning(endpointS: 0.8, autoSend: false))
        _ = turn.run(.start(at: 0), fin("What time is it?", 1.0), tick(5))
        #expect(turn.state == .userTalking)
        #expect(turn.handle(.autoSend(true, at: 5.1)) == [])
        #expect(turn.handle(tick(5.2)) == [.send(text: "What time is it?"), .showTranscript(""), .state(.thinking)])
        _ = turn.handle(.autoSend(false, at: 6))
        #expect(!turn.autoSend)
    }

    @Test func sendWhileItSpeaksTalksOverItWhateverTheLength() {
        var turn = thinkingTurn()
        _ = turn.run(draft("It is sunny in Milan.", 3.0))
        #expect(turn.handle(started(1, 3.5)) == [.state(.speaking), .latency(1.0)])
        #expect(turn.handle(vol("Rome", 3.8)) == [.holdSpeaking(true)])      // one word while it speaks: not yet
        #expect(turn.handle(.submit(at: 4.0)) == [.stopSpeaking, .holdSpeaking(false), .stopReply, .state(.userTalking),
                                                  .send(text: "Rome"), .state(.thinking)])   // it was never shown
    }

    // MARK: Talking over a reply

    @Test func oneWordWhileItThinksInSilenceTalksOverItTwoWhileItSpeaks() {
        var thinking = thinkingTurn()
        #expect(thinking.handle(vol("tomorrow", 3.0)) == [.stopSpeaking, .stopReply, .state(.userTalking),
                                                          .showTranscript("tomorrow")])
        var speaking = thinkingTurn()
        _ = speaking.run(draft("It is sunny.", 3.0), started(1, 3.1))
        #expect(speaking.handle(vol("tomorrow", 3.3)) == [.holdSpeaking(true)])
        #expect(speaking.handle(vol("tomorrow please", 3.4)) == [.stopSpeaking, .holdSpeaking(false), .stopReply, .state(.userTalking),
                                                                 .showTranscript("tomorrow please")])
    }

    /// Bug: a reply stopped before any of it was heard was spoken anyway when the stream followed for your next turn
    /// replayed it (the next send cleared what marked it unseen). The stop names it, and it stays unspoken.
    @Test func aStoppedReplyNamedByTheServerIsNeverSpokenEvenAfterYourNextTurn() {
        var turn = thinkingTurn()
        #expect(turn.handle(vol("hold on", 3.0)) == [.stopSpeaking, .stopReply, .state(.userTalking),
                                                     .showTranscript("hold on")])
        #expect(turn.handle(.replyStopped(id: r1, at: 3.1)) == [])
        _ = turn.run(fin("Hold on, use Rome.", 3.3), tick(4.2))
        #expect(turn.state == .thinking)
        #expect(turn.run(draft("It is sunny in Milan.", 4.5), answer("It is sunny in Milan.", 4.6),
                         end("stopped by you", 4.7)) == [])
        #expect(turn.handle(.streamClosed(message: nil, at: 4.8)) == [.followNext])
        #expect(turn.handle(draft("Rome is cloudy.", 5.0, r2)) == [
            .speak(id: 1, text: "Rome is cloudy.", isStatus: false)])
    }

    @Test func aStopNamedForTheReplyBeingFollowedDropsTheRestOfIt() {
        var turn = thinkingTurn()
        _ = turn.handle(toolStart("read_file", 3.0))
        #expect(turn.handle(.replyStopped(id: r1, at: 3.2)) == [.workingSound(false)])
        #expect(turn.handle(draft("It is sunny.", 3.3)) == [])
    }

    // MARK: Adding to the reply under way

    /// Asked for 2026-12-10: in the car, say more while it answers without stopping it.
    @Test func addHoldsTheSpeechSendsYourWordsToTheReplyAndGoesOn() {
        var turn = thinkingTurn()
        _ = turn.run(draft("It is sunny in Milan. ", 3.0), started(1, 3.1))
        #expect(turn.handle(.add(at: 4.0)) == [.holdSpeaking(true), .state(.userTalking)])
        #expect(turn.handle(vol("and Rome", 4.5)) == [.showTranscript("and Rome")])
        // The reply goes on meanwhile: its words wait, none is dropped.
        #expect(turn.handle(draft("It is cold in Turin.", 4.6)) == [
            .speak(id: 2, text: "It is cold in Turin.", isStatus: false)])
        #expect(turn.handle(fin("And Rome too?", 5.0)) == [.showTranscript("And Rome too?")])
        #expect(turn.handle(tick(5.9)) == [.sendAddition(text: "And Rome too?"), .showTranscript(""),
                                           .holdSpeaking(false), .state(.speaking)])
        // The rest of the reply, and its end, are the same reply's.
        #expect(turn.run(finished(1, 6.5), started(2, 6.6)) == [])
        #expect(turn.handle(draft("Rome is warm.", 6.7)) == [.speak(id: 3, text: "Rome is warm.", isStatus: false)])
        _ = turn.run(end(nil, 7.0), finished(2, 7.5))
        #expect(turn.state == .speaking)
        #expect(turn.handle(finished(3, 8.0)) == [.state(.listening)])
    }

    @Test func wordsThatBeginWithAddAreAddedAndTheirFirstPieceDoesNotStopTheReply() {
        for (language, first, all) in [(VoiceLanguage.it, "Aggi", "Aggiungi che parto alle nove."),
                                       (.en, "ad", "Add that I leave at nine.")] {
            var turn = thinkingTurn(language)                       // silent: one word over it would stop it
            #expect(turn.handle(vol(first, 3.0)) == [])
            #expect(turn.handle(fin(all, 3.5)) == [.holdSpeaking(true), .state(.userTalking), .showTranscript(all)])
            #expect(turn.handle(tick(4.4)) == [.sendAddition(text: all), .showTranscript(""), .holdSpeaking(false),
                                               .state(.thinking)])
        }
        var turn = thinkingTurn(.it)
        #expect(turn.handle(fin("Anzi no, domani.", 3.0)).contains(.stopReply))       // any other words still stop it
    }

    @Test func addWithNothingSaidIsGivenUpAndTheSpeechGoesOn() {
        var turn = thinkingTurn()
        _ = turn.run(draft("It is sunny in Milan. ", 3.0), started(1, 3.1), .add(at: 4.0))
        #expect(turn.handle(tick(6.3)) == [])
        #expect(turn.handle(tick(6.5)) == [.holdSpeaking(false), .state(.speaking)])
        #expect(turn.handle(finished(1, 7.0)) == [])                // the reply itself still runs
    }

    @Test func stopMuteAndEndWhileAddingNeverLeaveTheSpeechHeld() {
        for input in [fin("Stop.", 4.5), .mute(true, at: 4.5), .end(at: 4.5)] {
            var turn = thinkingTurn()
            _ = turn.run(draft("It is sunny in Milan. ", 3.0), started(1, 3.1), .add(at: 4.0))
            #expect(turn.handle(input).contains(.holdSpeaking(false)), "\(input)")
        }
    }

    /// Only its last words are still being spoken: what you add is a turn of its own, answered after them.
    @Test func addAfterTheReplyEndedIsANewTurnAndDoesNotCutTheSpeech() {
        var turn = thinkingTurn()
        _ = turn.run(draft("It is sunny in Milan. ", 3.0), started(1, 3.1), end(nil, 3.2), .add(at: 4.0),
                     fin("And Rome?", 4.5))
        #expect(turn.handle(tick(5.4)) == [.send(text: "And Rome?"), .showTranscript(""), .holdSpeaking(false),
                                           .state(.speaking)])
        #expect(turn.handle(draft("Rome is warm.", 6.0, r2)) == [.speak(id: 2, text: "Rome is warm.", isStatus: false)])
    }

    @Test func anAdditionThatDidNotArriveIsSaidAndTheReplyGoesOn() {
        var turn = thinkingTurn(.it)
        _ = turn.run(draft("A Milano c'è il sole. ", 3.0), started(1, 3.1), .add(at: 4.0), fin("E Roma?", 4.5), tick(5.4))
        #expect(turn.handle(.additionFailed(message: "offline", at: 5.6)) == [
            .showStatus("offline"), .speak(id: 2, text: "Non sono riuscito ad aggiungerlo.", isStatus: true)])
        #expect(turn.handle(draft("A Torino piove.", 5.8)) == [.speak(id: 3, text: "A Torino piove.", isStatus: false)])
    }

    /// Bug (review, 2026-12-10): the transcriber's late final had more words than the addition sent: they stopped the
    /// reply the addition had joined.
    @Test func theRestOfAnAdditionInALateFinalIsAddedToo() {
        var turn = thinkingTurn()
        _ = turn.run(vol("add that the lantern is", 3.0, 2...3), tick(4.9))
        #expect(turn.handle(vol("Add that the lantern is by the door", 5.0, 2...5)) == [
            .holdSpeaking(true), .state(.userTalking), .showTranscript("by the door")])
        #expect(turn.handle(tick(6.9)).first == .sendAddition(text: "by the door"))
        // Speech after that audio stops it, as ever.
        #expect(turn.handle(fin("Wait, forget it.", 9.0, 8...9)).contains(.stopReply))
    }

    /// Bug (review, 2026-12-10): the reply had ended before it read the addition, and talking over it then left the one
    /// starting to answer it running.
    @Test func talkingOverAfterAnAdditionAlsoStopsTheReplyThatAnswersIt() {
        var turn = thinkingTurn()
        _ = turn.run(draft("It is sunny in Milan. ", 3.0), started(1, 3.1), .add(at: 4.0), fin("And Rome?", 4.5),
                     tick(5.4), end(nil, 5.5))
        #expect(turn.handle(fin("No wait, forget Rome.", 6.0)).contains(.stopReply))
    }

    @Test func oneFinalWordThatOnlyLooksLikeAddStillTalksOverASilentReply() {
        var turn = thinkingTurn()
        #expect(turn.handle(fin("Ad.", 3.0)).contains(.stopReply))
    }

    @Test func addWhileItListensDoesNothing() {
        var turn = makeTurn()
        _ = turn.handle(.start(at: 0))
        #expect(turn.handle(.add(at: 1)) == [])
    }

    // MARK: Stop words

    @Test func stopSaidAloneWhileThinkingStopsTheReplyWithoutSendingAndItsRestIsNotSpoken() {
        var turn = thinkingTurn()
        #expect(turn.handle(status("model", "thinking", 2.8)) == [])
        #expect(turn.handle(toolStart("read_file", 3.0)) == [.workingSound(true)])
        #expect(turn.handle(fin("Stop.", 4.0)) == [.stopSpeaking, .stopReply, .workingSound(false),
                                                   .state(.listening)])
        #expect(turn.handle(tick(6.0)) == [])
        #expect(turn.handle(draft("It is sunny.", 4.2)) == [])
        #expect(turn.handle(end("stopped by you", 4.5)) == [])
        #expect(turn.handle(.streamClosed(message: nil, at: 4.6)) == [])
        #expect(turn.state == .listening)
    }

    @Test func stopWordsAreCaseAndPunctuationInsensitiveInBothLanguages() {
        for (language, said) in [(VoiceLanguage.en, "Stop!"), (.en, "STOP IT."), (.en, "stop, it"),
                                 (.it, "Basta!"), (.it, "fermati"), (.it, "stop")] {
            var turn = thinkingTurn(language)
            _ = turn.handle(status("model", "thinking", 2.8))
            #expect(turn.handle(fin(said, 3.0)) == [.stopSpeaking, .stopReply, .state(.listening)], "\(said)")
        }
        // Not said alone: an ordinary barge-in, which stops the reply too and is sent as a turn of its own.
        var turn = thinkingTurn()
        #expect(turn.handle(fin("Stop talking about Milan.", 3.0)) == [
            .stopSpeaking, .stopReply, .state(.userTalking), .showTranscript("Stop talking about Milan.")])
        #expect(turn.handle(tick(4.0)) == [.send(text: "Stop talking about Milan."), .showTranscript(""),
                                           .state(.thinking)])
    }

    @Test func stopSaidWhileListeningIsSentAsOrdinaryText() {
        var turn = makeTurn()
        _ = turn.handle(.start(at: 0))
        #expect(turn.handle(fin("Stop.", 1.0)) == [.state(.userTalking), .showTranscript("Stop.")])
        #expect(turn.handle(tick(2.0)) == [.send(text: "Stop."), .showTranscript(""), .state(.thinking)])
    }

    @Test func stopWhileSpeakingStopsTheSpeechAndTheReply() {
        var turn = thinkingTurn()
        #expect(turn.handle(draft("It is sunny in Milan. It will rain tomorrow.", 3.0)) == [
            .speak(id: 1, text: "It is sunny in Milan.", isStatus: false),
            .speak(id: 2, text: "It will rain tomorrow.", isStatus: false)])
        #expect(turn.handle(started(1, 3.5)) == [.state(.speaking), .latency(1.0)])
        #expect(turn.handle(fin("basta", 3.8)) == [.stopSpeaking, .stopReply, .state(.listening)])
        #expect(turn.run(finished(1, 3.8), finished(2, 3.8), started(2, 3.9)) == [])
        #expect(turn.state == .listening)
    }

    @Test("CarPlay spoke en-US instead of the instance's en-GB voice (2026-12-02). Spoken Stop defers the voice notice")
    func spokenStopDefersTheVoiceNotice() throws {
        var turn = thinkingTurn()
        let notice = "I'm using Daniel in the car."
        _ = turn.run(draft("It is sunny.", 3.0), started(1, 3.1))
        try #require(turn.state == .speaking)
        #expect(turn.handle(.announceVoiceSubstitution(notice)) == [])

        #expect(turn.handle(fin("Stop", 3.2)) == [.stopSpeaking, .stopReply, .state(.listening)])
        #expect(turn.state == .listening)
        #expect(turn.run(finished(1, 3.3), end("stopped by you", 3.4)) == [])

        _ = turn.run(draft("It will rain tomorrow.", 4.0, r2), started(2, 4.1), end(nil, 4.2, r2))
        #expect(turn.handle(finished(2, 4.3)) == [.speak(id: 3, text: notice, isStatus: true)])
        #expect(turn.handle(finished(3, 4.4)) == [.state(.listening)])
    }

    @Test func stopAfterTheReplyEndedOnlyStopsTheSpeechStillQueued() {
        var turn = thinkingTurn()
        _ = turn.run(draft("It is sunny in Milan. It will rain tomorrow.", 3.0), stepEnd(answer: true, 3.1),
                     answer("It is sunny in Milan. It will rain tomorrow.", 3.2), end(nil, 3.3))
        #expect(turn.handle(started(1, 3.5)) == [.state(.speaking), .latency(1.0)])
        #expect(turn.handle(fin("Stop.", 4.0)) == [.stopSpeaking, .state(.listening)])
    }

    @Test func aStopBeforeTheReplysFirstEventDropsThatReplyWhenItShowsUp() {
        var turn = thinkingTurn()
        #expect(turn.handle(fin("Stop.", 3.0)) == [.stopSpeaking, .stopReply, .state(.listening)])
        #expect(turn.run(status(waitingPhase, nil, 3.1), draft("It is sunny.", 3.2), answer("It is sunny.", 3.3),
                         end("stopped by you", 3.4)) == [])
        #expect(turn.state == .listening)
    }

    @Test func theCloseOfAStoppedReplyDoesNotEndTheNextTurnsWait() {
        var turn = thinkingTurn()
        _ = turn.handle(status("model", "thinking", 2.8))
        #expect(turn.handle(fin("Stop.", 3.0)) == [.stopSpeaking, .stopReply, .state(.listening)])
        #expect(turn.handle(fin("What about Rome?", 4.0)) == [.state(.userTalking),
                                                               .showTranscript("What about Rome?")])
        #expect(turn.handle(tick(5.0)) == [.send(text: "What about Rome?"), .showTranscript(""),
                                           .state(.thinking)])
        #expect(turn.handle(end("stopped by you", 5.1)) == [])
        // The stream showed the stopped reply: the next one answers this turn.
        #expect(turn.handle(.streamClosed(message: nil, at: 5.2)) == [.followNext])
        #expect(turn.state == .thinking)
        #expect(turn.handle(draft("Rome is cloudy.", 6.0, r2)) == [
            .speak(id: 1, text: "Rome is cloudy.", isStatus: false)])
        #expect(turn.handle(started(1, 6.5)) == [.state(.speaking), .latency(1.5)])
    }

    // MARK: Barge-in

    @Test func bargeInWhileSpeakingStopsSpeechAtOnceAndTheInterruptedStepIsNotResumed() {
        var turn = thinkingTurn()
        #expect(turn.handle(draft("It is sunny in Milan. It will", 3.0)) == [
            .speak(id: 1, text: "It is sunny in Milan.", isStatus: false)])
        #expect(turn.handle(started(1, 3.5)) == [.state(.speaking), .latency(1.0)])
        // Talking over it stops the speech and the reply itself (in the car it carried on, 2026-12-02).
        #expect(turn.handle(vol("wait", 4.0)) == [.stopSpeaking, .stopReply, .state(.userTalking), .showTranscript("wait")])
        #expect(turn.handle(vol("wait actually", 4.2)) == [.showTranscript("wait actually")])
        #expect(turn.handle(finished(1, 4.2)) == [])
        // Nothing more of the stopped reply is spoken, before or after your turn.
        #expect(turn.handle(draft(" rain tomorrow. And the day after.", 4.4)) == [])
        #expect(turn.handle(fin("Wait, actually make it Rome.", 4.6)) == [
            .showTranscript("Wait, actually make it Rome.")])
        #expect(turn.handle(tick(5.5)) == [.send(text: "Wait, actually make it Rome."), .showTranscript(""),
                                           .state(.thinking)])
        #expect(turn.run(draft(" Also windy.", 5.6), stepEnd(answer: false, 5.7), toolStart("web_search", 5.8),
                         end("stopped by you", 5.9)) == [])
        // The new reply answers your turn, from a fresh chunker (no fragment of the stopped one).
        #expect(turn.handle(draft("In Rome it is cloudy.", 6.2, r2)) == [
            .speak(id: 2, text: "In Rome it is cloudy.", isStatus: false)])
        #expect(turn.handle(started(2, 6.5)) == [.state(.speaking), .latency(1.0)])
    }

    @Test func bargeInWhileThinkingStopsAndShowsYouTalking() {
        var turn = thinkingTurn()
        #expect(turn.handle(vol("hold on", 3.0)) == [.stopSpeaking, .stopReply, .state(.userTalking),
                                                     .showTranscript("hold on")])
        #expect(turn.handle(fin("Hold on, use Rome.", 3.3)) == [.showTranscript("Hold on, use Rome.")])
        #expect(turn.handle(tick(4.2)) == [.send(text: "Hold on, use Rome."), .showTranscript(""),
                                           .state(.thinking)])
    }

    @Test func bargeInWhileItsLastSentencesAreSpokenAfterTheReplyEnded() {
        var turn = thinkingTurn()
        _ = turn.run(answer("One. Two.", 3.0), end(nil, 3.1))
        #expect(turn.handle(started(1, 3.5)) == [.state(.speaking), .latency(1.0)])
        #expect(turn.handle(vol("wait a second", 4.0)) == [.stopSpeaking, .state(.userTalking),
                                                           .showTranscript("wait a second")])
        #expect(turn.handle(fin("Wait a second.", 4.2)) == [.showTranscript("Wait a second.")])
        #expect(turn.handle(tick(5.1)) == [.send(text: "Wait a second."), .showTranscript(""), .state(.thinking)])
    }

    @Test func noisesWhileItSpeaksAreNeverSentAsATurn() {
        var turn = thinkingTurn()
        _ = turn.run(draft("It is sunny in Milan.", 3.0), stepEnd(answer: true, 3.1))
        #expect(turn.handle(started(1, 3.5)) == [.state(.speaking), .latency(1.0)])
        #expect(turn.handle(fin("ehm", 3.8)) == [.holdSpeaking(true)])
        #expect(turn.handle(tick(4.8)) == [.holdSpeaking(false)])     // over: dropped, not sent
        #expect(turn.handle(vol("mma", 5.0)) == [.holdSpeaking(true)])
        #expect(turn.handle(tick(7.5)) == [.holdSpeaking(false)])
        #expect(turn.state == .speaking)
        #expect(turn.run(answer("It is sunny in Milan.", 7.6), end(nil, 7.7)) == [])
        #expect(turn.handle(finished(1, 8.0)) == [.state(.listening)])
    }

    @Test func wordsSaidAsItFinishedSpeakingBecomeYourNextTurn() {
        var turn = thinkingTurn()
        _ = turn.run(answer("Sunny.", 3.0), end(nil, 3.1))
        #expect(turn.handle(started(1, 3.5)) == [.state(.speaking), .latency(1.0)])
        #expect(turn.handle(vol("and", 3.8)) == [.holdSpeaking(true)])
        #expect(turn.handle(finished(1, 4.0)) == [.holdSpeaking(false), .state(.listening)])
        #expect(turn.handle(vol("and tomorrow", 4.2)) == [.state(.userTalking), .showTranscript("and tomorrow")])
        #expect(turn.handle(fin("and tomorrow?", 4.4)) == [.showTranscript("and tomorrow?")])
        #expect(turn.handle(tick(5.3)) == [.send(text: "and tomorrow?"), .showTranscript(""), .state(.thinking)])
    }

    // MARK: The stream

    @Test(arguments: ["[voice]", "[voce]", "[done]", "[fatto]", "[note]", "[nota]", "**[VoIcE]**", "[FaTtO]"])
    func deliveryTagsAreHiddenAcrossEveryDraftSplit_451(tag: String) {
        let text = tag + " \nFirst words stay."
        for split in 0...text.count {
            var turn = thinkingTurn()
            let first = turn.handle(draft(String(text.prefix(split)), 3.0))
            if split <= tag.count { #expect(first.isEmpty) }
            let second = turn.handle(draft(String(text.dropFirst(split)), 3.1))
            #expect(first + second == [.speak(id: 1, text: "First words stay.", isStatus: false)], "split \(split)")
            #expect(turn.handle(stepEnd(answer: true, 3.2)) == [])
        }
        var turn = thinkingTurn()
        var actions: [VoiceAction] = []
        for character in text { actions += turn.handle(draft(String(character), 3.0)) }
        #expect(actions == [.speak(id: 1, text: "First words stay.", isStatus: false)])
    }

    @Test func eachStepAndNewReplyCanStartWithADeliveryTag_451() {
        var turn = thinkingTurn()
        #expect(turn.run(draft("[vo", 3.0), draft("ce] Let me look", 3.1), stepEnd(answer: false, 3.2)) == [
            .speak(id: 1, text: "Let me look", isStatus: false)])
        #expect(turn.run(draft("**[done]**", 4.0), draft("Here it is.", 4.1), stepEnd(answer: true, 4.2),
                         answer("[done] Here it is.", 4.3), end(nil, 4.4)) == [
            .speak(id: 2, text: "Here it is.", isStatus: false)])
        #expect(turn.handle(draft("[no", 4.5, r2)) == [])
        #expect(turn.handle(draft("te] And more.", 4.6, r2)) == [.speak(id: 3, text: "And more.", isStatus: false)])

        var fresh = thinkingTurn()
        #expect(fresh.run(draft("[voi", 3.0), draft("[done] Here it is.", 3.1, r2)) == [
            .speak(id: 1, text: "Here it is.", isStatus: false)])
    }

    @Test func deliveryPrefixKeepsLinksOrdinaryWordsAndLaterTags_451() {
        var turn = thinkingTurn()
        #expect(turn.run(draft("[voice]", 3.0), tick(3.5)) == [])
        #expect(turn.handle(draft("(https://example/path) works.", 3.6)) == [
            .speak(id: 1, text: "[voice](https://example/path) works.", isStatus: false)])
        #expect(turn.run(stepEnd(answer: false, 3.7), draft("Voice control works.", 3.8)) == [
            .speak(id: 2, text: "Voice control works.", isStatus: false)])
        #expect(turn.run(stepEnd(answer: false, 3.9), draft("[voi", 4.0), draft("cemail] x.", 4.1)) == [
            .speak(id: 3, text: "[voicemail] x.", isStatus: false)])
        #expect(turn.handle(draft("Use a [voice] later.", 4.2)) == [
            .speak(id: 4, text: "Use a [voice] later.", isStatus: false)])
    }

    @Test func unresolvedDeliveryPrefixIsLiteralAtStepOrReplyEnd_451() {
        var turn = thinkingTurn()
        #expect(turn.run(draft("[voi", 3.0), tick(3.5), stepEnd(answer: false, 3.6)) == [
            .speak(id: 1, text: "[voi", isStatus: false)])
        #expect(turn.run(draft("[no", 4.0), end(nil, 4.1)) == [
            .speak(id: 2, text: "[no", isStatus: false)])
    }

    @Test func interruptedDeliveryPrefixIsDropped_451() {
        var turn = thinkingTurn()
        #expect(turn.handle(draft("[voi", 3.0)) == [])
        #expect(turn.handle(vol("hold on", 3.1)).contains(.stopReply))
        #expect(turn.run(draft("ce] Old reply.", 3.2), stepEnd(answer: true, 3.3), end(nil, 3.4)) == [])
        _ = turn.run(fin("Hold on.", 3.5), .submit(at: 4.5))
        #expect(turn.handle(draft("[done] New reply.", 4.6, r2)) == [
            .speak(id: 1, text: "New reply.", isStatus: false)])
    }

    @Test func bareDeliveryTagReturnsToListening_451() {
        for stepEnds in [true, false] {
            var turn = thinkingTurn()
            #expect(turn.run(draft("[done]", 3.0), tick(3.5)) == [])
            if stepEnds { #expect(turn.handle(stepEnd(answer: true, 3.6)) == []) }
            #expect(turn.run(answer("[done]", 3.7), end(nil, 3.8)) == [.state(.listening)])
            #expect(turn.state == .listening)
        }
    }

    @Test func answerWithoutDraftsHidesDeliveryTag_451() {
        var turn = thinkingTurn()
        #expect(turn.handle(answer("**[NoTa]** First words stay. And more", 3.0)) == [
            .speak(id: 1, text: "First words stay.", isStatus: false),
            .speak(id: 2, text: "And more", isStatus: false)])
        var empty = thinkingTurn()
        #expect(empty.run(answer("[done]", 3.0), end(nil, 3.1)) == [.state(.listening)])
    }

    @Test func deliveryPrefixDoesNotDelayARestingSentenceOrRestartAfterIt_451() {
        var turn = VoiceTurn(tuning: testTuning, language: .en, instanceName: "Tundra",
                             chunker: { SpeechChunker(language: .en) })
        _ = turn.handle(.start(at: 0))
        #expect(turn.run(draft("[voice]", 1), tick(1.5)) == [.state(.thinking)])
        #expect(turn.handle(draft(" First words stay.", 2)) == [])
        #expect(turn.handle(tick(2.5)) == [.speak(id: 1, text: "First words stay.", isStatus: false)])
        #expect(turn.run(draft("[note] is a later tag.", 3), stepEnd(answer: true, 3.1)) == [
            .speak(id: 2, text: "note is a later tag.", isStatus: false)])
    }

    @Test func heardSourcesExcludeDeliveryTags_451() {
        var turn = VoiceTurn(tuning: testTuning, language: .en, instanceName: "Tundra",
                             chunker: { SpeechChunker(language: .en) })
        _ = turn.run(.start(at: 0), draft("[voice] Let me look.", 1), stepEnd(answer: false, 1.1),
                     started(1, 2), finished(1, 3), draft("**[FATTO]** First **words** stay. And more.", 4),
                     stepEnd(answer: true, 4.1))
        #expect(turn.takeCutAtEnd(position: SpeechPosition(id: 3, fraction: nil)) == [
            HeardReply(reply: r1, why: .end, before: "Let me look.", heard: "First **words** stay.", cut: " And more.")])
    }

    @Test func draftsAreSpokenSentenceBySentenceAndTheReplyEndsAfterTheLastQueuedUtterance() {
        var turn = thinkingTurn()
        #expect(turn.handle(draft("It is sun", 3.0)) == [])
        #expect(turn.handle(draft("ny in Milan. Tomor", 3.1)) == [
            .speak(id: 1, text: "It is sunny in Milan.", isStatus: false)])
        #expect(turn.handle(started(1, 3.5)) == [.state(.speaking), .latency(1.0)])
        #expect(turn.handle(draft("row it will rain.", 3.6)) == [
            .speak(id: 2, text: "Tomorrow it will rain.", isStatus: false)])
        #expect(turn.handle(stepEnd(answer: true, 3.7)) == [])
        #expect(turn.handle(answer("It is sunny in Milan. Tomorrow it will rain.", 3.8)) == [])  // not twice
        #expect(turn.handle(end(nil, 3.9)) == [])               // two utterances still to speak
        #expect(turn.handle(finished(1, 4.0)) == [])
        #expect(turn.handle(started(2, 4.0)) == [])             // latency once per reply
        #expect(turn.handle(finished(2, 5.0)) == [.state(.listening)])
    }

    @Test func narrationIsSpokenAtItsStepEndAndTheWorkingSoundStopsWhenAnswerTextArrives() {
        var turn = thinkingTurn()
        #expect(turn.handle(draft("Let me look", 3.0)) == [])
        #expect(turn.handle(stepEnd(answer: false, 3.1)) == [
            .speak(id: 1, text: "Let me look", isStatus: false)])
        #expect(turn.handle(toolStart("read_file", 3.2)) == [.workingSound(true)])
        #expect(turn.handle(toolEnd("read_file", 4.0)) == [])
        #expect(turn.handle(draft("The file says yes.", 4.1)) == [
            .workingSound(false), .speak(id: 2, text: "The file says yes.", isStatus: false)])
    }

    @Test func aReplyWithNoDraftsIsSpokenFromItsAnswer() {
        var turn = thinkingTurn()
        #expect(turn.handle(answer("Done. The note is saved", 3.0)) == [
            .speak(id: 1, text: "Done.", isStatus: false), .speak(id: 2, text: "The note is saved", isStatus: false)])
        #expect(turn.handle(end(nil, 3.1)) == [])
        #expect(turn.handle(started(1, 3.5)) == [.state(.speaking), .latency(1.0)])
        #expect(turn.run(finished(1, 4.0), started(2, 4.0)) == [])
        #expect(turn.handle(finished(2, 5.0)) == [.state(.listening)])
    }

    @Test func anEmptyAnswerEndsTheReplyAtOnce() {
        var turn = thinkingTurn()
        #expect(turn.handle(answer("", 3.0)) == [])
        #expect(turn.handle(end(nil, 3.1)) == [.state(.listening)])
    }

    @Test func aFailedReplyShowsItsNoteButStoppedByYouDoesNot() {
        var turn = thinkingTurn()
        #expect(turn.handle(draft("It is sun", 3.0)) == [])
        // The fragment of a failed step is not spoken.
        #expect(turn.handle(end("error: the model timed out", 3.1)) == [
            .showStatus("error: the model timed out"), .state(.listening)])

        var other = thinkingTurn()
        #expect(other.handle(end("stopped by you", 3.0)) == [.state(.listening)])
    }

    @Test func aNormalEndWithoutAStepEndStillSpeaksWhatIsOpen() {
        var turn = thinkingTurn()
        #expect(turn.handle(draft("It is sunny", 3.0)) == [])
        #expect(turn.handle(end(nil, 3.1)) == [.speak(id: 1, text: "It is sunny", isStatus: false)])
        #expect(turn.state == .thinking)
    }

    @Test func aNewReplyIdResetsPerReplyState() {
        // Its drafts flag: the new reply has no drafts, so its answer is spoken.
        var turn = thinkingTurn()
        #expect(turn.handle(draft("Let me check", 3.0)) == [])
        #expect(turn.handle(answer("Here it is.", 3.5, r2)) == [
            .speak(id: 1, text: "Here it is.", isStatus: false)])
        // A late event of the old reply is ignored.
        #expect(turn.handle(draft(" the weather.", 3.6)) == [])

        // Its chunker: no fragment of the old reply's open sentence.
        var fresh = thinkingTurn()
        #expect(fresh.handle(draft("Let me check", 3.0)) == [])
        #expect(fresh.handle(draft("Rome is cloudy.", 3.5, r2)) == [
            .speak(id: 1, text: "Rome is cloudy.", isStatus: false)])

        // Its tools: the old reply's working sound stops.
        var tools = thinkingTurn()
        #expect(tools.handle(toolStart("read_file", 3.0)) == [.workingSound(true)])
        #expect(tools.handle(status("model", "thinking", 3.5, r2)) == [.workingSound(false)])
        #expect(tools.handle(tick(4.5)) == [])                 // no grace carried over from the old reply's tool
    }

    @Test func aNewReplyWhileListeningIsFollowedWithoutASecondLatency() {
        var turn = thinkingTurn()
        _ = turn.run(answer("Yes.", 3.0), end(nil, 3.1))
        #expect(turn.handle(started(1, 3.5)) == [.state(.speaking), .latency(1.0)])
        #expect(turn.handle(finished(1, 4.0)) == [.state(.listening)])
        #expect(turn.handle(draft("I also checked tomorrow.", 6.0, r2)) == [
            .state(.thinking), .speak(id: 2, text: "I also checked tomorrow.", isStatus: false)])
        #expect(turn.handle(started(2, 6.2)) == [.state(.speaking)])
    }

    // MARK: Working sound

    @Test func theWorkingSoundRunsFromToolStartAndBackToBackToolsLeaveNoGap() {
        var turn = thinkingTurn()
        var log: [VoiceAction] = []
        func step(_ input: VoiceInput, _ expected: [VoiceAction], sourceLocation: SourceLocation = #_sourceLocation) {
            let actions = turn.handle(input)
            log += actions
            #expect(actions == expected, sourceLocation: sourceLocation)
        }
        step(stepEnd(answer: false, 2.9), [])
        step(toolStart("read_file", 3.0), [.workingSound(true)])
        step(tick(3.5), [])
        step(toolEnd("read_file", 4.5), [])
        step(tick(4.7), [])
        step(toolStart("web_search", 4.8), [])       // still on: no gap, no second on
        step(tick(5.5), [])
        step(toolEnd("web_search", 6.3), [])
        step(tick(6.8), [])                          // within the grace
        step(tick(7.0), [.workingSound(false)])
        #expect(workingAlternates(log))
    }

    /// A wait for a cycle is heard as the soft waiting sound, at once, never as the working hum (tools only).
    @Test func theWaitingSoundNotTheWorkingSoundPlaysWhileTheReplyWaitsForACycle() {
        var turn = thinkingTurn()
        #expect(turn.handle(status(waitingPhase, nil, 2.8)) == [.waitingSound(true)])
        #expect(turn.handle(status("model", "thinking", 4.0)) == [])          // still silent: it goes on
        #expect(turn.handle(status("queue", "pausing a cycle", 4.2)) == [])
        #expect(turn.handle(toolStart("read_file", 4.5)) == [.workingSound(true), .waitingSound(false)])
        #expect(turn.handle(toolEnd("read_file", 5.0)) == [])
        #expect(turn.handle(tick(5.7)) == [.workingSound(false)])
        #expect(turn.handle(tick(8.1)) == [.waitingSound(true)])              // fillerS after the tool
    }

    @Test func aWaitAfterTheReplyStartedSpeakingIsHeardToo() {
        var turn = thinkingTurn()
        _ = turn.run(draft("One. ", 3.0), started(1, 3.2))
        #expect(turn.handle(finished(1, 4.0)) == [])
        #expect(turn.state == .speaking)
        #expect(turn.handle(status(waitingPhase, nil, 4.5)) == [.waitingSound(true)])
        #expect(turn.handle(draft("Two. ", 6.0)) == [.waitingSound(false),
                                                     .speak(id: 2, text: "Two.", isStatus: false)])
    }

    /// Bug: a stopped reply kept its wait, so the next turn's waiting sound started at once, with no wait of its own.
    @Test func aStoppedReplysWaitDoesNotStartTheNextTurnsSound() {
        var turn = thinkingTurn()
        #expect(turn.handle(status(waitingPhase, nil, 2.8)) == [.waitingSound(true)])
        #expect(turn.handle(fin("Stop.", 3.0)) == [.stopSpeaking, .stopReply, .state(.listening), .waitingSound(false)])
        _ = turn.handle(fin("Try again.", 3.2))
        #expect(turn.handle(tick(4.1)) == [.send(text: "Try again."), .showTranscript(""), .state(.thinking)])
        #expect(turn.handle(tick(7.0)) == [])
        #expect(turn.handle(tick(7.2)) == [.waitingSound(true)])               // fillerS after this turn
    }

    /// Bug: a word of yours below `bargeWords` did not keep the waiting sound off, so a cycle wait ticked over it.
    /// While it thinks in silence one word talks over it; below that, a word while a status line is spoken.
    @Test func noWaitingSoundWhileAWordOfYoursIsBeingHeard() {
        var turn = thinkingTurn()
        _ = turn.run(status("model", "searching the web", 2.8), tick(5.5))       // its status line is read
        #expect(turn.handle(vol("actually", 5.6)) == [.holdSpeaking(true)])      // below bargeWords while it speaks
        #expect(turn.handle(status(waitingPhase, nil, 5.7)) == [])
        #expect(turn.handle(tick(8.0)) == [])                                      // still being heard
        #expect(turn.handle(fin("ehm", 8.1)) == [])                               // no word after all
        #expect(turn.handle(tick(8.8)) == [.holdSpeaking(false)])
        #expect(turn.handle(finished(1, 9.0)) == [.waitingSound(true)])

        var ticking = thinkingTurn()
        #expect(ticking.handle(tick(5.6)) == [.waitingSound(true)])
        #expect(ticking.handle(vol("actually", 5.8)) == [.stopSpeaking, .stopReply, .state(.userTalking),
                                                         .showTranscript("actually"), .waitingSound(false)])
    }

    /// Bug: a tool that started cleared the wait, and its status ("pausing a cycle") was then read aloud.
    @Test func aWaitsStatusIsNeverReadEvenAfterAToolEndedTheWait() {
        var turn = thinkingTurn()
        #expect(turn.handle(status("queue", "pausing a cycle", 2.8)) == [.waitingSound(true)])
        #expect(turn.handle(toolStart("read_file", 3.0)) == [.workingSound(true), .waitingSound(false)])
        #expect(turn.handle(toolEnd("read_file", 3.5)) == [])
        #expect(turn.handle(tick(4.2)) == [.workingSound(false)])
        #expect(turn.handle(tick(6.6)) == [.waitingSound(true)])
        #expect(turn.handle(tick(20.0)) == [])
    }

    @Test func theWorkingSoundIsNeverTurnedOnTwiceWithoutAnOffBetween() {
        var turn = thinkingTurn()
        let actions = turn.run(status(waitingPhase, nil, 2.8), toolStart("read_file", 3.0),
                               status(waitingPhase, nil, 3.1), toolStart("web_search", 3.2),
                               toolEnd("read_file", 3.5), toolEnd("web_search", 3.6), tick(4.0),
                               toolStart("read_file", 4.1), tick(4.3), toolEnd("read_file", 4.4), tick(5.1),
                               toolStart("web_search", 5.11), toolEnd("web_search", 5.12), tick(5.8),
                               status(waitingPhase, nil, 5.9), draft("Done.", 6.0), status(waitingPhase, nil, 6.1),
                               end(nil, 6.2))
        #expect(actions == [.waitingSound(true), .workingSound(true), .waitingSound(false), .workingSound(false),
                            .workingSound(true), .workingSound(false),          // the hum starts again for a new tool
                            .waitingSound(true), .waitingSound(false), .speak(id: 1, text: "Done.", isStatus: false)])
        #expect(workingAlternates(actions))
    }

    @Test func theWorkingSoundStopsAtTheEndOfTheReplyAndAtEnd() {
        var turn = thinkingTurn()
        #expect(turn.handle(toolStart("read_file", 3.0)) == [.workingSound(true)])
        #expect(turn.handle(end("error: the tool failed", 3.5)) == [
            .workingSound(false), .showStatus("error: the tool failed"), .state(.listening)])

        var ended = thinkingTurn()
        #expect(ended.handle(toolStart("read_file", 3.0)) == [.workingSound(true)])
        #expect(ended.handle(.end(at: 3.5)) == [.stopSpeaking, .workingSound(false), .state(.ended)])
    }

    @Test func theWorkingSoundSwitchedOffNeverPlaysOrDucks() {
        var turn = thinkingTurn(tuning: VoiceTuning(endpointS: 0.8, workingSound: false))
        #expect(turn.run(status(waitingPhase, nil, 2.8), toolStart("read_file", 3.0), toolEnd("read_file", 3.5),
                         toolStart("web_search", 3.6)) == [])
        #expect(turn.handle(vol("hold on", 4.0)) == [.stopSpeaking, .stopReply, .state(.userTalking),
                                                     .showTranscript("hold on")])
    }

    @Test func theWorkingSoundDucksWhileYouTalk() {
        var turn = thinkingTurn()
        #expect(turn.handle(toolStart("web_search", 3.0)) == [.workingSound(true)])
        // Talking over a tool stops the reply, and its working sound with it.
        #expect(turn.handle(vol("hold on", 3.5)) == [.stopSpeaking, .stopReply, .workingSound(false),
                                                     .state(.userTalking), .showTranscript("hold on")])
        #expect(turn.handle(fin("Hold on, use Rome.", 3.8)) == [.showTranscript("Hold on, use Rome.")])
        #expect(turn.handle(tick(4.7)) == [.send(text: "Hold on, use Rome."), .showTranscript(""),
                                           .state(.thinking)])

        // The stopped reply's tools play nothing; a reply that starts while you talk (one answering an earlier
        // interjection late) plays its tool ducked.
        var later = thinkingTurn()
        #expect(later.handle(vol("hold on", 3.0)) == [.stopSpeaking, .stopReply, .state(.userTalking),
                                                      .showTranscript("hold on")])
        #expect(later.handle(toolStart("web_search", 3.2)) == [])
        var listening = makeTurn()
        _ = listening.run(.start(at: 0), vol("so", 1.0))
        #expect(listening.handle(toolStart("web_search", 1.2, r2)) == [.workingSound(true), .duckWorkingSound(true)])
    }

    // MARK: Fillers: the waiting sound, and status lines that say something

    /// "Tundra is thinking" is never said: the silence before the reply's first text gets the waiting sound instead.
    @Test func theSilenceBeforeTheReplyGetsTheWaitingSoundNotThinkingWords() {
        var turn = thinkingTurn()
        #expect(turn.handle(tick(5.4)) == [])
        #expect(turn.handle(tick(5.6)) == [.waitingSound(true)])
        #expect(turn.handle(tick(5.7)) == [])                  // once on, it stays on
        #expect(turn.handle(tick(12.0)) == [])                 // and no words, however long the silence
        #expect(turn.state == .thinking)
    }

    @Test func aStatusThatOnlySaysThinkingIsNotRead() {
        var turn = thinkingTurn()
        #expect(turn.handle(status("model", "thinking", 3.0)) == [])
        #expect(turn.handle(tick(5.6)) == [.waitingSound(true)])
        var dots = thinkingTurn()
        #expect(dots.handle(status("model", "Thinking…", 3.0)) == [])
        #expect(dots.handle(tick(5.6)) == [.waitingSound(true)])
    }

    @Test func aStatusLineThatSaysSomethingIsReadOnceAndTheWaitingSoundComesBackAfterIt() {
        var turn = thinkingTurn()
        #expect(turn.handle(tick(5.6)) == [.waitingSound(true)])
        #expect(turn.handle(status("model", "reading ledger.md", 15.1)) == [])
        #expect(turn.handle(tick(15.2)) == [.waitingSound(false),
                                            .speak(id: 1, text: "Tundra is reading ledger.md", isStatus: true)])
        #expect(turn.handle(started(1, 15.3)) == [])          // a status line: still thinking, no latency
        #expect(turn.state == .thinking)
        #expect(turn.handle(finished(1, 16.5)) == [])
        #expect(turn.handle(tick(16.6)) == [.waitingSound(true)])
        #expect(turn.handle(tick(30.0)) == [])                 // the same line is not read twice
    }

    @Test func atMostOneFillerEveryThreeFillerS() {
        var turn = thinkingTurn()
        #expect(turn.handle(status("model", "reading a.md", 3.0)) == [])
        #expect(turn.handle(tick(5.6)) == [.speak(id: 1, text: "Tundra is reading a.md", isStatus: true)])
        #expect(turn.run(finished(1, 6.5), status("model", "reading b.md", 7.0)) == [])
        #expect(turn.handle(tick(7.1)) == [.waitingSound(true)])
        #expect(turn.handle(tick(14.5)) == [])
        #expect(turn.handle(tick(14.7)) == [.waitingSound(false),
                                            .speak(id: 2, text: "Tundra is reading b.md", isStatus: true)])
    }

    @Test func noFillerWhileAStatusLineIsStillBeingSpoken() {
        var turn = thinkingTurn()
        #expect(turn.handle(status("model", "reading a.md", 3.0)) == [])
        #expect(turn.handle(tick(5.6)) == [.speak(id: 1, text: "Tundra is reading a.md", isStatus: true)])
        #expect(turn.handle(status("model", "reading b.md", 7.0)) == [])
        #expect(turn.handle(tick(15.0)) == [])                 // line 1 not finished yet: no line, no sound
        #expect(turn.handle(finished(1, 15.1)) == [])
        #expect(turn.handle(tick(15.2)) == [.speak(id: 2, text: "Tundra is reading b.md", isStatus: true)])
    }

    @Test func theWaitingSoundGivesWayToTheWorkingSoundAndComesBackAfterTheTool() {
        var turn = thinkingTurn()
        #expect(turn.handle(tick(5.6)) == [.waitingSound(true)])
        #expect(turn.handle(toolStart("web_search", 6.0)) == [.workingSound(true), .waitingSound(false)])
        #expect(turn.handle(toolEnd("web_search", 7.0)) == [])       // the working sound's grace
        #expect(turn.handle(tick(7.7)) == [.workingSound(false)])
        #expect(turn.handle(tick(9.9)) == [])                          // fillerS from the tool's end
        #expect(turn.handle(tick(10.1)) == [.waitingSound(true)])
    }

    @Test func theWaitingSoundStopsWhenTheReplySpeaksYouTalkItEndsOrYouEnd() {
        var speaks = thinkingTurn()
        _ = speaks.handle(tick(5.6))
        #expect(speaks.handle(draft("It is sunny. ", 6.0)) == [.waitingSound(false),
                                                              .speak(id: 1, text: "It is sunny.", isStatus: false)])

        var talks = thinkingTurn()
        _ = talks.handle(tick(5.6))
        #expect(talks.handle(vol("hold on", 6.0)) == [.stopSpeaking, .stopReply, .state(.userTalking),
                                                      .showTranscript("hold on"), .waitingSound(false)])

        var ends = thinkingTurn()
        _ = ends.run(status("model", "thinking", 3.0), tick(5.6))
        #expect(ends.handle(end(nil, 6.0)) == [.state(.listening), .waitingSound(false)])

        var ended = thinkingTurn()
        _ = ended.handle(tick(5.6))
        #expect(ended.handle(.end(at: 6.0)) == [.stopSpeaking, .waitingSound(false), .state(.ended)])
    }

    @Test func noWaitingSoundWhenSoundsAreOff() {
        var turn = thinkingTurn(tuning: VoiceTuning(endpointS: 0.8, workingSound: false))
        #expect(turn.handle(tick(5.6)) == [])
        #expect(turn.handle(tick(20.0)) == [])
    }

    /// "Tundra is pausing its cycle for you" is never said: the waiting sound says it.
    @Test func aWaitForACycleIsNeverRead() {
        var turn = thinkingTurn()
        #expect(turn.handle(status(waitingPhase, nil, 2.8)) == [.waitingSound(true)])
        #expect(turn.handle(tick(5.6)) == [])
        #expect(turn.handle(tick(30.0)) == [])
        var detailed = thinkingTurn()
        #expect(detailed.handle(status("waiting: tundra", "finishing a run", 2.8)) == [.waitingSound(true)])
        #expect(detailed.handle(tick(30.0)) == [])
    }

    /// Bug: the reply's first stream event restarted the silence clock, so a status arriving late pushed the first
    /// filler fillerS past it instead of fillerS past the end of your turn.
    @Test func theFirstFillerCountsFromYourTurnNotFromTheStreamsFirstEvent() {
        var turn = thinkingTurn()
        #expect(turn.handle(status("model", "thinking", 5.0)) == [])
        #expect(turn.handle(tick(5.6)) == [.waitingSound(true)])
    }

    @Test func aToolRunningLongerThanThreeFillerSIsNamed() {
        var turn = thinkingTurn()
        #expect(turn.handle(toolStart("web_search", 3.0)) == [.workingSound(true)])
        #expect(turn.handle(tick(6.0)) == [])                  // a tool runs: not the silence line
        #expect(turn.handle(tick(11.9)) == [])
        #expect(turn.handle(tick(12.1)) == [.speak(id: 1, text: "Tundra is using web search", isStatus: true)])
    }

    @Test func noFillerOnceAnswerTextHasStarted() {
        var turn = thinkingTurn()
        #expect(turn.handle(draft("Let me look", 3.0)) == [])
        #expect(turn.handle(tick(10.0)) == [])
        #expect(turn.handle(toolStart("web_search", 10.1)) == [.workingSound(true)])
        #expect(turn.handle(tick(30.0)) == [])
    }

    @Test func italianFillersAreSpokenInItalian() {
        var thinking = thinkingTurn(.it)
        #expect(thinking.handle(tick(5.6)) == [.waitingSound(true)])      // nobody says "sta pensando"

        var tool = thinkingTurn(.it)
        _ = tool.handle(toolStart("web_search", 3.0))
        #expect(tool.handle(tick(12.1)) == [.speak(id: 1, text: "Tundra sta usando web search", isStatus: true)])

        var waiting = thinkingTurn(.it)
        #expect(waiting.handle(status(waitingPhase, nil, 2.8)) == [.waitingSound(true)])
        #expect(waiting.handle(tick(5.6)) == [])

        // An English detail is not read by the Italian voice: the waiting sound fills the silence.
        var english = thinkingTurn(.it)
        _ = english.handle(status("model", "reading ledger.md", 2.8))
        #expect(english.handle(tick(5.6)) == [.waitingSound(true)])
    }

    // MARK: Latency, speaking, ids

    @Test func latencyIsReportedOnceAtTheFirstWordsOfTheInstanceNotAtAStatusLine() {
        var turn = thinkingTurn()
        #expect(turn.handle(status("model", "reading a.md", 3.0)) == [])
        #expect(turn.handle(tick(5.6)) == [.speak(id: 1, text: "Tundra is reading a.md", isStatus: true)])
        #expect(turn.run(started(1, 5.7), finished(1, 6.5)) == [])
        #expect(turn.handle(draft("Here it is. And more.", 7.0)) == [
            .speak(id: 2, text: "Here it is.", isStatus: false), .speak(id: 3, text: "And more.", isStatus: false)])
        #expect(turn.handle(started(2, 7.5)) == [.state(.speaking), .latency(5.0)])
        #expect(turn.run(finished(2, 8.0), started(3, 8.0)) == [])
    }

    /// Without drafts, the final answer can include a screen-only note that must stay out of speech.
    @Test func answerWithoutDraftsSpeaksOnlyAloud() {
        var turn = thinkingTurn()
        let final = ChatStreamEvent(seq: 1, type: .answer, reply: r1, text: "First.\n\nRead this later.",
                                    aloud: "First.")
        #expect(turn.handle(.stream(final, at: 3.0)) == [.speak(id: 1, text: "First.", isStatus: false)])
    }

    @Test func utteranceIdsIncreaseFromOneAcrossTheSession() {
        var turn = thinkingTurn()
        #expect(turn.handle(answer("One. Two.", 3.0)) == [.speak(id: 1, text: "One.", isStatus: false),
                                                          .speak(id: 2, text: "Two.", isStatus: false)])
        _ = turn.run(end(nil, 3.1), started(1, 3.5), finished(1, 4.0), started(2, 4.0))
        #expect(turn.handle(finished(2, 4.5)) == [.state(.listening)])
        _ = turn.run(fin("And then?", 6.0))
        #expect(turn.handle(tick(7.0)) == [.send(text: "And then?"), .showTranscript(""), .state(.thinking)])
        #expect(turn.handle(tick(10.1)) == [.waitingSound(true)])
        #expect(turn.handle(answer("Three.", 11.0, r2)) == [.waitingSound(false),
                                                            .speak(id: 3, text: "Three.", isStatus: false)])
    }

    @Test func theSendsAnswerIsShownAsAStatusLine() {
        var turn = thinkingTurn()
        #expect(turn.handle(.sendAnswered(said: "sent to tundra", at: 2.6)) == [.showStatus("sent to tundra")])
        #expect(turn.handle(.sendAnswered(said: "", at: 2.7)) == [])
    }

    // MARK: Mute and End

    @Test func muteIgnoresTranscriptsAndSendsNothingWhileSpeechContinues() {
        var turn = thinkingTurn()
        _ = turn.handle(draft("It is sunny in Milan.", 3.0))
        #expect(turn.handle(started(1, 3.5)) == [.state(.speaking), .latency(1.0)])
        #expect(turn.handle(.mute(true, at: 3.6)) == [])
        #expect(turn.muted)
        #expect(turn.run(vol("hello there friend", 3.7), fin("Hello there friend.", 3.8), tick(5.0)) == [])
        #expect(turn.handle(finished(1, 5.0)) == [])
        #expect(turn.state == .speaking)
        #expect(turn.handle(.mute(false, at: 5.1)) == [])
        #expect(!turn.muted)
        #expect(turn.handle(vol("one more thing", 5.2)) == [.stopSpeaking, .stopReply, .state(.userTalking),
                                                            .showTranscript("one more thing")])
    }

    @Test(arguments: [false, true])
    func mutingRightAfterSpeakingStillSendsTheTurn(finalArrived: Bool) {
        var turn = makeTurn()
        _ = turn.handle(.start(at: 0))
        let spoken = finalArrived ? fin("send this", 1.0) : vol("send this", 1.0)
        #expect(turn.handle(spoken) == [.state(.userTalking), .showTranscript("send this")])
        #expect(turn.handle(.mute(true, at: 1.2)).contains(.send(text: "send this")))
        #expect(turn.state == .thinking)
        #expect(!turn.run(fin("Send this now.", 1.5), tick(5.0)).contains {
            if case .send = $0 { return true }
            return false
        })
    }

    @Test func mutingWithoutAutoSendKeepsTheTurnForSend() {
        var turn = makeTurn(tuning: VoiceTuning(autoSend: false))
        _ = turn.run(.start(at: 0), vol("send this", 1.0))
        #expect(turn.handle(.mute(true, at: 1.2)) == [])
        #expect(turn.state == .userTalking)
        #expect(turn.run(fin("Ignored.", 1.5), tick(5.0)) == [])
        #expect(turn.handle(.submit(at: 5.1)).contains(.send(text: "send this")))
        #expect(turn.state == .thinking)
        #expect(turn.muted)
    }

    @Test func mutingDropsAWordNotYetTakenAsYoursWhileTheInstanceSpeaks() {
        var turn = thinkingTurn()
        _ = turn.run(draft("It is sunny in Milan.", 3.0), started(1, 3.1))
        #expect(turn.handle(vol("Rome", 3.2)) == [.holdSpeaking(true)])
        #expect(turn.run(.mute(true, at: 3.3), .submit(at: 3.4), tick(5.0)) == [.holdSpeaking(false)])
        #expect(turn.state == .speaking)
    }

    @Test func endStopsEverythingAndNothingHappensAfterIt() {
        var turn = thinkingTurn()
        _ = turn.handle(draft("It is sunny.", 3.0))
        #expect(turn.handle(toolStart("read_file", 3.1)) == [.workingSound(true)])
        #expect(turn.handle(.end(at: 3.5)) == [.stopSpeaking, .workingSound(false), .state(.ended)])
        let after: [VoiceInput] = [
            .start(at: 4), vol("hello there friend", 4.1), fin("Hello there friend.", 4.2), tick(10),
            .sendAnswered(said: "sent to tundra", at: 10.1), .sendFailed(message: "failed", at: 10.2),
            draft("More.", 10.3), toolStart("web_search", 10.4), end("error: x", 10.5),
            .streamClosed(message: "lost", at: 10.6), .streamClosed(message: nil, at: 10.7), started(1, 10.8),
            finished(1, 10.9), .mute(true, at: 11), .mute(false, at: 11.1), .end(at: 11.2)]
        for input in after { #expect(turn.handle(input) == [], "\(input)") }
        #expect(turn.state == .ended)
    }

    // MARK: Failures

    @Test func aFailedSendShowsItsLineAndListensAgain() {
        var turn = thinkingTurn()
        #expect(turn.handle(.sendFailed(message: "the API is not reachable", at: 3.0)) == [
            .showStatus("the API is not reachable"), .state(.listening)])
        #expect(turn.handle(tick(10)) == [])                    // no filler for a reply that is not coming
    }

    @Test func aStreamFailureStopsTheWorkingSoundAndLeavesThatReply() {
        var turn = thinkingTurn()
        #expect(turn.handle(toolStart("read_file", 2.8)) == [.workingSound(true)])
        #expect(turn.handle(.streamClosed(message: "the connection was lost", at: 3.0)) == [
            .showStatus("the connection was lost"), .workingSound(false), .state(.listening)])
        #expect(turn.handle(draft("Late text.", 3.2)) == [])

        var waiting = thinkingTurn()
        #expect(waiting.handle(status(waitingPhase, nil, 2.8)) == [.waitingSound(true)])
        #expect(waiting.handle(.streamClosed(message: "the connection was lost", at: 3.0)) == [
            .showStatus("the connection was lost"), .state(.listening), .waitingSound(false)])
    }

    @Test func aStreamFailureWhileSpeakingListensOnceTheQueuedSpeechIsDone() {
        var turn = thinkingTurn()
        _ = turn.handle(draft("One. Two.", 3.0))
        #expect(turn.handle(started(1, 3.5)) == [.state(.speaking), .latency(1.0)])
        #expect(turn.handle(.streamClosed(message: "the connection was lost", at: 3.6)) == [
            .showStatus("the connection was lost")])
        #expect(turn.run(finished(1, 4.0), started(2, 4.0)) == [])
        #expect(turn.handle(finished(2, 4.5)) == [.state(.listening)])
    }

    @Test func aStreamClosedWithoutAMessageEndsOnlyAReplyThatNeverCame() {
        var turn = thinkingTurn()
        // 409 not_replying: the reply may still be starting (after a stop, it starts once the stopped one finished).
        for at in [3.0, 3.5, 4.0] {
            #expect(turn.handle(.streamClosed(message: nil, at: at)) == [.followNext])
        }
        #expect(turn.handle(.streamClosed(message: nil, at: 4.5)) == [.state(.listening)])    // it never came

        var done = thinkingTurn()
        _ = done.run(answer("Yes.", 3.0), end(nil, 3.1))
        #expect(done.handle(.streamClosed(message: nil, at: 3.2)) == [])
        #expect(done.state == .thinking)                         // still to speak "Yes."
    }
}
