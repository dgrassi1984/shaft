import Foundation
import Testing
@testable import SHAFTKit

// What was heard of a reply when it is cut (issue 417), and its own voice told from yours (issue 418). Invented text.

private let reply = "3f0c9e21a4b7d658"

private func draft(_ text: String, _ at: TimeInterval, _ id: String = reply) -> VoiceInput {
    .stream(ChatStreamEvent(seq: 0, type: .draft, reply: id, text: text), at: at)
}
private func stepEnd(_ at: TimeInterval) -> VoiceInput {
    .stream(ChatStreamEvent(seq: 0, type: .stepEnd, reply: reply, answer: true), at: at)
}
private func ended(_ at: TimeInterval) -> VoiceInput {
    .stream(ChatStreamEvent(seq: 0, type: .end, reply: reply), at: at)
}
private func heard(_ text: String, _ audio: ClosedRange<TimeInterval>, final: Bool = false, late: TimeInterval = 0.4,
                   words: [TranscriptEvent.Word] = []) -> VoiceInput {
    .transcript(TranscriptEvent(text: text, isFinal: final, at: audio.upperBound + late, audio: audio, words: words))
}

/// The real chunker, a turn already sent at 1.
private func asked(_ language: VoiceLanguage = .it) -> VoiceTurn {
    var turn = VoiceTurn(tuning: testTuning, language: language, instanceName: "Tundra",
                         chunker: { SpeechChunker(language: language) })
    _ = turn.run(.start(at: 0), heard("Cosa ho domani", 0.1...0.8, final: true), .submit(at: 1))
    precondition(turn.state == .thinking)
    return turn
}

struct VoiceHeardTests {
    @Test func theSourcesOfTheSentencesAreTheTextItself() {
        let text = "# Domani\n\nHai **tre** impegni: il dott. Neri, poi [la nota](https://example.com).\n\n1. Alle nove.\n2. Alle 9.30!\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n```\nx\n```\nFine 👋"
        for size in [1, 3, 7, 1000] {
            var chunker = SpeechChunker(language: .it)
            var sources: [String] = [], sentences: [String] = []
            var rest = Substring(text)
            while !rest.isEmpty {
                sentences += chunker.feed(String(rest.prefix(size)))
                sources += chunker.sources
                rest = rest.dropFirst(size)
            }
            sentences += chunker.finish()
            sources += chunker.sources
            #expect(sources.count == sentences.count)
            #expect(sources.joined() == text, "cut every \(size)")
        }
    }

