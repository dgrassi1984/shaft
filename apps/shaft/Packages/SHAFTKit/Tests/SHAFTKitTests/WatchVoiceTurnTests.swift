import Foundation
import Testing
@testable import SHAFTKit

/// The watch's conversation (#475), driven by sound levels: 0.05 is a voice, 0.001 a quiet room.
struct WatchVoiceTurnTests {
    /// A turn and the time so far.
    private struct Talk {
        var turn = WatchVoiceTurn()
        var time: TimeInterval = 0

        /// `level` for `seconds`: what the turn did meanwhile.
        mutating func sound(_ level: Float, _ seconds: TimeInterval) -> [WatchVoiceTurn.Action] {
            (0..<Int((seconds / WatchVoiceTurn.frameS).rounded())).flatMap { _ in
                time += WatchVoiceTurn.frameS
                return turn.level(level, at: time)
            }
        }

        /// Say something, and have it understood.
        mutating func say(_ text: String) -> [WatchVoiceTurn.Action] {
            sound(0.05, 1) + sound(0.001, 2) + turn.heard(text)
        }

        /// The reply to it begins: `sentence` is being read.
        mutating func speaking(_ sentence: String) {
            _ = sound(0.001, 1) + say("Come sto?")
            turn.speaks(sentence)
        }
    }

    @Test func threeTurnsWithoutTouchingAnything() {
        var talk = Talk()
        _ = talk.sound(0.001, 1)
        for text in ["Che tempo fa?", "E domani?", "Grazie."] {
            #expect(talk.say(text) == [.begin, .finish, .send(text)])
            #expect(talk.turn.state == .waiting)
            talk.turn.speaks("Ecco.")
            #expect(talk.turn.state == .speaking)
            #expect(talk.sound(0.001, 1) == [])
            talk.turn.speechEnded()
            #expect(talk.turn.state == .listening)
        }
    }

    // MARK: The end of the conversation (#663, #664)

    @Test func whatYouWereSayingWhenItClosesIsStillYourTurn() {
        var talk = Talk()
        #expect(talk.turn.closed() == [])
        _ = talk.sound(0.001, 1) + talk.sound(0.05, 1)
        #expect(talk.turn.closed() == [.finish])
        #expect(talk.turn.heard("Mandala domani.") == [.send("Mandala domani.")])

        var understood = Talk()
        _ = understood.sound(0.001, 1) + understood.sound(0.05, 1) + understood.sound(0.001, 2)
        #expect(understood.turn.closed() == [])                 // its end was already sent
        #expect(understood.turn.heard("Mandala domani.") == [.send("Mandala domani.")])

        // You had gone on while the iPhone was still writing the first part down: it is one turn.
        var more = Talk()
        _ = more.sound(0.001, 1) + more.sound(0.05, 1) + more.sound(0.001, 2) + more.sound(0.05, 1)
        #expect(more.turn.closed() == [.goOn, .finish])
        #expect(more.turn.heard("Mandala domani, anzi oggi.") == [.send("Mandala domani, anzi oggi.")])
    }

    /// Bug (review of PR 667): a noise held the reply, you spoke while the iPhone was still writing it down, and End lost
    /// your words without a sign.
    @Test func whatYouSaidAfterANoiseWhenItClosesIsStillYourTurn() {
        var talk = Talk()
        talk.speaking("Domani piove tutto il giorno.")
        #expect(talk.sound(0.05, 0.3) == [.holdSpeech, .begin])
        #expect(talk.sound(0.001, 2) == [.finish])
        #expect(talk.sound(0.05, 1) == [])
        #expect(talk.turn.closed() == [.goOn, .finish])
        #expect(talk.turn.heard("Ehm, chiama il medico.") == [.stopSpeech, .send("Ehm, chiama il medico.")])
    }

    /// Bug (Codex review of PR 667): the reply's own words, then a cough or "basta", were sent as one message.
    @Test(arguments: ["Domani piove, ehm", "Domani piove. Basta", "Ehm, basta", "Domani piove? No, chiama il medico"])
    func itsOwnWordsBeforeYoursAreNotYours(heard: String) {
        var talk = Talk()
        talk.speaking("Domani piove tutto il giorno.")
        _ = talk.sound(0.05, 0.3) + talk.sound(0.001, 2) + talk.sound(0.05, 1)
        _ = talk.turn.closed()
        let sent = talk.turn.heard(heard).contains { if case .send = $0 { true } else { false } }
        #expect(sent == heard.hasSuffix("medico"))
    }

