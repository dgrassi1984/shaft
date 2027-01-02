import Foundation
import Testing
@testable import SHAFTKit

struct CarHandoffTests {
    private let disconnected = Date(timeIntervalSinceReferenceDate: 100)

    private func makeHandoff(cid: String? = "chat", state: VoiceState = .speaking) -> CarHandoff? {
        CarHandoff(instance: "example", cid: cid, time: disconnected,
                   startedAt: disconnected.addingTimeInterval(-20), state: state)
    }

    private func answer(_ k: Int = 1, at ts: Int = 99, chars: Int? = nil,
                        text: String = "One. Two.") throws -> FeedItem {
        let spoken = chars.map { #","spoken":{"chars":\#($0),"line":"Interrupted"}"# } ?? ""
        let json = """
        {"type":"assistant","key":"a\(k)","k":\(k),"ts":\(ts),"content":"\(text)","activity":[],"incomplete":false,
         "docs":[],"answered":[],"opened":[],"last":true\(spoken)}
        """
        return try JSONDecoder().decode(FeedItem.self, from: Data(json.utf8))
    }

    private func user(_ k: Int, at ts: Int) throws -> FeedItem {
        let json = """
        {"type":"user","key":"u\(k)","k":\(k),"ts":\(ts),"text":"Next","interjected":false,
         "attachments":[],"edits":[],"deleted":[],"comments":[],"feedback":[]}
        """
        return try JSONDecoder().decode(FeedItem.self, from: Data(json.utf8))
    }

    private func offer(_ handoff: CarHandoff, _ items: [FeedItem], instance: String = "example",
                       ref: ChatRef = .thread("chat"), chatID: String? = nil, elapsed: TimeInterval = 10,
                       talkOpen: Bool = false, playingKey: String? = nil) -> CarHandoff.Offer? {
        handoff.offer(instance: instance, ref: ref, chatID: chatID, items: items,
                      now: disconnected.addingTimeInterval(elapsed), talkOpen: talkOpen, playingKey: playingKey)
    }

    @Test func offersOnlyTheUnheardRestOfTheLastAnswer() throws {
        let handoff = try #require(makeHandoff())
        let older = try answer(1, at: 90, chars: 0)
        let last = try answer(2, chars: 4)
        let rest = try #require(offer(handoff, [older, last]))
        #expect(rest.source == "Two.")
        #expect(rest.key == "a2-rest")
        #expect(rest.isRest)
        #expect(offer(handoff, [older, try answer(2, chars: 9)]) == nil)
    }

    @Test func offersTheWholeAnswerWhenItArrivesAfterDisconnect() throws {
        let handoff = try #require(makeHandoff(state: .thinking))
        let late = try answer(at: 101)
        let whole = try #require(offer(handoff, [late]))
        #expect(whole.source == "One. Two.")
        #expect(whole.key == "a1")
        #expect(!whole.isRest)
        #expect(offer(handoff, [try answer(at: 99)]) == nil)
        #expect(offer(handoff, [try answer(at: 100)]) != nil)             // the server's whole seconds
        #expect(offer(handoff, [try answer(at: 101, text: "")]) == nil)
        #expect(offer(handoff, [try answer(at: 101, chars: 9)]) == nil)
    }

    @Test func waitsForTheLatestAnswerAndSkipsOlderCuts() throws {
        let speaking = try #require(makeHandoff())
        let thinking = try #require(makeHandoff(state: .thinking))
        #expect(offer(speaking, []) == nil)
        #expect(offer(speaking, [try answer()], elapsed: 4) == nil)
        #expect(offer(speaking, [try answer(at: 79, chars: 4)]) == nil)
        #expect(offer(thinking, [try answer(chars: 4)]) == nil)
        #expect(offer(thinking, [try answer(at: 101, chars: 0)])?.isRest == true)
    }

    @Test func offersTheWholeAnswerWhenWhatWasHeardNeverArrives() throws {
        let handoff = try #require(makeHandoff())
        let whole = try #require(offer(handoff, [try answer()], elapsed: 5))
        #expect(whole.key == "a1")
        #expect(!whole.isRest)
        #expect(offer(handoff, [try answer(chars: 4)], elapsed: 5)?.isRest == true)
    }

    @Test(arguments: [VoiceState.idle, .listening, .userTalking, .ended])
    func disconnectOutsideAReplyRecordsNothing(state: VoiceState) {
        #expect(makeHandoff(state: state) == nil)
    }

    @Test func staysInTheRecordedConversation() throws {
        let named = try #require(makeHandoff())
        let main = try #require(makeHandoff(cid: nil))
        let items = [try answer(chars: 4)]
        #expect(offer(named, items, instance: "other") == nil)
        #expect(offer(named, items, ref: .thread("other")) == nil)
        #expect(offer(named, items, ref: .earlier("chat"), chatID: "chat") == nil)
        #expect(offer(named, items, ref: .current, chatID: "chat") != nil)
        #expect(offer(named, items, ref: .current, chatID: "other") == nil)
        #expect(offer(main, items, ref: .current) != nil)
        #expect(offer(main, items, ref: .from) != nil)
        #expect(offer(main, items) == nil)
        let from = try #require(makeHandoff(cid: ChatRef.fromID))
        #expect(offer(from, items, ref: .from) != nil)
        #expect(offer(from, items, ref: .current) == nil)
    }

    @Test func aNewerOperatorMessageCancelsTheOffer() throws {
        let handoff = try #require(makeHandoff())
        let rest = try answer(chars: 4)
        #expect(offer(handoff, [try user(0, at: 98), rest]) != nil)
        #expect(offer(handoff, [rest, try user(2, at: 100)]) == nil)
        #expect(offer(handoff, [try user(0, at: 101), try answer(at: 102)]) == nil)
    }

    @Test func keepsTheStopOfferWhilePlayingAndRemovesItWhenPlaybackEnds() throws {
        var handoff = try #require(makeHandoff())
        let items = [try answer(chars: 4)]
        let rest = try #require(offer(handoff, items))
        handoff.markPlayed(rest)
        #expect(offer(handoff, items, playingKey: rest.key) == rest)
        #expect(offer(handoff, items, playingKey: "a1") == nil)
        #expect(offer(handoff, items) == nil)
        #expect(offer(handoff, [try answer(2, at: 101)]) == nil)
    }

    @Test func dismissingPermanentlyRemovesTheOffer() throws {
        var handoff = try #require(makeHandoff())
        handoff.dismiss()
        #expect(offer(handoff, [try answer(chars: 4)]) == nil)
        #expect(offer(handoff, [try answer(at: 101)]) == nil)
    }

    @Test func reopeningTalkHidesAndInvalidatesTheOffer() throws {
        var handoff = try #require(makeHandoff())
        let items = [try answer(chars: 4)]
        #expect(offer(handoff, items, talkOpen: true) == nil)
        handoff.dismiss()
        #expect(offer(handoff, items, talkOpen: false) == nil)
    }

    @Test func expiresAtThirtyMinutes() throws {
        let handoff = try #require(makeHandoff())
        let items = [try answer(chars: 4)]
        #expect(offer(handoff, items, elapsed: 1799) != nil)
        #expect(offer(handoff, items, elapsed: 1800) == nil)
    }
}
