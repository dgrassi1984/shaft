import Foundation
import Observation
import Testing
@testable import SHAFTKit

@MainActor
struct TalkCardsTests {
    @Observable final class Chat: TalkCardSource {
        var talking = false
        var sendingCards = false
        var cardsReplying: [String: Bool] = [:]
    }

    final class Talk: TalkCardListener {
        var heard: [String] = []
        func cardSending(_ on: Bool) { heard.append(on ? "sending" : "sent") }
        func cardAnswered() { heard.append("answered") }
    }

    private func settle() async { for _ in 0..<20 { await Task.yield() } }

    /// Bug (#689): the screen told the conversation, so with the screen closed and the car going on it never learnt that the
    /// answer had arrived.
    @Test func theConversationLearnsOfItsCardsWithNoScreen() async {
        let cards = TalkCards(), chat = Chat(), talk = Talk()
        chat.cardsReplying = ["old.md": true, "q.md": false]
        cards.begin(talk)
        cards.follow(chat)
        chat.sendingCards = true
        await settle()
        chat.sendingCards = false
        chat.cardsReplying["q.md"] = true
        await settle()
        #expect(talk.heard == ["sending", "sent", "answered"])
    }

    /// Bug (#689): begun in the car, without a chat, the conversation never marked the chat opened after it, and in Main
    /// the answer to a tap was left for the next cycle.
    @Test func theChatLinkedLaterIsTalkingAndTheOneBeforeIsNot() async {
        let cards = TalkCards(), first = Chat(), second = Chat(), talk = Talk()
        cards.begin(talk)
        cards.follow(first)
        #expect(first.talking)
        second.cardsReplying = ["q.md": true]
        cards.follow(second)
        #expect(!first.talking && second.talking)
        first.sendingCards = true
        first.cardsReplying = ["p.md": true]
        await settle()
        #expect(talk.heard == [])
        cards.end()
        #expect(!second.talking)
    }

    /// Two taken in the same moment are two replies to wait for, with a conversation running or not.
    @Test(arguments: [false, true])
    func twoAnswersAtOnceAreTwo(running: Bool) async {
        let cards = TalkCards(), chat = Chat(), talk = Talk()
        chat.cardsReplying = ["a.md": false, "b.md": false]
        cards.follow(chat)
        if running { cards.begin(talk) }
        chat.cardsReplying = ["a.md": true, "b.md": true]
        await settle()
        if !running { cards.begin(talk) }
        #expect(talk.heard == ["answered", "answered"])
    }

    /// An answer taken in the chat before is not waited for in the next.
    @Test func anAnswerOfTheChatBeforeIsForgotten() async {
        let cards = TalkCards(), first = Chat(), second = Chat(), talk = Talk()
        first.cardsReplying = ["q.md": false]
        cards.follow(first)
        first.cardsReplying = ["q.md": true]
        await settle()
        cards.follow(second)
        cards.begin(talk)
        #expect(talk.heard == [])
    }

    /// The language changed while an answer was on its way: the conversation that begins waits for it, or follows it.
    @Test(arguments: [false, true])
    func aNewConversationTakesOverAnAnswerOnItsWay(arrivesBetween: Bool) async {
        let cards = TalkCards(), chat = Chat(), english = Talk(), italian = Talk()
        chat.cardsReplying = ["q.md": false]
        cards.follow(chat)
        cards.begin(english)
        chat.sendingCards = true
        await settle()
        cards.end()
        if !arrivesBetween { cards.begin(italian) }
        chat.sendingCards = false
        chat.cardsReplying["q.md"] = true
        await settle()
        if arrivesBetween { cards.begin(italian) }
        #expect(english.heard == ["sending"])
        #expect(italian.heard == (arrivesBetween ? ["answered"] : ["sending", "sent", "answered"]))
    }
}
