import Foundation
import Testing
@testable import SHAFTKit

// Issue 543: a cough held or stopped the reply for good. A sound over the speech holds it; words stop it, anything else
// lets the same speech go on from there. Invented text.

private let reply = "3f0c9e21a4b7d658"

private func stream(_ type: ChatStreamEvent.Kind, _ at: TimeInterval, text: String? = nil) -> VoiceInput {
    .stream(ChatStreamEvent(seq: 0, type: type, reply: reply, text: text, answer: type == .stepEnd ? true : nil), at: at)
}
/// `said`: when it was said, for a result that comes long after (nil: just now).
private func heard(_ text: String, _ at: TimeInterval, final: Bool = false, sure: Double? = nil,
                   said: ClosedRange<TimeInterval>? = nil, words: [TranscriptEvent.Word] = []) -> VoiceInput {
    .transcript(TranscriptEvent(text: text, isFinal: final, at: at, audio: said ?? at - 0.6...at - 0.3, words: words,
                                confidence: sure))
}

struct VoiceDoubtTests {
    /// Speaking a long sentence since 3; the reply is still under way.
    private func speaking(autoSend: Bool = true, since: TimeInterval = 0.9) -> VoiceTurn {
        var tuning = testTuning
        tuning.autoSend = autoSend
        var turn = VoiceTurn(tuning: tuning, language: .it, instanceName: "Tundra", chunker: { SpeechChunker(language: .it) })
        _ = turn.run(.start(at: 0), heard("Cosa ho domani", 0.8, final: true), .submit(at: 1),
                     stream(.draft, 2, text: "Domani hai la riunione con il gruppo alle nove, poi il pranzo con i colleghi. Altro."),
                     .speechStarted(id: 1, at: 3), .tick(at: 3 + since))
        _ = turn.takeSoundRows()
        precondition(turn.state == .speaking)
        return turn
    }

    /// The tick of the session, every tenth of a second.
    private func ticks(_ range: ClosedRange<Double>) -> [VoiceInput] {
        stride(from: range.lowerBound, through: range.upperBound, by: 0.1).map { .tick(at: $0) }
    }
    private func run(_ turn: inout VoiceTurn, _ inputs: [VoiceInput]) -> [VoiceAction] {
        inputs.flatMap { turn.handle($0) }
    }

    @Test(arguments: ["M", "Ehm", "mma", "MMH", "Am.", "Hum", "."])
    func aNoiseHoldsTheSpeechAndItGoesOn(noise: String) {
        var turn = speaking()
        let held = turn.handle(heard(noise, 4))
        #expect(held == (noise == "." ? [] : [.holdSpeaking(true)]))
        #expect(run(&turn, ticks(4.1...6)) == (noise == "." ? [] : [.holdSpeaking(false)]))
        #expect(turn.state == .speaking)
        // The transcriber says it again, with a full stop, seconds later: nothing happens again.
        #expect(turn.run(heard(noise + ".", 6.1, said: 3.4...3.7), heard(noise + ".", 6.4, final: true, said: 3.4...3.7)) == [])
        #expect(run(&turn, ticks(6.5...10)) == [])
        #expect(turn.state == .speaking)
    }

    @Test func theSpeechGoesOnSoonAndTheRecordSaysSo() {
        var turn = speaking()
        _ = turn.handle(heard("Ehm", 4))
        #expect(turn.handle(.tick(at: 4.5)) == [])
        #expect(turn.handle(.tick(at: 4.65)) == [.holdSpeaking(false)])
        let rows = turn.takeSoundRows()
        #expect(rows.map(\.kind) == [.resume])
        #expect(rows.first?.held_s.map { abs($0 - 0.65) < 0.01 } == true)
    }

    @Test(arguments: ["no", "No.", "sì", "aspetta", "wait", "okay"])
    func aShortWordPeopleInterruptWithStopsItAtOnce(word: String) {
        var turn = speaking()
        let actions = turn.handle(heard(word, 4))
        #expect(actions.starts(with: [.stopSpeaking, .stopReply]))
        #expect(turn.state == .userTalking)
        #expect(run(&turn, ticks(4.1...8)).contains(.send(text: word)))
    }

    /// "Stop" waits a moment for what may follow ("stop the timer"), in silence, and is never sent as a turn.
    @Test(arguments: ["stop", "basta", "fermati"])
    func aStopWordStopsItAndIsNotATurn(word: String) {
        var turn = speaking()
        #expect(turn.handle(heard(word, 4)) == [.holdSpeaking(true)])
        let actions = run(&turn, ticks(4.1...5))
        #expect(actions.contains(.stopSpeaking) && actions.contains(.stopReply) && actions.contains(.holdSpeaking(false)))
        #expect(turn.state == .listening)
        #expect(turn.handle(heard(word + ".", 7, final: true, said: 3.4...3.7)) == [])
        #expect(!run(&turn, ticks(7.1...12)).contains { if case .send = $0 { true } else { false } })
    }