    @Test(arguments: ["", "Ehm", "Basta", "Domani piove"])
    func aCoughItsOwnVoiceOrStopWhenItClosesIsNoTurn(heard: String) {
        var talk = Talk()
        talk.speaking("Domani piove tutto il giorno.")
        #expect(talk.sound(0.05, 0.3) == [.holdSpeech, .begin])
        #expect(talk.turn.closed() == [.finish])
        #expect(!talk.turn.heard(heard).contains { if case .send = $0 { true } else { false } })
    }

    @Test func aGoodbyeClosesItOnceHeard() {
        var talk = Talk()
        talk.speaking("Buonanotte.")
        #expect(talk.sound(0.001, 3) == [])
        talk.turn.speechEnded(goodbye: true)
        #expect(talk.sound(0.001, 1) == [])
        #expect(talk.sound(0.001, 1) == [.close])

        var other = Talk()
        other.speaking("Ecco.")
        other.turn.speechEnded()
        #expect(other.sound(0.001, 10) == [])
    }

    @Test func sayingSomethingOverTheGoodbyeOrAfterItKeepsItOpen() {
        var over = Talk()
        over.speaking("Buonanotte, a domani.")
        #expect(over.sound(0.05, 1) == [.holdSpeech, .begin])
        over.turn.speechEnded(goodbye: true)                    // it was read to its end while you talked
        #expect(over.sound(0.001, 2) == [.finish])
        #expect(over.turn.heard("Aspetta, un'altra cosa") == [.stopSpeech, .send("Aspetta, un'altra cosa")])
        over.turn.speaks("Dimmi.")
        over.turn.speechEnded()
        #expect(over.sound(0.001, 10) == [])

        var after = Talk()
        after.speaking("Buonanotte.")
        after.turn.speechEnded(goodbye: true)
        _ = after.sound(0.001, 0.8)
        #expect(after.say("Aspetta") == [.begin, .finish, .send("Aspetta")])
        #expect(after.sound(0.001, 10) == [])
        after.turn.speaks("Dimmi.")
        after.turn.speechEnded()
        #expect(after.sound(0.001, 10) == [])
    }

    @Test func aCoughAfterTheGoodbyeOnlyPutsTheCloseOff() {
        var talk = Talk()
        talk.speaking("Buonanotte.")
        talk.turn.speechEnded(goodbye: true)
        _ = talk.sound(0.001, 0.8)
        #expect(talk.sound(0.05, 0.4) + talk.sound(0.001, 2) == [.begin, .finish])
        #expect(talk.turn.heard("") == [])
        #expect(talk.sound(0.001, 0.1) == [.close])
    }

    /// The watch target does not compile VoiceTuning, so the number is written twice.
    @Test func aTurnEndsAsOnTheIPhone() {
        #expect(WatchVoiceTurn.endpoint == VoiceTuning().endpointS)
    }

    @Test func aPauseToThinkDoesNotEndTheTurn() {
        var talk = Talk()
        _ = talk.sound(0.001, 1)
        #expect(talk.sound(0.05, 1) == [.begin])
        #expect(talk.sound(0.001, 1.2) == [])
        #expect(talk.sound(0.05, 1) == [])
        #expect(talk.sound(0.001, 1.6) == [.finish])
    }