    /// Issue 417: the answer was whole when it was talked over, and the server was told nothing.
    @Test func talkingOverAFinishedReplySaysWhatWasPlayedNotWhatWasQueued() {
        var turn = asked()
        _ = turn.run(draft("Uno **due** tre. Quattro cinque sei sette. Otto nove dieci.", 2), stepEnd(2.1), ended(2.2),
                     .speechStarted(id: 1, at: 3), .speechFinished(id: 1, at: 4), .speechStarted(id: 2, at: 4))
        let actions = turn.run(heard("aspetta un attimo", 4.2...5))
        #expect(actions.contains(.stopSpeaking))
        #expect(!actions.contains(.stopReply))
        #expect(turn.takeCut(position: SpeechPosition(id: 2, fraction: 0.6)).replies == [
            HeardReply(reply: reply, why: .speech, heard: "Uno **due** tre.", cut: " Quattro cinque sei sette.",
                       cutHeard: " Quattro cinque")])
        #expect(turn.takeCut(position: nil).replies.isEmpty)
    }

    /// The output is ahead of its callbacks: a sentence it has finished counts though nobody was told yet.
    @Test func theOutputsPositionWinsOverLateCallbacks() {
        var turn = asked()
        _ = turn.run(draft("Uno due. Tre quattro. Cinque sei.", 2), stepEnd(2.1), .speechStarted(id: 1, at: 3),
                     heard("aspetta un attimo", 3.2...4))
        let cut = turn.takeCut(position: SpeechPosition(id: 3, fraction: nil)).replies
        #expect(cut.map(\.heard) == ["Uno due. Tre quattro."])
        #expect(cut.map(\.cut) == [" Cinque sei."])
        #expect(cut.map(\.cutHeard) == [""])
    }

    @Test func whatWasSaidBeforeAToolIsKeptApart() {
        var turn = asked()
        _ = turn.run(draft("Guardo il calendario.", 2), stepEnd(2.1), draft("Hai due impegni. Il primo è alle nove.", 5),
                     stepEnd(5.1), .speechStarted(id: 1, at: 3), .speechFinished(id: 1, at: 4),
                     .speechStarted(id: 2, at: 6), .speechFinished(id: 2, at: 7), .speechStarted(id: 3, at: 7),
                     heard("aspetta un attimo", 7.2...8))
        #expect(turn.takeCut(position: nil).replies == [
            HeardReply(reply: reply, why: .speech, before: "Guardo il calendario.", heard: "Hai due impegni.",
                       cut: " Il primo è alle nove.")])
    }

    @Test func aReplyHeardWholeIsNotCutAndOneNotHeardAtAllSaysSo() {
        var turn = asked()
        _ = turn.run(draft("Uno due.", 2), stepEnd(2.1), ended(2.2), .speechStarted(id: 1, at: 3), .speechFinished(id: 1, at: 4))
        #expect(turn.takeCutAtEnd(position: nil).isEmpty)
        var other = asked()
        _ = other.run(draft("Uno due", 2), heard("aspetta", 2.2...2.6))
        #expect(other.takeCut(position: nil).replies == [HeardReply(reply: reply, why: .speech)])
    }

    @Test func stopAndTheEndSayWhy() {
        var turn = asked()
        _ = turn.run(draft("Uno due. Tre quattro.", 2), stepEnd(2.1), .speechStarted(id: 1, at: 3),
                     heard("Basta.", 3.5...4, final: true))
        #expect(turn.takeCut(position: nil).replies.map(\.why) == [.stop])
        var closing = asked()
        _ = closing.run(draft("Uno due. Tre quattro.", 2), stepEnd(2.1), .speechStarted(id: 1, at: 3), .speechFinished(id: 1, at: 4))
        #expect(closing.takeCutAtEnd(position: nil) == [HeardReply(reply: reply, why: .end, heard: "Uno due.")])
    }

    @Test func partOfASentenceIsWholeWordsNeverMoreThanWasPlayed() {
        let words = { SpokenRecord.words(of: " Quattro cinque sei.", upTo: $0) }
        #expect(words(0) == "")
        #expect(words(0.3) == "")
        #expect(words(0.5) == " Quattro")
        #expect(words(0.99) == " Quattro cinque")
        #expect(words(1) == " Quattro cinque sei.")
        // A link's address is not said: half of what is said here is "Uno due".
        let link = "Uno due [tre](https://example.com/a/very/long/address/of/a/page) quattro."
        #expect(SpokenRecord.words(of: link, upTo: 0.5) == "Uno due")
    }

    /// Its finish is still on its way when the speech is cut before the next sentence began: heard whole.
    @Test func aSentenceJustFinishedIsNotTheOneCut() {
        var turn = asked()
        _ = turn.run(draft("Uno due. Tre quattro.", 2), stepEnd(2.1), .speechStarted(id: 1, at: 3))
        #expect(turn.takeCutAtEnd(position: SpeechPosition(id: 1, fraction: 1)) == [
            HeardReply(reply: reply, why: .end, heard: "Uno due.")])
        var whole = asked()
        _ = whole.run(draft("Uno due.", 2), stepEnd(2.1), ended(2.2), .speechStarted(id: 1, at: 3))
        #expect(whole.takeCutAtEnd(position: SpeechPosition(id: 1, fraction: 1)).isEmpty)
    }

    /// The engine stopped, or the speech stopped coming: that sentence ended without being heard whole.
    @Test func nothingAfterASentenceNotPlayedWholeCountsAsHeard() {
        var turn = asked()
        _ = turn.run(draft("Uno due. Tre quattro. Cinque sei. Sette otto.", 2), stepEnd(2.1),
                     .speechStarted(id: 1, at: 3), .speechFinished(id: 1, at: 4), .speechStarted(id: 2, at: 4),
                     .speechFinished(id: 2, at: 5), .speechStarted(id: 3, at: 5))
        #expect(turn.takeCutAtEnd(position: SpeechPosition(id: 3, fraction: 0.9, lost: [2])) == [
            HeardReply(reply: reply, why: .end, heard: "Uno due.", cut: " Tre quattro.")])
    }

    /// Nobody talked over it, but its sound broke off: said before the next turn, once.
    @Test func aReplyWhoseSoundBrokeOffIsToldBeforeTheNextTurn() {
        var turn = asked()
        _ = turn.run(draft("Uno due. Tre quattro.", 2), stepEnd(2.1), ended(2.2), .speechStarted(id: 1, at: 3),
                     .speechFinished(id: 1, at: 4), .speechStarted(id: 2, at: 4), .speechFinished(id: 2, at: 5))
        #expect(turn.takeLost([]).isEmpty)
        #expect(turn.takeLost([2]) == [HeardReply(reply: reply, why: .sound, heard: "Uno due.", cut: " Tre quattro.")])
        #expect(turn.takeLost([2]).isEmpty)
    }

    /// Cut after what it said before a tool, with the answer queued and not begun: nothing of the answer was heard.
    @Test func aStepNotBegunIsNotHeard() {
        var turn = asked()
        _ = turn.run(draft("Guardo il calendario.", 2), stepEnd(2.1), .speechStarted(id: 1, at: 3),
                     .speechFinished(id: 1, at: 4), draft("Hai due impegni.", 5), stepEnd(5.1))
        #expect(turn.takeCutAtEnd(position: SpeechPosition(id: 1, fraction: 1)) == [
            HeardReply(reply: reply, why: .end, before: "Guardo il calendario.")])
    }
}