    /// Another word alone: the speech is silent until the transcriber is done with it.
    @Test func aLoneWordStopsItOnceItsFinalSaysItWasHeard() {
        var turn = speaking()
        #expect(turn.handle(heard("Roma", 4)) == [.holdSpeaking(true)])
        #expect(run(&turn, ticks(4.1...6.4)) == [])
        #expect(turn.handle(heard("Roma.", 6.5, final: true, sure: 0.8, said: 3.4...3.7)).starts(with: [.stopSpeaking, .holdSpeaking(false), .stopReply]))
        #expect(run(&turn, ticks(6.6...10)).contains(.send(text: "Roma.")))
    }

    @Test func aLoneWordHardlyHeardLetsItGoOn() {
        var turn = speaking()
        _ = turn.handle(heard("Roma", 4))
        #expect(turn.handle(heard("Roma.", 6.5, final: true, sure: 0.3, said: 3.4...3.7)) == [])
        #expect(run(&turn, ticks(6.6...12)) == [.holdSpeaking(false)])
        #expect(turn.state == .speaking)
    }

    /// No final ever comes: a doubtful word is yours, never lost.
    @Test func aLoneWordWithoutAFinalIsYours() {
        var turn = speaking()
        _ = turn.handle(heard("Roma", 4))
        let actions = run(&turn, ticks(4.1...10))
        #expect(actions.contains(.stopSpeaking) && actions.contains(.send(text: "Roma")))
    }

    @Test func wordsAfterANoiseAreYoursWithoutIt() {
        var turn = speaking()
        #expect(turn.handle(heard("Ehm", 4)) == [.holdSpeaking(true)])
        #expect(run(&turn, ticks(4.1...5)) == [.holdSpeaking(false)])
        let actions = turn.handle(heard("Ehm spostala a venerdì", 6, said: 3.4...5.7))
        #expect(actions.contains(.stopSpeaking) && actions.contains(.showTranscript("spostala a venerdì")))
    }

    /// The noise turns out to be the start of what you say: held, then stopped, with all your words.
    @Test func aNoiseThatGoesOnIntoWordsStopsIt() {
        var turn = speaking()
        _ = turn.handle(heard("M", 4))
        let actions = turn.handle(heard("Ma domenica quando", 4.4))
        #expect(actions.starts(with: [.stopSpeaking, .holdSpeaking(false), .stopReply]))
        #expect(actions.contains(.showTranscript("Ma domenica quando")))
    }

    /// The microphone still picks up a voice after the speech died away: you may be going on, so it waits.
    @Test func aVoiceGoingOnKeepsItHeld() {
        var turn = speaking()
        _ = turn.handle(heard("Ehm", 4))
        for at in stride(from: 4.3, through: 6, by: 0.1) {
            #expect(turn.run(.voiced(until: at), .tick(at: at)) == [])
        }
        #expect(run(&turn, ticks(6.1...7)) == [.holdSpeaking(false)])
    }

    /// In a noisy place it does not stay silent for good.
    @Test func noiseThatNeverEndsHoldsItThreeSecondsAtMost() {
        var turn = speaking()
        _ = turn.handle(heard("Ehm", 4))
        var resumed: Double?
        for at in stride(from: 4.1, through: 12, by: 0.1) where resumed == nil {
            if turn.run(.voiced(until: at), .tick(at: at)) == [.holdSpeaking(false)] { resumed = at }
        }
        #expect(resumed.map { $0 < 7.2 } == true, "\(String(describing: resumed))")
    }

    /// The reply goes on arriving while it is held: spoken after, once each, and nothing is asked again.
    @Test func whatTheReplySaysMeanwhileIsKept() {
        var turn = speaking()
        _ = turn.handle(heard("Ehm", 4))
        let more = turn.handle(stream(.draft, 4.2, text: " Porta il quaderno."))
        #expect(!more.contains(.stopSpeaking))
        let rest = turn.run(.tick(at: 4.8), stream(.stepEnd, 5), stream(.end, 5.1))
        #expect(rest.filter { $0 == .holdSpeaking(false) }.count == 1)
        let spoken = (more + rest).compactMap { if case .speak(_, let text, _) = $0 { text } else { nil } }
        #expect(spoken.filter { $0.contains("quaderno") }.count == 1)
        #expect(!spoken.contains { $0.contains("riunione") })
        #expect(!(more + rest).contains(.stopReply))
    }

    @Test func addWhileItIsHeldHoldsItOnceAndReleasesItOnce() {
        var turn = speaking()
        #expect(turn.handle(heard("Aggi", 4)).filter { $0 == .holdSpeaking(true) }.count == 1)
        let rest = turn.run(heard("Aggiungi il pane", 4.5), heard("Aggiungi il pane.", 5, final: true), .submit(at: 5.5))
        #expect(!rest.contains(.holdSpeaking(true)) && !rest.contains(.stopSpeaking))
        #expect(rest.filter { $0 == .holdSpeaking(false) }.count == 1)
    }

    @Test func theHoldNeverOutlivesTheDoubt() {
        for ending: VoiceInput in [.mute(true, at: 4.2), .captureReset, .end(at: 4.2)] {
            var turn = speaking()
            #expect(turn.handle(heard("Roma", 4)) == [.holdSpeaking(true)])
            #expect(turn.handle(ending).filter { $0 == .holdSpeaking(false) }.count == 1, "\(ending)")
        }
    }

    // MARK: Codex review of the first version