    @Test func aClickIsNoTurn() {
        var talk = Talk()
        #expect(talk.sound(0.001, 1) + talk.sound(0.3, 0.06) + talk.sound(0.001, 1) + talk.sound(0.3, 0.06)
            + talk.sound(0.001, 1) == [])
        #expect(talk.turn.state == .listening)
    }

    @Test func nothingUnderstoodListensAgain() {
        var talk = Talk()
        _ = talk.sound(0.001, 1)
        for text in [nil, "", " … "] as [String?] {
            _ = talk.sound(0.05, 1) + talk.sound(0.001, 2)
            #expect(talk.turn.heard(text) == [])
            #expect(talk.turn.state == .listening)
        }
    }

    /// The reply is silent from the first moment, and is given up once what you said is known.
    @Test func yourVoiceOverTheReplyStopsIt() {
        var talk = Talk()
        talk.speaking("Domani piove tutto il giorno.")
        #expect(talk.sound(0.05, 0.3) == [.holdSpeech, .begin])
        #expect(talk.sound(0.05, 0.6) == [])
        #expect(talk.sound(0.001, 2) == [.finish])
        #expect(talk.turn.heard("E dopodomani?") == [.stopSpeech, .send("E dopodomani?")])
    }

    /// Issue 543: a cough or a laugh longer than 0.3 s stopped the reply for good before it was known to be one.
    @Test(arguments: ["", "Ehm.", "Mmh"])
    func aLongCoughOverTheReplyLetsItGoOn(heard: String) {
        var talk = Talk()
        talk.speaking("Domani piove tutto il giorno.")
        #expect(talk.sound(0.05, 1.2) == [.holdSpeech, .begin])
        #expect(talk.sound(0.001, 2) == [.finish])
        #expect(talk.turn.heard(heard) == [.resumeSpeech])
        #expect(talk.turn.state == .speaking)
        #expect(talk.sound(0.05, 0.3) == [.holdSpeech, .begin])       // and it still hears you as before
    }

    /// You begin to talk while the cough before is transcribed: the reply stays silent and all of it is taken.
    @Test func aVoiceWhileTheCoughIsTranscribedKeepsTheReplySilent() {
        var talk = Talk()
        talk.speaking("Domani piove tutto il giorno.")
        _ = talk.sound(0.05, 1.2) + talk.sound(0.001, 2)
        #expect(talk.sound(0.05, 1) == [])
        #expect(talk.turn.before > WatchVoiceTurn.preRoll + 0.9)
        #expect(talk.turn.heard("Ehm") == [.begin])
        #expect(talk.turn.state == .hearing)
        #expect(talk.sound(0.05, 0.5) + talk.sound(0.001, 2) == [.finish])
        #expect(talk.turn.before == WatchVoiceTurn.preRoll)
        #expect(talk.turn.heard("E dopodomani?") == [.stopSpeech, .send("E dopodomani?")])
    }

    @Test func aWordJustBegunWhenTheCoughIsKnownKeepsTheReplySilent() {
        var talk = Talk()
        talk.speaking("Domani piove tutto il giorno.")
        _ = talk.sound(0.05, 1.2) + talk.sound(0.001, 2) + talk.sound(0.05, 0.1)
        #expect(talk.turn.heard("Ehm") == [.begin])
        #expect(talk.sound(0.05, 0.2) + talk.sound(0.001, 2) == [.finish])
        #expect(talk.turn.heard("No") == [.stopSpeech, .send("No")])
    }

    @Test func aClickWhileTheCoughIsTranscribedIsNoVoice() {
        var talk = Talk()
        talk.speaking("Domani piove tutto il giorno.")
        _ = talk.sound(0.05, 1.2) + talk.sound(0.001, 2) + talk.sound(0.05, 0.1) + talk.sound(0.001, 1)
        #expect(talk.turn.heard("Ehm") == [.resumeSpeech])
    }

    @Test(arguments: [("No", [WatchVoiceTurn.Action.stopSpeech, .send("No")]), ("Stop", [.stopSpeech])])
    func aShortCommandIsNotThePieceOfAPlayedWord(word: String, expected: [WatchVoiceTurn.Action]) {
        var talk = Talk()
        talk.speaking("Nobody is stopping you.")
        _ = talk.sound(0.05, 0.4) + talk.sound(0.001, 0.8)
        #expect(talk.turn.heard(word) == expected)
    }

    /// The transcription failed: it may have been you, so the reply does not talk over you again.
    @Test func whatCouldNotBeTranscribedStopsTheReply() {
        var talk = Talk()
        talk.speaking("Domani piove tutto il giorno.")
        _ = talk.sound(0.05, 1.2) + talk.sound(0.001, 2)
        #expect(talk.turn.heard(nil) == [.stopSpeech])
        #expect(talk.turn.state == .listening)
    }

    /// You may repeat what it just said: what goes on after the hold is yours whatever the words.
    @Test func repeatingItsWordsIsStillAnInterruption() {
        var talk = Talk()
        talk.speaking("Domani piove tutto il giorno.")
        _ = talk.sound(0.05, 1) + talk.sound(0.001, 2)
        #expect(talk.turn.heard("Domani piove") == [.stopSpeech, .send("Domani piove")])
    }

    /// #418 on the watch: its own voice in the microphone ends when the reply is held. The reply goes on, nothing is
    /// sent, and the same loudness does not hold it again.
    @Test(arguments: ["domani piove tut", "Piove tutto", nil])
    func itsOwnVoiceNeverBecomesATurn(heard: String?) {
        var talk = Talk()
        talk.speaking("Domani piove tutto il giorno.")
        #expect(talk.sound(0.02, 0.3) == [.holdSpeech, .begin])
        #expect(talk.sound(0.001, 0.8) == [.finish])
        #expect(talk.turn.heard(heard) == [.resumeSpeech])
        #expect(talk.turn.state == .speaking)
        #expect(talk.sound(0.02, 1) == [])
        #expect(talk.sound(0.1, 0.3) == [.holdSpeech, .begin])
    }

    /// The leak is often the end of the last sentence: the reply may be over before its words are known.
    @Test(arguments: [0.1, 0.8])
    func itsOwnVoiceIsNoTurnWhenTheReplyEndsMeanwhile(after: TimeInterval) {
        var talk = Talk()
        talk.speaking("Domani piove tutto il giorno.")
        _ = talk.sound(0.02, 0.3) + talk.sound(0.001, after)
        talk.turn.speechEnded()
        _ = talk.sound(0.001, 0.8)
        #expect(talk.turn.heard("tutto il giorno") == [.resumeSpeech])
        #expect(talk.turn.state == .listening)
        #expect(talk.say("E dopodomani?") == [.begin, .finish, .send("E dopodomani?")])
    }

    /// Over the reply they stop it; on your own turn they are what you say.
    @Test func aStopWordOnYourTurnIsSent() {
        var talk = Talk()
        _ = talk.sound(0.001, 1)
        #expect(talk.say("Basta") == [.begin, .finish, .send("Basta")])
    }

    @Test func aShortWordOfYoursInterrupts() {
        var talk = Talk()
        talk.speaking("Domani piove tutto il giorno.")
        _ = talk.sound(0.05, 0.4) + talk.sound(0.001, 0.8)
        #expect(talk.turn.heard("Aspetta") == [.stopSpeech, .send("Aspetta")])
    }

    @Test(arguments: ["Basta.", "Stop!"])
    func aStopWordOnlyStops(word: String) {
        var talk = Talk()
        talk.speaking("Domani piove tutto il giorno.")
        _ = talk.sound(0.05, 0.4) + talk.sound(0.001, 0.8)
        #expect(talk.turn.heard(word) == [.stopSpeech])
        #expect(talk.turn.state == .listening)
    }

    @Test func whatIsSaidWhileItThinksIsNotATurn() {
        var talk = Talk()
        _ = talk.sound(0.001, 1) + talk.say("Che tempo fa?")
        #expect(talk.sound(0.05, 3) == [])
        #expect(talk.turn.state == .waiting)
    }

    @Test func aTurnThatFailedListensAgain() {
        var talk = Talk()
        _ = talk.sound(0.001, 1) + talk.say("Che tempo fa?")
        talk.turn.speechEnded()
        #expect(talk.turn.state == .listening)
    }

    /// Issue 557: a call, or watchOS taking the microphone, once lost what was being said and what was being written down.
    @Test func aSoundTakenAwayKeepsWhatWasSaid() {
        var talk = Talk()
        _ = talk.sound(0.001, 1) + talk.sound(0.05, 1)
        #expect(talk.turn.soundLost() == [])
        #expect(talk.turn.state == .hearing)
        #expect(talk.sound(0.05, 1) == [])
        #expect(talk.sound(0.001, 1.6) == [.finish])
        #expect(talk.turn.soundLost() == [])
        #expect(talk.turn.heard("Che tempo fa?") == [.send("Che tempo fa?")])
        #expect(talk.turn.soundLost() == [])
        #expect(talk.turn.state == .waiting)             // its reply still comes
    }

    /// The sound opens again by itself: the reply being read, and a turn already said, go on.
    @Test func aMomentWithoutSoundKeepsTheReplyAndWhatWasSaid() {
        var talk = Talk()
        talk.speaking("Domani piove tutto il giorno.")
        #expect(talk.turn.soundBroke() == [])
        #expect(talk.turn.state == .speaking)
        talk.turn.speechEnded()
        _ = talk.sound(0.001, 1) + talk.sound(0.05, 1) + talk.sound(0.001, 2)
        #expect(talk.turn.soundBroke() == [])
        #expect(talk.turn.heard("E domani?") == [.send("E domani?")])
        #expect(talk.turn.soundBroke() == [])
        #expect(talk.turn.state == .waiting)
    }

    @Test func aMomentWithoutSoundGoesOnWithWhatIsBeingSaid() {
        var talk = Talk()
        _ = talk.sound(0.001, 1) + talk.sound(0.05, 1) + talk.sound(0.001, 1)
        #expect(talk.turn.soundBroke() == [])
        #expect(talk.sound(0.001, 1) == [])                     // the pause is counted anew
        #expect(talk.sound(0.05, 1) == [])
        #expect(talk.sound(0.001, 1.6) == [.finish])
    }

    @Test func aMomentWithoutSoundOverTheReplyStopsItAndDropsOnlyADoubt() {
        var talk = Talk()
        talk.speaking("Domani piove tutto il giorno.")
        _ = talk.sound(0.05, 0.3)
        #expect(talk.turn.soundBroke() == [.stopSpeech, .drop])
        #expect(talk.turn.state == .listening)
        talk = Talk()
        talk.speaking("Domani piove tutto il giorno.")
        #expect(talk.sound(0.05, 1) == [.holdSpeech, .begin])
        #expect(talk.turn.soundBroke() == [.stopSpeech])
        #expect(talk.turn.state == .hearing)
    }

    // MARK: - The iPhone does not answer (issue 557: the wrist goes down and only a fragment is sent)

    @Test func whileTheIPhoneIsSilentAPauseEndsNothing() {
        var talk = Talk()
        _ = talk.sound(0.001, 1) + talk.sound(0.05, 1)
        #expect(talk.turn.phoneSilent().kept)
        #expect(talk.sound(0.001, 5) + talk.sound(0.05, 1) + talk.sound(0.001, 5) == [])
        #expect(talk.turn.state == .hearing)
        talk.turn.phoneAnswered()
        #expect(talk.sound(0.001, 0.1) == [.finish])
    }

    @Test func whatYouGoOnSayingBelongsToTheTurnThatDidNotGetThere() {
        // The voice came before it was known that the iPhone is silent, or after.
        for before in [true, false] {
            var talk = Talk()
            _ = talk.sound(0.001, 1) + talk.sound(0.05, 1)
            #expect(talk.sound(0.001, 1.6) == [.finish])
            if before {
                #expect(talk.sound(0.05, 1) == [])
                #expect(talk.turn.phoneSilent().actions == [.goOn])
            } else {
                #expect(talk.turn.phoneSilent().actions == [])
                #expect(talk.sound(0.05, 1) == [.goOn])
            }
            #expect(talk.turn.state == .hearing)
            talk.turn.phoneAnswered()
            #expect(talk.sound(0.001, 1.6) == [.finish])
            #expect(talk.turn.heard("Tutto quanto.") == [.send("Tutto quanto.")])
        }
    }

    @Test func aTurnAsLongAsItCanBeSaysThatNothingMoreIsKept() {
        var talk = Talk()
        _ = talk.sound(0.001, 1) + talk.sound(0.05, 1)
        _ = talk.turn.phoneSilent()
        #expect(!talk.turn.stuck)
        #expect(talk.sound(0.05, WatchVoiceTurn.longest) == [.finish])
        #expect(talk.turn.stuck)
        #expect(talk.sound(0.05, 2) == [])
        talk.turn.phoneAnswered()
        #expect(!talk.turn.stuck)
    }

    /// A cough over the reply does not hold it until the iPhone is back.
    @Test func aDoubtOverTheReplyIsNotKeptForASilentIPhone() {
        var talk = Talk()
        talk.speaking("Domani piove tutto il giorno.")
        #expect(talk.sound(0.05, 0.3) + talk.sound(0.001, 0.8) == [.holdSpeech, .begin, .finish])
        #expect(!talk.turn.phoneSilent().kept)
        #expect(talk.turn.heard(nil) == [.resumeSpeech])
    }

    /// The retry brings the words back just as you begin to go on.
    @Test func wordsThatComeBackWhileYouGoOnAreNotAll() {
        var talk = Talk()
        _ = talk.sound(0.001, 1) + talk.sound(0.05, 1) + talk.sound(0.001, 1.6)
        #expect(talk.turn.phoneSilent().actions == [])
        #expect(talk.sound(0.05, 0.08) == [])
        #expect(talk.turn.wordsBack() == [.goOn])
        #expect(talk.turn.state == .hearing)
        // A click a while ago is no beginning.
        talk = Talk()
        _ = talk.sound(0.001, 1) + talk.sound(0.05, 1) + talk.sound(0.001, 1.6)
        _ = talk.turn.phoneSilent()
        #expect(talk.sound(0.05, 0.08) + talk.sound(0.001, 1) == [])
        #expect(talk.turn.wordsBack() == [])
    }

    /// You went on, the sound broke off, and only then was it known that the iPhone is silent.
    @Test func aBrokenSoundKeepsWhatYouWentOnSaying() {
        for lost in [true, false] {
            var talk = Talk()
            _ = talk.sound(0.001, 1) + talk.sound(0.05, 1) + talk.sound(0.001, 1.6) + talk.sound(0.05, 1)
            #expect((lost ? talk.turn.soundLost() : talk.turn.soundBroke()) == [])
            #expect(talk.turn.phoneSilent().actions == [.goOn])
        }
    }

    @Test func aCoughCutByABrokenSoundIsStillNoTurn() {
        var talk = Talk()
        talk.speaking("Domani piove tutto il giorno.")
        #expect(talk.sound(0.05, 1.2) == [.holdSpeech, .begin])
        #expect(talk.turn.soundBroke() == [.stopSpeech])
        #expect(talk.sound(0.001, 1.6) == [.finish])
        #expect(talk.turn.heard("Ehm.") == [.resumeSpeech])
        #expect(talk.turn.state == .listening)
    }

    @Test func aFullTurnKeepsNoMoreSoundEither() {
        var talk = Talk()
        _ = talk.sound(0.001, 1) + talk.sound(0.05, 1)
        _ = talk.turn.phoneSilent()
        _ = talk.sound(0.05, WatchVoiceTurn.longest) + talk.sound(0.05, 60)
        #expect(talk.turn.before == WatchVoiceTurn.preRoll)
    }

    @Test func aRefusedTurnIsYourTurnAgain() {
        var talk = Talk()
        _ = talk.sound(0.001, 1) + talk.sound(0.05, 1)
        #expect(talk.turn.refused() == [.drop])
        #expect(talk.turn.state == .listening)
    }

    /// Without echo cancellation the reply fills the microphone: it is never a turn, nor is its last echo.
    @Test func withoutEchoCancellationTheReplyIsNotHeard() {
        var talk = Talk()
        talk.turn.hearsOverReply = false
        talk.speaking("Domani piove tutto il giorno.")
        #expect(talk.sound(0.3, 5) == [])
        #expect(talk.turn.deaf)
        #expect(talk.turn.state == .speaking)
        talk.turn.speechEnded()
        #expect(talk.sound(0.3, 0.2) + talk.sound(0.001, 1) == [])
        #expect(talk.say("E dopodomani?") == [.begin, .finish, .send("E dopodomani?")])
    }
}