struct VoiceEchoTests {
    private let sentence = "Domani hai la riunione con il gruppo alle nove, poi il pranzo con i colleghi."

    /// Speaking `sentence` since 3; a character takes 0.07 s, so "la riunione" is played at about 3.8 to 4.6.
    private func speaking() -> VoiceTurn {
        var turn = asked()
        _ = turn.run(draft(sentence + " Altro da dire.", 2), stepEnd(2.1), .speechStarted(id: 1, at: 3))
        precondition(turn.state == .speaking)
        return turn
    }

    /// Issue 418: two words of its own were enough to stop it.
    @Test func itsOwnWordsWhileTheyArePlayedStopNothing() {
        var turn = speaking()
        #expect(turn.run(heard("hai la riunione", 3.4...4.6), heard("hai la riunione con il gruppo", 3.4...5.6),
                         heard("Hai la riunione con il gruppo alle nove.", 3.4...6.6, final: true),
                         .tick(at: 9)) == [])
        #expect(turn.state == .speaking)
        #expect(turn.takeSoundRows().map(\.kind) == [.echo])
    }

    @Test func oneWordMisheardInALongLeakIsStillItsOwnVoice() {
        var turn = speaking()
        #expect(turn.run(heard("la riunione col gruppo alle", 3.6...6)) == [])
    }

    /// Issue 418: "Aggiungo…" said by the instance held its speech as if you had asked to add something.
    @Test func itsOwnAddAndStopWordsAreNotCommands() {
        var turn = asked()
        _ = turn.run(draft("Aggiungo la nota. Basta così per oggi.", 2), stepEnd(2.1), .speechStarted(id: 1, at: 3))
        #expect(turn.run(heard("Aggiungo", 3...3.6)) == [])
        _ = turn.run(.speechFinished(id: 1, at: 4.3), .speechStarted(id: 2, at: 4.3))
        #expect(turn.run(heard("Basta.", 4.4...4.8, final: true)) == [])
        #expect(turn.state == .speaking)
    }

    /// Issue 418: its last words, transcribed after it finished, became a turn of yours.
    @Test func itsLastWordsTranscribedAfterItFinishedAreNotATurn() {
        var turn = asked()
        _ = turn.run(draft(sentence, 2), stepEnd(2.1), ended(2.2), .speechStarted(id: 1, at: 3), .speechFinished(id: 1, at: 8.4))
        #expect(turn.state == .listening)
        #expect(turn.run(heard("pranzo con i colleghi", 6.8...8.5), .tick(at: 12)) == [])
        #expect(turn.state == .listening)
    }

    @Test func otherWordsStopItAtOnce() {
        var turn = speaking()
        #expect(turn.run(heard("aspetta un attimo", 3.6...4.6)).contains(.stopSpeaking))
        #expect(turn.takeSoundRows().map(\.kind) == [.barge])
    }

    @Test func itsWordsWithYoursAfterThemStopIt() {
        var turn = speaking()
        #expect(turn.run(heard("hai la riunione", 3.4...4.6)) == [])
        #expect(turn.run(heard("hai la riunione no aspetta spostala", 3.4...6)).contains(.stopSpeaking))
    }

    /// You repeat what you have just heard: the same words, but after they were played.
    @Test func repeatingWordsJustSpokenStopsIt() {
        var turn = asked()
        _ = turn.run(draft("La riunione è alle nove. " + sentence, 2), stepEnd(2.1), .speechStarted(id: 1, at: 3),
                     .speechFinished(id: 1, at: 4.7), .speechStarted(id: 2, at: 4.7))
        #expect(turn.run(heard("alle nove", 5.9...6.8)) == [.holdSpeaking(true)])     // silent at once
        #expect(turn.run(heard("Alle nove.", 5.9...6.8, final: true, late: 2.5)).contains(.stopSpeaking))
    }

    @Test func theSameWordsAfterItFinishedAreYours() {
        var turn = asked()
        _ = turn.run(draft("La riunione è alle nove.", 2), stepEnd(2.1), ended(2.2), .speechStarted(id: 1, at: 3), .speechFinished(id: 1, at: 4.7))
        #expect(turn.run(heard("alle nove", 6.5...7.2)).contains(.state(.userTalking)))
    }

    @Test func aFinalResultTellsHowLateItsVoiceCameBack() {
        var turn = speaking()
        _ = turn.run(.speechFinished(id: 1, at: 3 + 0.07 * Double(sentence.count + 1)))
        let from = 3 + 0.07 * 10.0 + 0.25
        _ = turn.run(heard("la riunione", from...from + 1, final: true, words: [
            .init(text: "la ", said: from...from + 0.2), .init(text: "riunione", said: from + 0.21...from + 0.8)]))
        let lag = turn.takeSoundRows().first?.lag_s
        #expect(lag.map { abs($0 - 0.25) < 0.1 } == true, "\(String(describing: lag))")
    }

    /// Its words and yours in one result: yours alone are the turn, and a command at the end is one.
    @Test func yourWordsAfterItsOwnAreTakenAlone() {
        var turn = speaking()
        #expect(turn.run(heard("hai la riunione no aspetta spostala", 3.4...6)).contains(.showTranscript("no aspetta spostala")))
        var stopped = speaking()
        #expect(stopped.run(heard("hai la riunione basta", 3.4...5, final: true)).contains(.stopSpeaking))
        #expect(stopped.state == .listening)
    }

    /// "Aggiungo" said by the instance, then your words: you talk over it, you add nothing.
    @Test func itsOwnAddWordBeforeYourWordsIsNotACommand() {
        var turn = asked()
        _ = turn.run(draft("Aggiungo la nota al documento di oggi.", 2), stepEnd(2.1), .speechStarted(id: 1, at: 3))
        let actions = turn.run(heard("Aggiungo la nota no aspetta", 3...5))
        #expect(actions.contains(.stopSpeaking))
        #expect(!actions.contains(.holdSpeaking(true)))
    }

    /// One word of its own, then yours: "aggiungo" is not your command, and "basta" is.
    @Test func oneWordOfItsOwnBeforeYoursIsLeftOut() {
        var turn = asked()
        _ = turn.run(draft("Aggiungo la nota al documento di oggi.", 2), stepEnd(2.1), .speechStarted(id: 1, at: 3))
        let actions = turn.run(heard("Aggiungo no aspetta", 3...4.2))
        #expect(actions.contains(.stopSpeaking) && !actions.contains(.holdSpeaking(true)))
        var stopped = asked()
        _ = stopped.run(draft("Riunione domani alle nove con tutti.", 2), stepEnd(2.1), .speechStarted(id: 1, at: 3))
        _ = stopped.run(heard("riunione basta", 3...4, final: true))
        #expect(stopped.state == .listening)
    }

    /// What it said before the hold was played before it, however late the transcriber tells.
    @Test func wordsPlayedBeforeAHoldKeepTheirTime() {
        var timeline = SpokenTimeline()
        timeline.started(1, text: sentence, at: 3)
        timeline.hold(true, at: 5)
        timeline.hold(false, at: 10)
        let event = { (text: String, audio: ClosedRange<TimeInterval>) in
            TranscriptEvent(text: text, isFinal: true, at: audio.upperBound, audio: audio) }
        #expect(timeline.match(event("hai la riunione", 3.4...4.5), text: "hai la riunione").isEcho)
        #expect(timeline.match(event("il pranzo con", 11.6...12.8), text: "il pranzo con").isEcho)
        #expect(!timeline.match(event("il pranzo con", 6...7.5), text: "il pranzo con").isEcho)
    }

    @Test(arguments: ["no", "stop", "add"])
    func aCommandIsNotTheStartOfAPlayedWord(word: String) {
        var timeline = SpokenTimeline()
        timeline.started(1, text: "Pane notte stopping addio.", at: 3)
        let text = "pane \(word)"
        let event = TranscriptEvent(text: text, isFinal: false, at: 4.5, audio: 3...4.5)
        #expect(timeline.match(event, text: text).others == [word])
    }

    @Test func onlyTheLastWordOfAVolatileResultCanMatchByItsStart() {
        var timeline = SpokenTimeline()
        timeline.started(1, text: "Pane morbido alla salvia.", at: 3)
        let text = "pane mor"
        let volatile = TranscriptEvent(text: text, isFinal: false, at: 4, audio: 3...4)
        let final = TranscriptEvent(text: text, isFinal: true, at: 4, audio: 3...4)
        let middle = TranscriptEvent(text: "pane mor alla", isFinal: false, at: 4, audio: 3...4)
        #expect(timeline.match(volatile, text: text).isEcho)
        #expect(timeline.match(final, text: text).others == ["mor"])
        #expect(timeline.match(middle, text: middle.text).others == ["mor"])
    }

    @Test func theStartOfAWordStillHasToBeHeardWhileItIsPlayed() {
        var timeline = SpokenTimeline()
        timeline.started(1, text: "Pane morbido alla salvia.", at: 3)
        let text = "mor"
        let onTime = TranscriptEvent(text: text, isFinal: false, at: 4, audio: 3.3...4)
        let late = TranscriptEvent(text: text, isFinal: false, at: 8, audio: 7.3...8)
        #expect(timeline.match(onTime, text: text).isEcho)
        #expect(timeline.match(late, text: text).others == ["mor"])
    }

    /// The speech held for something you add goes on later: its words are still its own.
    @Test func speechThatWasHeldIsStillItsOwnVoice() {
        var turn = speaking()
        _ = turn.run(heard("Aggiungi il pane", 3.6...4.2, final: true, late: 0.1), .submit(at: 9.3))
        precondition(turn.state == .speaking)
        // Held at 4.3, 1.3 s in, for 5 s: "il gruppo alle nove" is due at about 10.4 to 11.6.
        #expect(turn.run(heard("gruppo alle nove", 10.4...11.6)) == [])
        #expect(turn.state == .speaking)
    }

    /// "Stop" over a long sentence that has the word somewhere far from there.
    @Test func aCommandIsNotLostToTheSameWordSaidAtAnUnknownTime() {
        var turn = asked()
        _ = turn.run(draft("Il treno per il mare parte alle nove e dieci dal binario due, poi basta cambiare a Pisa.", 2),
                     stepEnd(2.1), .speechStarted(id: 1, at: 3))
        #expect(turn.run(heard("Basta.", 6...6.4, final: true)).contains(.stopSpeaking))
    }

    // MARK: Its own words, misheard

    /// Bug: one of its own words misheard, among others heard right, was enough to stop the reply and become a turn.
    @Test(arguments: [("La visione con", 3.8...5.2), ("riunione con il grippo alle", 3.9...6),
                      ("hai la riunione col gruppo alle", 3.4...6)] as [(String, ClosedRange<TimeInterval>)])
    func itsOwnWordsMisheardStopNothing(text: String, audio: ClosedRange<TimeInterval>) {
        var turn = speaking()
        #expect(turn.run(heard(text, audio, final: true, late: 1.5), .tick(at: 9), .tick(at: 12)) == [])
        #expect(turn.state == .speaking)
        #expect(turn.takeSoundRows().map(\.kind) == [.echo])
    }

    @Test func aMisheardWordWithItsOwnTimeStopsNothing() {
        var turn = speaking()
        #expect(turn.run(heard("La visione con", 3.8...5.2, final: true, words: [
            .init(text: "La ", said: 3.9...4.1), .init(text: "visione ", said: 4.1...4.7), .init(text: "con", said: 4.7...4.9)])) == [])
    }

    /// Last of what was heard it may be yours: held for, until the next result tells what follows.
    @Test func aMisheardWordStillLastHoldsIt() {
        var turn = speaking()
        #expect(turn.run(heard("la visione", 3.7...4.8)) == [.holdSpeaking(true)])
        #expect(turn.run(heard("la visione con", 3.7...5.1)) == [.holdSpeaking(false)])
        #expect(turn.run(heard("la visione con spostala a venerdì", 3.7...7)).contains(.stopSpeaking))
    }

    /// Held for a word of its own misheard alone, it goes on once the next result shows it among the others.
    @Test func aHoldForAMisheardWordEndsWithTheOthers() {
        var turn = speaking()
        #expect(turn.run(heard("visione", 3.9...4.6)) == [.holdSpeaking(true)])
        #expect(turn.run(heard("La visione con", 3.8...5, final: true, late: 0.6)) == [.holdSpeaking(false)])
        #expect(turn.state == .speaking)
    }

    /// Found in review: an "a" and the beginning of a word of its own are no "a.m.".
    @Test func aPieceOfItsOwnAfterAnAIsNoHalfOfTheDay() {
        var timeline = SpokenTimeline()
        timeline.started(1, text: "Andiamo a mangiare domani", at: 0)
        let match = timeline.match(.init(text: "andiamo a m domani", isFinal: true, at: 2, audio: 0...1.8), text: "andiamo a m domani")
        #expect(match.others == ["m"])
        #expect(match.strangers.isEmpty, "\(match.strangers)")
    }

    /// Yours stay yours beside its own: other words, words people interrupt with, words it left no place for.
    @Test(arguments: ["la sospendi con", "la no con", "la aspetta con", "la riunione spostala", "riunione lunga con",
                      "hai la riunione lunga con il", "hai la sospendi con il gruppo", "la visione con il grippo alle"])
    func yourWordsAmongItsOwnStopIt(text: String) {
        var turn = speaking()
        #expect(turn.run(heard(text, 3.6...5.2, final: true)).contains(.stopSpeaking))
    }

    /// Bug: a correction that sounds like what it corrects was taken for a leak misheard, and never sent.
    @Test(arguments: [
        // Last, after words of its own.
        ("Il pranzo è mercoledì con tutti i colleghi del gruppo.", "il pranzo è martedì", "martedì"),
        ("La riunione con Marta comincia tra poco in sala grande.", "la riunione con Marco", "Marco"),
        ("Allora apro la porta grande del garage qui sotto.", "apro la posta", "posta"),
        // Between two of them: numbers, days, months, names, "not".
        ("Allora è mercoledì mattina che viene il tecnico.", "è martedì mattina", "è martedì mattina"),
        ("Ci vogliono quindici minuti per arrivare in centro.", "vogliono quattordici minuti", "vogliono quattordici minuti"),
        ("Ci vogliono sessanta minuti per arrivare in centro.", "vogliono settanta minuti", "vogliono settanta minuti"),
        ("Ci vogliono ventitré minuti per arrivare in centro.", "vogliono ventisei minuti", "vogliono ventisei minuti"),
        ("Parti il tre settembre con il treno delle nove.", "tre dicembre con", "tre dicembre con"),
        ("Il treno per Milano parte tra dieci minuti.", "per Merano parte", "per Merano parte"),
        ("La porta era sempre aperta quando sono passato.", "porta era mai aperta quando sono", "mai aperta quando sono"),
        ("It takes fifteen minutes to get to the station.", "takes fifty minutes", "takes fifty minutes"),
        ("Dinner is on Sunday evening with the whole family.", "on Monday evening", "on Monday evening"),
        ("You can come tomorrow with the whole family.", "you can't come tomorrow with the", "can't come tomorrow with the"),
        ("Then please stop here for a moment, all of you.", "please shop here", "please shop here"),
        ("We can work together now and see how it goes.", "work to get paid now", "work to get paid now"),
        ("Go up to the eleventh floor and ring the bell.", "the twelfth floor", "the twelfth floor"),
        ("You can call Anna now if you still want to.", "call Ann now", "call Ann now"),
        ("Vengo oggi alle 19:30 con tutti i colleghi del gruppo.", "oggi alle 19:45", "19:45"),
        ("Book cheaper rooms for tomorrow and tell the others.", "book much cheaper rooms", "book much cheaper rooms"),
        ("Go anywhere immediately after the end of the call.", "go nowhere immediately", "go nowhere immediately"),
        ("Please call: Mario now or later this week.", "call: Marco now", "call: Marco now"),
        ("It will be there at 9 am with all the others.", "there at 9 pm", "pm"),
        ("We meet there at 9 am with all the others.", "there at 9 p.m.", "p.m."),
        ("At sunrise tomorrow we leave with all the others.", "at sunset tomorrow", "at sunset tomorrow"),
        ("Three fifths remain after the first round of cuts.", "three sixths remain", "three sixths remain"),
        ("Domani è possibile venire con tutti gli altri.", "è impossibile venire", "è impossibile venire"),
        ("Sono i quarti giorni di fila con la pioggia.", "i quinti giorni", "i quinti giorni"),
        ("We go to work to help all of the others.", "go toward to", "go toward to"),
        // One wrong word in four or more.
        ("Vengo oggi alle 19:30 con tutti i colleghi del gruppo.", "oggi alle 18:30", "18:30"),
        ("Vengo oggi alle nove e mezza con tutti i colleghi.", "oggi alle otto e mezza con", "otto e mezza con"),
        ("Allora oggi preparo la cena per tutti i colleghi.", "oggi preparo la cena domani", "domani")] as [(playing: String, said: String, sent: String)])
    func aCorrectionIsSent(_ row: (playing: String, said: String, sent: String)) {
        let (playing, said, sent) = row
        for words in [false, true] {
            var turn = asked()
            _ = turn.run(draft(playing, 2), stepEnd(2.1), .speechStarted(id: 1, at: 3))
            // Said with it, word by word, where the final result tells when.
            let tokens = said.split(separator: " ").map(String.init)
            let from = 3 + 0.07 * Double(playing.range(of: tokens[0], options: .caseInsensitive)
                .map { playing.distance(from: playing.startIndex, to: $0.lowerBound) } ?? 0)
            let each = tokens.indices.map { index -> TranscriptEvent.Word in
                let at = from + 0.07 * Double(tokens[..<index].reduce(0) { $0 + $1.count + 1 })
                return .init(text: tokens[index] + " ", said: at...at + 0.07 * Double(tokens[index].count))
            }
            let audio = from...each.last!.said.upperBound
            var actions = turn.run(heard(said, audio, final: true, late: 0.5, words: words ? each : []))
            for at in stride(from: audio.upperBound + 0.6, through: audio.upperBound + 6, by: 0.1) { actions += turn.run(.tick(at: at)) }
            #expect(actions.contains(.stopSpeaking), "\(said), words \(words)")
            #expect(actions.contains(.send(text: sent)), "\(said), words \(words)")
        }
    }

    @Test func wordsThatChangeWhatWasSaid() {
        for word in ["18", "nove", "ventitré", "ventunesimo", "fourteenth", "trentuno", "duecentotrenta", "tremila", "fifty", "sei", "martedì", "May", "mai", "not"] {
            #expect(SpokenValues.isValue(word), "\(word)")
        }
        for word in ["una", "un", "visione", "riunione", "ottone", "treno", "settore", "often", "tent", "once", "vista"] {
            #expect(!SpokenValues.isValue(word), "\(word)")
        }
        #expect(SpokenValues.names(in: "Il treno per Milano. Parte alle 19:30, dice d'Anna: I go") ==
            [false, false, false, true, true, false, false, false, false, false, true, false, false])
    }

    @Test func anotherNumberIsNotAMisheardOne() {
        var turn = asked()
        _ = turn.run(draft("Ti aspetto alle 1930 con tutti i colleghi del gruppo.", 2), stepEnd(2.1), .speechStarted(id: 1, at: 3))
        #expect(turn.run(heard("alle 1830 con", 3.8...5.2, final: true)).contains(.stopSpeaking))
    }

    /// Bug: part of the number being said ("19" over "1930") was a piece of it, not another number.
    @Test func partOfANumberIsAnotherNumber() {
        var turn = asked()
        _ = turn.run(draft("Ti aspetto alle 1930 con tutti i colleghi del gruppo.", 2), stepEnd(2.1), .speechStarted(id: 1, at: 3))
        #expect(turn.run(heard("alle 19 con", 3.8...5.2, final: true)).contains(.stopSpeaking))
    }

    /// Bug: after three words of its own, "no" was the one word in four that a leak may get wrong.
    @Test(arguments: ["no", "sì", "aspetta", "ok"])
    func aWordPeopleInterruptWithAfterManyOfItsOwnStopsIt(word: String) {
        var turn = speaking()
        #expect(turn.run(heard("hai la riunione \(word)", 3.4...5, final: true)).contains(.stopSpeaking))
    }

    /// A word of yours said while the speech was held is not lost between two misheard ones.
    @Test func aWordSaidDuringAHoldIsNotAMisheardOne() {
        var timeline = SpokenTimeline()
        timeline.started(1, text: "we have tomorrow morning plans", at: 10)
        timeline.hold(true, at: 10.875)
        timeline.hold(false, at: 13.875)
        timeline.finished(1, at: 14.9375)
        let said = [("we", 10.0), ("have", 10.1875), ("tomorro", 10.5), ("go", 12.0), ("morningz", 14.0625), ("plans", 14.5625)]
        let text = said.map(\.0).joined(separator: " ")
        let event = TranscriptEvent(text: text, isFinal: true, at: 15, audio: 10...14.7,
                                    words: said.map { .init(text: $0.0 + " ", said: $0.1...($0.1 + 0.1)) })
        #expect(!timeline.match(event, text: text).isEcho)
    }

    /// The word due right where the speech was held is played before the hold or after it.
    @Test func theWordRightAtAHoldIsItsOwnOnEitherSide() {
        var timeline = SpokenTimeline()
        timeline.started(1, text: "one two three four five", at: 10)
        timeline.hold(true, at: 10.5)
        timeline.hold(false, at: 12.5)
        timeline.finished(1, at: 13.5)
        let event = TranscriptEvent(text: "three four", isFinal: true, at: 14, audio: 12.5...13.1)
        #expect(timeline.match(event, text: event.text).isEcho)
    }

    /// "No" said just after the speech went on is yours, though the speech said its own near the hold.
    @Test func aNoRightAfterAHoldIsYours() {
        var timeline = SpokenTimeline()
        timeline.started(1, text: "Tomorrow, no trains are running.", at: 3)
        timeline.hold(true, at: 3.8)
        timeline.hold(false, at: 6.8)
        #expect(!timeline.match(TranscriptEvent(text: "no", isFinal: true, at: 7.4, audio: 6.9...7.1), text: "no").isEcho)
    }

    /// Bug: after a hold, the words near it were taken as played after it when they were played before: at the usual
    /// pace they were still to come, and this voice is faster.
    @Test func wordsPlayedJustBeforeAHoldAreItsOwn() {
        var timeline = SpokenTimeline()
        timeline.started(1, text: sentence, at: 3)
        timeline.hold(true, at: 4.5)
        timeline.hold(false, at: 5.5)
        timeline.finished(1, at: 4 + 0.05 * Double(sentence.count + 1))
        let isEcho = { (text: String, audio: ClosedRange<TimeInterval>) in
            timeline.match(TranscriptEvent(text: text, isFinal: true, at: 9, audio: audio), text: text).isEcho }
        #expect(isEcho("con il", 4.25...4.6))
        #expect(isEcho("il pranzo", 6.7...7.3))
        #expect(!isEcho("con il", 5.2...5.4))
    }

    /// While it is still speaking, a word near the hold was played before it or after it, not during it.
    @Test func aWordNearAHoldWasNotPlayedDuringIt() {
        var timeline = SpokenTimeline()
        timeline.started(1, text: sentence, at: 3)
        timeline.hold(true, at: 4.5)
        timeline.hold(false, at: 9)
        let isEcho = { (audio: ClosedRange<TimeInterval>) in
            timeline.match(TranscriptEvent(text: "con il", isFinal: true, at: 12, audio: audio), text: "con il").isEcho }
        #expect(isEcho(4.2...4.6))
        #expect(isEcho(9.2...9.6))
        #expect(!isEcho(6...6.4))
    }
}