    /// The final result corrects the noise into a word: it was lost, its time being the noise's.
    @Test(arguments: [("Ma domenica", 4.8), ("No.", 3.7)])
    func aFinalThatFindsWordsInTheNoiseIsHeard(text: String, until: Double) {
        var turn = speaking()
        _ = turn.handle(heard("M", 4))
        #expect(run(&turn, ticks(4.1...5)) == [.holdSpeaking(false)])
        let words = text.split(separator: " ").enumerated().map { index, word in
            TranscriptEvent.Word(text: "\(word) ", said: index == 0 ? 3.4...3.7 : 4.4...4.8) }
        let actions = turn.handle(heard(text, 6, final: true, sure: 0.95, said: 3.4...until, words: words))
        #expect(actions.contains(.stopSpeaking) && actions.contains(.showTranscript(text)))
    }

    /// "ma" begins "mare", but that is said much later: it is no piece of what is playing.
    @Test func aWordThatBeginsAPlayedOneIsHeardAtAnotherTime() {
        var turn = VoiceTurn(tuning: testTuning, language: .it, instanceName: "Tundra", chunker: { SpeechChunker(language: .it) })
        _ = turn.run(.start(at: 0), heard("Cosa ho domani", 0.8, final: true), .submit(at: 1),
                     stream(.draft, 2, text: "Domani pomeriggio alle sei e mezza il gruppo si trova davanti al porto vicino al mare. Altro."),
                     .speechStarted(id: 1, at: 3), .tick(at: 3.9))
        #expect(turn.handle(heard("ma", 4)) == [.holdSpeaking(true)])
        #expect(turn.handle(heard("Ma.", 5.5, final: true, sure: 0.8, said: 3.4...3.7)).contains(.stopSpeaking))
    }

    @Test func aPieceOfThePlayedWordLetsItGoOnUnlessTheFinalIsSure() {
        for (sure, stops) in [(0.6, false), (0.95, true)] {
            var turn = speaking()                                             // "riunione" at about 3.7 to 4.4
            #expect(turn.handle(heard("nione", 4.2, said: 3.8...4.1)) == [.holdSpeaking(true)])
            #expect(run(&turn, ticks(4.3...5)) == [.holdSpeaking(false)])
            let actions = turn.handle(heard("Nione.", 6, final: true, sure: sure, said: 3.8...4.1)) + run(&turn, ticks(6.1...7))
            #expect(actions.contains(.stopSpeaking) == stops, "\(sure): \(actions)")
        }
    }

    /// Each change of the noise began the wait again.
    @Test func aNoiseThatKeepsChangingHoldsItThreeSecondsAtMost() {
        var turn = speaking()
        var held = 0.0, longest = 0.0, since: Double?
        for step in 0..<100 {
            let at = 4 + Double(step) * 0.1
            var actions = step % 5 == 0 ? turn.handle(heard(step % 10 == 0 ? "M" : "Ehm", at)) : []
            actions += turn.handle(.tick(at: at))
            if actions.contains(.holdSpeaking(true)) { since = at }
            if actions.contains(.holdSpeaking(false)), let from = since { held = at - from; longest = max(longest, held); since = nil }
        }
        #expect(longest > 0 && longest < 3.2, "\(longest)")
        #expect(turn.state == .speaking)
    }

    /// The word after a dismissed noise was sent; its late final sent it again.
    @Test func aWordSentAfterANoiseIsNotSentTwice() {
        var turn = speaking()
        _ = turn.handle(heard("Ehm", 4))
        _ = run(&turn, ticks(4.1...4.8))
        #expect(turn.handle(heard("Ehm no", 5, said: 3.4...4.8)).contains(.stopSpeaking))
        #expect(turn.handle(.submit(at: 5.1)).contains(.send(text: "no")))
        #expect(turn.handle(heard("No.", 6, final: true, said: 3.4...4.8)) == [])
        #expect(turn.state == .thinking)
    }

    /// Held after 0.3 s, "riunione" has not been played: the clock of its words went on.
    @Test func aWordNotPlayedYetIsYoursWhileItIsHeld() {
        var turn = speaking(since: 0.3)
        #expect(turn.handle(heard("Roma", 3.3, said: 3.1...3.2)) == [.holdSpeaking(true)])
        #expect(turn.handle(heard("riunione", 4.3, final: true, sure: 0.8, said: 4...4.2)).contains(.stopSpeaking))
    }

    @Test func aHumBeforeACommandIsLeftOut() {
        var stop = speaking()
        #expect(stop.handle(heard("oh basta", 4)) == [.holdSpeaking(true)])
        #expect(!run(&stop, ticks(4.1...8)).contains { if case .send = $0 { true } else { false } })
        #expect(stop.state == .listening)
        var no = speaking()
        #expect(no.handle(heard("eh no", 4)).contains(.showTranscript("no")))
        var add = speaking()
        let actions = add.handle(heard("Ehm aggiungi il pane", 4))
        #expect(actions.contains(.holdSpeaking(true)) && !actions.contains(.stopSpeaking))
    }