/// The Watch conversation that stopped a second after each Resume (2026-12-25): one stop of the engine, which the system
/// makes whenever a format moves, was taken for the end when the first attempt to start it again failed.
struct WatchSoundRecoveryTests {
    @Test func aStopRightAfterOpeningOpensAgainAndDoesNotPause() {
        var recovery = WatchSoundRecovery()
        #expect(recovery.lost(.stopped, open: 0.8) == .open(after: 0))
        #expect(recovery.lost(.failed) == .open(after: 0.3))
        #expect(recovery.lost(.failed) == .open(after: 0.6))
        #expect(recovery.echoCancelled)
    }

    /// Also when every opening succeeds and stops a second later: no endless loop, and no Resume before the other way
    /// was tried.
    @Test(arguments: [WatchSoundRecovery.Loss.stopped, .silent, .reset, .failed])
    func whatDoesNotStayOpenGoesOnWithoutEchoCancellationThenPauses(loss: WatchSoundRecovery.Loss) {
        var recovery = WatchSoundRecovery()
        let tries = WatchSoundRecovery.waits.count
        for _ in 0..<tries {
            #expect(recovery.lost(loss, open: 0.5) != .pause)
            #expect(recovery.echoCancelled)
        }
        for _ in 0..<tries {
            #expect(recovery.lost(loss, open: 0.5) != .pause)
            #expect(!recovery.echoCancelled)
        }
        #expect(recovery.lost(loss, open: 0.5) == .pause)
        recovery.again()
        #expect(recovery.lost(loss, open: 0.5) == .open(after: 0))
        #expect(!recovery.echoCancelled)
    }