    @Test func sendDoesNotSendACoughAndStopsOnStop() {
        var cough = speaking()
        _ = cough.handle(heard("Ehm", 4))
        #expect(cough.handle(.submit(at: 4.2)) == [.holdSpeaking(false)])
        var stop = speaking()
        _ = stop.handle(heard("stop", 4))
        let actions = stop.handle(.submit(at: 4.2))
        #expect(actions.filter { $0 == .stopSpeaking }.count == 1 && stop.state == .listening)
    }

    /// The microphone starts over (another route) before the final: the word is not lost.
    @Test func aWordCutOffByACaptureResetIsYours() {
        var turn = speaking()
        _ = turn.handle(heard("Roma", 4))
        #expect(turn.handle(.captureReset).contains(.stopSpeaking))
        #expect(run(&turn, ticks(4.1...8)).contains(.send(text: "Roma")))
        var noise = speaking()
        _ = noise.handle(heard("Ehm", 4))
        #expect(noise.handle(.captureReset) == [.holdSpeaking(false)])
    }

    // MARK: Codex review of the fixes

    @Test func aStopCutOffByACaptureResetIsNotATurn() {
        var turn = speaking()
        _ = turn.handle(heard("stop", 4))
        #expect(turn.handle(.captureReset).contains(.stopReply))
        #expect(run(&turn, ticks(4.1...8)) == [])
        #expect(turn.state == .listening)
    }

    @Test func aWordHardlyHeardStaysSoAfterACaptureReset() {
        var turn = speaking()
        _ = turn.handle(heard("Roma.", 4, final: true, sure: 0.3))
        #expect(turn.handle(.captureReset) == [.holdSpeaking(false)])
    }

    /// The times of the words left out went astray: "domani", said long after it was played, was taken for its own.
    @Test func theWordsAfterAHumKeepTheirTimes() {
        var turn = speaking()
        let words = [TranscriptEvent.Word(text: "Ehm ", said: 3.4...3.6), .init(text: "domani", said: 4.1...4.3)]
        #expect(turn.handle(heard("Ehm domani", 4.6, final: true, sure: 0.95, said: 3.4...4.3, words: words)).contains(.stopSpeaking))
    }

    @Test func aPieceIsJudgedByItsOwnTime() {
        var turn = speaking()
        let words = [TranscriptEvent.Word(text: "Domani ", said: 3.1...3.3), .init(text: "mani", said: 4.1...4.3)]
        let actions = turn.handle(heard("Domani mani", 4.6, final: true, sure: 0.8, said: 3.1...4.3, words: words))
        #expect(actions.contains(.stopSpeaking))
    }

    /// Bug: the transcriber is as sure as of its surest word, here one of the speech's own; a piece of the next one, misheard,
    /// then counted as a word of yours.
    @Test func aPieceBesideItsOwnWordIsNoWordHoweverSureTheResult() {
        var turn = speaking()
        let actions = turn.handle(heard("la riun", 4.6, final: true, sure: 0.95, said: 3.7...4.3)) + run(&turn, ticks(4.7...7))
        #expect(actions == [.holdSpeaking(true), .holdSpeaking(false)])
        #expect(turn.state == .speaking)
    }

    @Test func theSameWordAgainDoesNotLengthenTheWait() {
        var turn = speaking()
        _ = turn.handle(heard("stop", 4))
        #expect(turn.handle(heard("stop.", 4.5, said: 3.4...3.7)) == [])
        #expect(turn.handle(.tick(at: 4.65)).contains(.stopSpeaking))
    }

    @Test func aHumLeftOutDoesNotComeBackWithTheFinal() {
        var turn = speaking()
        #expect(turn.handle(heard("Ehm no", 4)).contains(.showTranscript("no")))
        #expect(turn.handle(heard("Ehm no.", 4.4, final: true, said: 3.4...3.7)) == [.showTranscript("no.")])
        #expect(run(&turn, ticks(4.5...7)).contains(.send(text: "no.")))
    }

    /// One result can cover the turn already sent and the noise after it.
    @Test func aNoiseAfterASentTurnDoesNotSendItAgain() {
        var turn = VoiceTurn(tuning: testTuning, language: .it, instanceName: "Tundra", chunker: { SpeechChunker(language: .it) })
        _ = turn.run(.start(at: 0), heard("Roma", 0.8, said: 0.2...0.7), .submit(at: 1),
                     stream(.draft, 2, text: "Domani hai la riunione con il gruppo alle nove, poi il pranzo. Altro."),
                     .speechStarted(id: 1, at: 3), .tick(at: 3.9))
        #expect(turn.handle(heard("Roma Ehm", 4, said: 0.2...3.7)) == [.holdSpeaking(true)])
        #expect(run(&turn, ticks(4.1...4.8)) == [.holdSpeaking(false)])
        #expect(turn.handle(heard("Roma Ehm.", 5, final: true, sure: 0.95, said: 0.2...3.7)) == [])
        #expect(turn.state == .speaking)
    }

    /// The word comes much later in the reply: no reason to wait for the final.
    @Test func aWordTheSpeechSaysLaterStopsItAtOnce() {
        var turn = VoiceTurn(tuning: testTuning, language: .it, instanceName: "Tundra", chunker: { SpeechChunker(language: .it) })
        _ = turn.run(.start(at: 0), heard("Cosa ho domani", 0.8, final: true), .submit(at: 1),
                     stream(.draft, 2, text: "Domani hai la riunione con il gruppo alle nove, poi dimmi no. Altro."),
                     .speechStarted(id: 1, at: 3), .tick(at: 3.9))
        #expect(turn.handle(heard("no", 4)).contains(.stopSpeaking))
    }

    @Test func nothingIsPlayedWhileItIsHeld() {
        var timeline = SpokenTimeline()
        timeline.started(1, text: "Domani hai la riunione con il gruppo alle nove.", at: 3)
        timeline.hold(true, at: 4)
        #expect(timeline.played(until: 6.5) == [3...4.7])
        timeline.hold(false, at: 6.5)
        #expect(timeline.played(until: 7) == [3...4.7, 6.5...7])
    }

    // MARK: The sound itself

    /// Windows of 0.5 s every 0.1 s, as the classifier gives them.
    private func sound(_ range: ClosedRange<Double>, noise: Double, speech: Double = 0.05) -> [VoiceInput] {
        stride(from: range.lowerBound, through: range.upperBound, by: 0.1).map {
            .sound(HeardSound(during: $0...($0 + 0.5), noise: noise, name: "cough", speech: speech))
        }
    }

    @Test func aCoughLetsTheSpeechGoOnSooner() {
        var turn = speaking()
        _ = run(&turn, sound(3.4...3.5, noise: 0.95))
        #expect(turn.handle(heard("Ehm", 4)) == [.holdSpeaking(true)])
        #expect(run(&turn, ticks(4.1...4.2)) == [])
        #expect(turn.handle(.tick(at: 4.35)) == [.holdSpeaking(false)])
        let row = turn.takeSoundRows().last
        #expect(row?.kind == .resume)
        #expect(row?.decided == "sound")
        #expect(row?.sound == "cough")
        #expect(row?.sound_sure == 0.95)
    }

    /// A cough written down as half a word waited for the final result, seconds later, or stopped the speech.
    @Test func aCoughWrittenAsAWordLetsItGoOn() {
        var turn = speaking()
        _ = run(&turn, sound(3.4...3.5, noise: 0.95))
        #expect(turn.handle(heard("Tosca", 4)) == [.holdSpeaking(true)])
        #expect(run(&turn, ticks(4.1...4.8)) == [.holdSpeaking(false)])
        #expect(turn.takeSoundRows().last?.decided == "sound")
        // Its final result is no surer of it: the speech is not held again.
        #expect(turn.handle(heard("Tosca.", 7, final: true, sure: 0.6, said: 3.4...3.7)) == [])
        #expect(run(&turn, ticks(7.1...10)) == [])
        #expect(turn.state == .speaking)
    }

    /// The classifier can be wrong ("Zitto." was a cough to it once): the transcriber's word wins.
    @Test func aWordTheFinalResultIsSureOfStopsItAllTheSame() {
        var turn = speaking()
        _ = run(&turn, sound(3.4...3.5, noise: 0.95))
        _ = turn.handle(heard("Roma", 4))
        #expect(run(&turn, ticks(4.1...4.8)) == [.holdSpeaking(false)])
        #expect(turn.handle(heard("Roma.", 6, final: true, sure: 0.95, said: 3.4...3.7)).contains(.stopReply))
        #expect(run(&turn, ticks(6.1...9)).contains(.send(text: "Roma.")))
    }

    @Test func aWordAfterACoughTakesBothBack() {
        var turn = speaking()
        _ = run(&turn, sound(3.4...3.5, noise: 0.95))
        _ = turn.handle(heard("Roma", 4))
        _ = run(&turn, ticks(4.1...4.8))
        #expect(turn.handle(heard("Roma invece", 5, said: 3.4...4.7)).contains(.showTranscript("Roma invece")))
        #expect(turn.state == .userTalking)
    }

    @Test(arguments: ["no", "aspetta", "ok", "sì", "zitto", "stop", "basta"])
    func noSoundOverridesAWordPeopleInterruptWith(word: String) {
        for silent in [false, true] {
            var turn = silent ? thinking() : speaking()
            _ = run(&turn, sound(3.4...3.5, noise: 0.99))
            #expect((turn.handle(heard(word, 4)) + run(&turn, ticks(4.1...4.8))).contains(.stopReply), "\(word) \(silent)")
        }
    }

    @Test func twoWordsAreYoursWhateverTheSound() {
        var turn = speaking()
        _ = run(&turn, sound(3.4...3.5, noise: 0.99))
        #expect(turn.handle(heard("Roma invece", 4)).contains(.stopReply))
    }

    /// Between the two marks the sound does not decide before the final result; then it does where that is unsure.
    @Test(arguments: [(0.6, false), (0.92, true)])
    func aLessCertainCoughWaitsForTheFinalResult(sure: Double, stops: Bool) {
        var turn = speaking()
        _ = run(&turn, sound(3.4...3.5, noise: 0.75))
        _ = turn.handle(heard("Tosca", 4))
        #expect(run(&turn, ticks(4.1...6)) == [])
        let actions = turn.handle(heard("Tosca.", 6.1, final: true, sure: sure, said: 3.4...3.7)) + run(&turn, ticks(6.2...7))
        #expect(actions.contains(.stopReply) == stops)
        #expect(actions.contains(.holdSpeaking(false)))
    }