    @Test func soundThatStayedOpenStartsCountingAgain() {
        var recovery = WatchSoundRecovery()
        for _ in 0..<50 { #expect(recovery.lost(.stopped, open: 20) == .open(after: 0)) }
        #expect(recovery.echoCancelled)
    }

    @Test func aCallPauses() {
        var recovery = WatchSoundRecovery()
        #expect(recovery.lost(.interrupted, open: 40) == .pause)
        #expect(recovery.echoCancelled)
    }

    /// It may be a call, so it is not taken back; but Resume must not end the same way.
    @Test func takenAsSoonAsItOpensTheNextOpeningIsPlain() {
        var recovery = WatchSoundRecovery()
        #expect(recovery.lost(.interrupted, open: 0.8) == .pause)
        #expect(!recovery.echoCancelled)
    }

    /// Stopping every few seconds is not staying open.
    @Test func stoppingEveryFourSecondsGivesUpEchoCancellation() {
        var recovery = WatchSoundRecovery()
        for _ in 0...WatchSoundRecovery.waits.count { _ = recovery.lost(.stopped, open: 4) }
        #expect(!recovery.echoCancelled)
    }

    @Test func aReportCrossesToTheIPhone() {
        let report = WatchSoundReport(loss: .failed, code: -10875, openMs: 800, tries: 2, echoCancelled: false, rate: 48_000,
                                      paused: true)
        #expect(WatchSoundReport(report.dictionary) == report)
        #expect(WatchSoundReport(["op": "voice"]) == nil)
        #expect(WatchVoicePart(report.dictionary) == nil)
    }
}

struct TimeStretchTests {
    private let rate = 24_000.0