    @Test func speechBesideTheCoughLeavesItToTheWords() {
        var turn = speaking()
        _ = run(&turn, sound(3.4...3.5, noise: 0.95, speech: 0.6))
        _ = turn.handle(heard("Roma", 4))
        #expect(run(&turn, ticks(4.1...5)) == [])
        #expect(turn.handle(heard("Roma.", 6, final: true, sure: 0.6, said: 3.4...3.7)).contains(.stopReply))
    }

    @Test func aCoughSomewhereElseSaysNothingOfTheWord() {
        var turn = speaking()
        _ = run(&turn, sound(1.0...1.5, noise: 0.95))
        _ = turn.handle(heard("Roma", 4))
        #expect(run(&turn, ticks(4.1...5)) == [])
    }

    // MARK: While it thinks, and while its text is still coming

    /// Your turn is sent; nothing of the reply yet.
    private func thinking() -> VoiceTurn {
        var turn = VoiceTurn(tuning: testTuning, language: .it, instanceName: "Tundra", chunker: { SpeechChunker(language: .it) })
        _ = turn.run(.start(at: 0), heard("Cosa ho domani", 0.8, final: true), .submit(at: 1), .tick(at: 3.9))
        precondition(turn.state == .thinking)
        return turn
    }

    /// The sound that fills a long wait comes back with the silence.
    private func isWaitingSound(_ action: VoiceAction) -> Bool { if case .waitingSound = action { true } else { false } }

    /// 30 of 35 interruptions in the record came while it was silent: there a cough stopped the reply being written.
    @Test(arguments: ["Ehm", "M", "mma"])
    func aNoiseWhileItThinksLeavesTheReplyAlone(noise: String) {
        var turn = thinking()
        let actions = turn.handle(heard(noise, 4)) + run(&turn, ticks(4.1...5))
        #expect(actions.filter { !isWaitingSound($0) } == [.holdSpeaking(true), .holdSpeaking(false)])
        #expect(turn.handle(heard(noise + ".", 6, final: true, sure: 0.5, said: 3.4...3.7)) == [])
        #expect(run(&turn, ticks(6.1...7)) == [])
        #expect(turn.state == .thinking)
        #expect(turn.takeSoundRows().map(\.kind) == [.resume])
    }

    @Test func aCoughWrittenAsAWordWhileItThinksLeavesTheReplyAlone() {
        var turn = thinking()
        _ = run(&turn, sound(3.4...3.5, noise: 0.95))
        #expect(turn.handle(heard("Tosca", 4)) == [.holdSpeaking(true)])
        #expect(run(&turn, ticks(4.1...5)).filter { !isWaitingSound($0) } == [.holdSpeaking(false)])
        #expect(turn.state == .thinking)
    }

    /// What is written meanwhile is spoken from its beginning, once, when the noise is over.
    @Test func theTextThatComesDuringANoiseIsSpokenAfterIt() {
        var turn = thinking()
        _ = turn.handle(heard("Ehm", 4))
        let coming = turn.handle(stream(.draft, 4.2, text: "Domani hai la riunione alle nove. Poi il pranzo con i colleghi. Altro."))
        let spoken = coming.compactMap { if case .speak(_, let text, _) = $0 { text } else { nil } }
        #expect(spoken == ["Domani hai la riunione alle nove.", "Poi il pranzo con i colleghi."])
        let after = run(&turn, ticks(4.3...5))
        #expect(after.contains(.holdSpeaking(false)))
        #expect(!after.contains(.stopReply))
        #expect(turn.handle(.speechStarted(id: 1, at: 5.1)).contains(.state(.speaking)))
    }

    /// Between two steps everything written was spoken, and more is to come.
    @Test func aNoiseBetweenTwoStepsLosesNothing() {
        var turn = speaking()
        _ = turn.run(stream(.stepEnd, 4), .speechFinished(id: 1, at: 9), .speechStarted(id: 2, at: 9), .speechFinished(id: 2, at: 10))
        #expect(turn.state == .speaking || turn.state == .thinking)
        let noise = turn.handle(heard("Ehm", 12)) + run(&turn, ticks(12.1...13))
        #expect(noise == [.holdSpeaking(true), .holdSpeaking(false)])
        let more = turn.handle(stream(.draft, 14, text: "Ho finito il controllo. Tutto a posto."))
        #expect(more.contains { if case .speak(_, "Ho finito il controllo.", _) = $0 { true } else { false } })
    }

    @Test func theReplyEndingDuringANoiseEndsTheHold() {
        var turn = thinking()
        _ = turn.handle(heard("Ehm", 4))
        let actions = turn.handle(stream(.end, 4.2))
        #expect(actions.contains(.holdSpeaking(false)))
        #expect(turn.state == .listening)
        #expect(!run(&turn, ticks(4.3...8)).contains { if case .send = $0 { true } else { false } })
    }

    @Test func aWordWhileItThinksStillStopsItAtOnce() {
        var turn = thinking()
        #expect(turn.handle(heard("Roma", 4)).contains(.stopReply))
        var hummed = thinking()
        #expect(hummed.handle(heard("Ehm Roma", 4)).contains(.stopReply))
    }

    // MARK: Codex review of the sound

    private func sends(_ actions: [VoiceAction]) -> Bool { actions.contains { if case .send = $0 { true } else { false } } }

    /// The reply ended during the hold: the cough, written down as a word, became a turn.
    @Test(arguments: [false, true])
    func aCoughIsNoTurnWhenTheReplyEndsMeanwhile(final: Bool) {
        var turn = thinking()
        _ = run(&turn, sound(3.4...3.5, noise: 0.95))
        _ = turn.handle(heard("Tosca", 4, final: final, sure: final ? 0.6 : nil))
        let actions = turn.handle(stream(.end, 4.2)) + run(&turn, ticks(4.3...9))
        #expect(!sends(actions))
        #expect(turn.state == .listening)
    }

    @Test(arguments: [VoiceInput.submit(at: 4.2), .captureReset, .mute(true, at: 4.2)])
    func aCoughIsNoTurnWhateverEndsTheHold(input: VoiceInput) {
        var turn = speaking()
        _ = run(&turn, sound(3.4...3.5, noise: 0.95))
        _ = turn.handle(heard("Tosca", 4))
        let actions = turn.handle(input) + run(&turn, ticks(4.3...8))
        #expect(actions == [.holdSpeaking(false)])
    }

    @Test func aStopRightBeforeMutingStopsIt() {
        var turn = speaking()
        _ = turn.handle(heard("stop", 4))
        #expect(turn.handle(.mute(true, at: 4.1)).contains(.stopReply))
    }

    /// A result without times for the word dismissed by its sound.
    @Test(arguments: [("Roma.", true), ("Roma invece", false)])
    func aDismissedWordWithoutTimesCanStillBeOne(text: String, final: Bool) {
        var turn = speaking()
        _ = run(&turn, sound(3.4...3.5, noise: 0.95))
        _ = turn.handle(heard("Roma", 4))
        _ = run(&turn, ticks(4.1...4.8))
        let actions = turn.handle(.transcript(TranscriptEvent(text: text, isFinal: final, at: 6, confidence: final ? 0.95 : nil)))
        #expect(actions.contains(.stopReply))
        #expect(actions.contains(.showTranscript(text)))
    }

    /// The cough was dismissed; its final result came without times, so nothing linked it to the cough and it stopped the speech.
    @Test(arguments: [nil, 3.4...3.7] as [ClosedRange<TimeInterval>?])
    func theFinalResultForADismissedCoughDoesNotStopIt(audio: ClosedRange<TimeInterval>?) {
        var turn = speaking()
        _ = run(&turn, sound(3.4...3.5, noise: 0.95))
        _ = turn.handle(heard("piove", 4))
        #expect(run(&turn, ticks(4.1...4.8)) == [.holdSpeaking(false)])
        let final = TranscriptEvent(text: "Piove.", isFinal: true, at: 6, audio: audio, confidence: 0.55)
        #expect(turn.handle(.transcript(final)) == [])
        #expect(run(&turn, ticks(6.1...7)) == [])
    }

    /// The speech ended while the cough held it: its final result is no turn of yours either, but a word is.
    @Test(arguments: [(0.55, false), (0.95, true)], [3.6, 4.1])
    func theFinalResultAfterTheReplyEnded(result: (sure: Double, yours: Bool), ended: Double) {
        var turn = speaking()
        _ = turn.handle(stream(.end, 3.95))
        _ = run(&turn, sound(3.4...3.5, noise: 0.95))
        _ = turn.handle(heard("piove", 4))
        _ = run(&turn, [.speechFinished(id: 1, at: ended), .speechFinished(id: 2, at: ended)])
        #expect(turn.state == .listening)
        let actions = turn.handle(heard("Piove.", 6, final: true, sure: result.sure, said: 3.4...3.7))
        #expect(actions.contains(.showTranscript("Piove.")) == result.yours)
        #expect((turn.state == .userTalking) == result.yours)
    }

    /// The word itself, said for real after the cough that was written as it.
    @Test(arguments: [nil, 3.4...6.6] as [ClosedRange<TimeInterval>?])
    func theSameWordSaidAfterTheCoughStopsIt(audio: ClosedRange<TimeInterval>?) {
        var turn = speaking()
        _ = run(&turn, sound(3.4...3.5, noise: 0.95))
        _ = turn.handle(heard("piove", 4))
        _ = run(&turn, ticks(4.1...4.8) + sound(6.2...6.3, noise: 0.05, speech: 0.9))
        let final = TranscriptEvent(text: "Piove.", isFinal: true, at: 7, audio: audio, confidence: 0.55)
        #expect(turn.handle(.transcript(final)).contains(.stopReply))
    }

    /// The transcriber changes its mind about the cough once the reply has ended.
    @Test func anotherSpellingOfTheCoughAfterTheReplyIsNoTurn() {
        var turn = speaking()
        _ = turn.handle(stream(.end, 3.95))
        _ = run(&turn, sound(3.4...3.5, noise: 0.95))
        _ = turn.handle(heard("piove", 4))
        _ = run(&turn, [.speechFinished(id: 1, at: 3.6), .speechFinished(id: 2, at: 3.6)])
        _ = turn.handle(heard("Pioveva", 5, said: 3.4...3.7))
        #expect(turn.state == .listening)
        _ = turn.handle(heard("Pioveva.", 6, final: true, sure: 0.55, said: 3.4...3.7))
        #expect(turn.state == .listening)
    }