    private func tone(_ hz: Double, seconds: Double) -> [Float] {
        (0..<Int(rate * seconds)).map { Float(sin(2 * .pi * hz * Double($0) / rate)) * 0.5 }
    }

    /// Upward zero crossings a second: the pitch of a tone.
    private func pitch(_ samples: [Float]) -> Double {
        let up = zip(samples, samples.dropFirst()).filter { $0 < 0 && $1 >= 0 }.count
        return Double(up) / (Double(samples.count) / rate)
    }

    @Test(arguments: [0.75, 1.25, 2.0])
    func theLengthChangesAndThePitchDoesNot(speed: Double) {
        let out = TimeStretch.stretch(tone(200, seconds: 2), speed: speed, rate: rate)
        #expect(abs(Double(out.count) / rate - 2 / speed) < 0.05)
        #expect(abs(pitch(out) - 200) < 4)
        #expect(out.allSatisfy { abs($0) <= 0.51 })
        // No clicks: no step larger than the tone's own.
        #expect(zip(out, out.dropFirst()).allSatisfy { abs($0 - $1) < 0.06 })
    }

    @Test func normalSpeedAndShortSoundsAreLeftAlone() {
        let sound = tone(200, seconds: 1)
        #expect(TimeStretch.stretch(sound, speed: 1, rate: rate) == sound)
        #expect(TimeStretch.stretch([0.1, 0.2], speed: 1.5, rate: rate) == [0.1, 0.2])
    }
}