    /// Said right after the last sentence and a cough, before the player told that it had ended.
    @Test(arguments: [true, false])
    func aWordRightAfterTheSpeechAndACoughIsYourTurn(timed: Bool) {
        var turn = speaking()
        _ = turn.handle(stream(.end, 3.95))
        _ = turn.handle(sound(3.5...3.5, noise: 0.95)[0])
        let words = timed ? [TranscriptEvent.Word(text: "piove", said: 4.1...4.35)] : []
        _ = turn.handle(heard("piove", 4.4, said: 3.5...4.4, words: words))
        _ = run(&turn, [.speechFinished(id: 1, at: 4), .speechFinished(id: 2, at: 4)])
        _ = turn.handle(sound(4.0...4.0, noise: 0.1, speech: 0.9)[0])
        #expect(turn.handle(heard("Piove.", 6, final: true, sure: 0.6, said: 3.5...4.4, words: words)).contains(.showTranscript("Piove.")))
        #expect(turn.state == .userTalking)
    }

    @Test func twoWordsHardlyHeardAreStillTwoWords() {
        var turn = speaking()
        #expect(turn.handle(heard("Roma invece", 4, final: true, sure: 0.3)).contains(.stopReply))
        var again = speaking()
        _ = run(&again, sound(3.4...3.5, noise: 0.95))
        _ = again.handle(heard("Roma", 4))
        _ = run(&again, ticks(4.1...4.8))
        #expect(again.handle(heard("Roma invece", 6, final: true, sure: 0.3, said: 3.4...4.2)).contains(.stopReply))
    }

    @Test func speechHeardAfterTheFinalResultTakesTheCoughBack() {
        var turn = speaking()
        _ = turn.handle(sound(3.4...3.4, noise: 0.95)[0])
        #expect(turn.handle(heard("Roma", 4, final: true, sure: 0.6)) == [.holdSpeaking(true)])
        _ = turn.handle(sound(3.5...3.5, noise: 0.1, speech: 0.8)[0])
        #expect(turn.handle(.tick(at: 4.1)).contains(.stopReply))
    }

    /// Measured: a word said clearly came with a confidence of 0.38, and the speech went on over it.
    @Test func aWordHardlyHeardThatSoundsLikeSpeechStopsIt() {
        var turn = speaking()
        _ = run(&turn, sound(3.4...3.5, noise: 0.1, speech: 0.9))
        #expect(turn.handle(heard("Piove.", 4, final: true, sure: 0.38)).contains(.stopReply))
        var unsure = speaking()
        #expect(unsure.handle(heard("Piove.", 4, final: true, sure: 0.38)) == [.holdSpeaking(true)])
    }

    /// The speech before the cough was its own voice, not the word the cough was written as.
    @Test func speechJustBeforeTheWordSaysNothingOfIt() {
        var turn = speaking()
        _ = turn.handle(sound(2.8...2.8, noise: 0.1, speech: 0.9)[0])
        let words = [TranscriptEvent.Word(text: "piove", said: 3.45...3.65)]
        #expect(turn.handle(heard("piove", 4, final: true, sure: 0.38, words: words)) == [.holdSpeaking(true)])
    }

    /// The result covers three seconds; the cough was at their beginning, the word at their end.
    @Test(arguments: [true, false])
    func aCoughLongBeforeTheWordInTheSameResultSaysNothing(timed: Bool) {
        var turn = speaking()
        _ = turn.handle(sound(1.0...1.0, noise: 0.95)[0])
        let words = timed ? [TranscriptEvent.Word(text: "Roma", said: 3.6...3.9)] : []
        #expect(turn.handle(heard("Roma", 4, final: true, sure: 0.7, said: 1.0...4.0, words: words)).contains(.stopReply))
    }

    @Test func withoutAutoSendANoiseIsForgottenAndAWordStops() {
        var turn = speaking(autoSend: false)
        _ = turn.handle(heard("Ehm", 4))
        #expect(run(&turn, ticks(4.1...5)) == [.holdSpeaking(false)])
        #expect(turn.handle(heard("Ehm no", 7, said: 3.4...6.7)).contains(.stopSpeaking))
        #expect(turn.handle(.submit(at: 8)).contains(.send(text: "no")))
    }

    @Test(arguments: ["m", "ehm", "mmh", "nna", "hum", "pfff"])
    func noises(word: String) { #expect(VoiceTurn.isNoise(word)) }
    @Test func aVowelIsAWordWhenOthersFollow() {
        #expect(VoiceTurn.afterNoise("e", in: "È vero", final: false) == "È vero")
        #expect(VoiceTurn.afterNoise("ehm", in: "Ehm, mmh.", final: true) == "")
    }
    @Test(arguments: ["no", "sì", "ma", "sei", "9", "roma", "ora", "io", "add", "alle"])
    func words(word: String) { #expect(!VoiceTurn.isNoise(word)) }
}
