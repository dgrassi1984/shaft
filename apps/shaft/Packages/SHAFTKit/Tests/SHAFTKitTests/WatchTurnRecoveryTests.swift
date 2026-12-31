import Foundation
import Testing
@testable import SHAFTKit

struct WatchTurnRecoveryTests {
    private let sent = Date(timeIntervalSince1970: 1_800_000_000)

    @Test func aSingleMissingReplyDoesNotEndTheWaitingTurn() {
        var recovery = WatchTurnRecovery()
        #expect(recovery.missing(WatchAnswer()) == false)
        #expect(recovery.missing(WatchAnswer(running: true)) == false)
        #expect(recovery.missing(WatchAnswer()) == false)
        #expect(recovery.missing(.failed("Offline")) == false)
        #expect(recovery.missing(WatchAnswer()) == false)
        #expect(recovery.missing(WatchAnswer()) == true)
    }

    @Test func aCheckedReplyAndAPushedReplyWithTheSameMidAreDeliveredOnlyOnce() {
        var seen: [String] = []
        #expect(WatchTurnRecovery.firstDelivery("m", seen: &seen) == true)
        #expect(WatchTurnRecovery.firstDelivery("m", seen: &seen) == false)
        #expect(WatchTurnRecovery.firstDelivery("next", seen: &seen) == true)
        for k in 0..<200 { _ = WatchTurnRecovery.firstDelivery("later-\(k)", seen: &seen) }
        #expect(seen.count == 50, "the list is saved on the device: it keeps only the latest")
        #expect(WatchTurnRecovery.firstDelivery("later-199", seen: &seen) == false)
    }

    @Test func recoveredRepliesOlderThanTenMinutesAreNotAutomaticallySpoken() {
        #expect(WatchTurnRecovery.canSpeak(sent: sent, now: sent.addingTimeInterval(599)))
        #expect(!WatchTurnRecovery.canSpeak(sent: sent, now: sent.addingTimeInterval(600)))
    }

    @Test func waitingChecksSlowDownAndReplaceAnUnansweredCheckAfterTwentySeconds() throws {
        var recovery = WatchTurnRecovery()
        let firstCheck = recovery.begin(sent: sent, now: sent)
        let first = try #require(firstCheck)
        #expect(recovery.begin(sent: sent, now: sent.addingTimeInterval(3), immediately: true) == nil)
        #expect(recovery.expire(at: sent.addingTimeInterval(19)) == false)
        #expect(recovery.expire(at: sent.addingTimeInterval(20)) == true)
        let secondCheck = recovery.begin(sent: sent, now: sent.addingTimeInterval(20))
        let second = try #require(secondCheck)
        #expect(recovery.finish(first) == false)
        #expect(recovery.finish(second) == true)
        #expect(recovery.begin(sent: sent, now: sent.addingTimeInterval(22)) == nil)
        let thirdCheck = recovery.begin(sent: sent, now: sent.addingTimeInterval(23))
        let third = try #require(thirdCheck)
        #expect(recovery.finish(third) == true)
        let slowCheck = recovery.begin(sent: sent, now: sent.addingTimeInterval(120))
        let slow = try #require(slowCheck)
        #expect(recovery.finish(slow) == true)
        #expect(recovery.begin(sent: sent, now: sent.addingTimeInterval(129)) == nil)
        #expect(recovery.begin(sent: sent, now: sent.addingTimeInterval(130)) != nil)
    }

    @Test func theNextCheckUsesConfirmationCadenceTimeoutAndTurnExpiry() throws {
        let turn = WatchWaitingTurn(instance: "example", mid: "m", chat: nil, text: "Hello.", sent: sent)
        var recovery = WatchTurnRecovery()
        #expect(recovery.nextCheck(for: turn, after: sent) == sent.addingTimeInterval(10))

        let first = recovery.begin(sent: sent, now: sent.addingTimeInterval(10))
        let fast = try #require(first)
        #expect(recovery.nextCheck(for: turn, after: sent.addingTimeInterval(10)) == sent.addingTimeInterval(30))
        let fastDone = recovery.finish(fast)
        #expect(fastDone)
        #expect(recovery.nextCheck(for: turn, after: sent.addingTimeInterval(10)) == sent.addingTimeInterval(13))

        let second = recovery.begin(sent: sent, now: sent.addingTimeInterval(118))
        let slowing = try #require(second)
        let slowingDone = recovery.finish(slowing)
        #expect(slowingDone)
        #expect(recovery.nextCheck(for: turn, after: sent.addingTimeInterval(118)) == sent.addingTimeInterval(128))
        let last = sent.addingTimeInterval(86_390)
        _ = recovery.begin(sent: sent, now: last)
        #expect(recovery.nextCheck(for: turn, after: last) == sent.addingTimeInterval(86_400))
    }

    @Test func waitingTurnSurvivesWatchTerminationButExpiresAfterOneDay() throws {
        let turn = WatchWaitingTurn(instance: "tundra", mid: "m", chat: "web-1", text: "Hello.", sent: sent, said: "Sent.")
        let data = try JSONEncoder().encode(["tundra": turn])
        let restored = try JSONDecoder().decode([String: WatchWaitingTurn].self, from: data)
        #expect(restored == ["tundra": turn])
        #expect(turn.isCurrent(at: sent.addingTimeInterval(86399)))
        #expect(!turn.isCurrent(at: sent.addingTimeInterval(86400)))
    }

    /// Seen in the simulator (2026-12-18): the iPhone's confirmation never came back, and the watch stayed on "Sending…"
    /// although the reply was written.
    @Test func aSendWhoseConfirmationIsLostIsCheckedTooButNotGivenUpEarly() throws {
        let turn = WatchWaitingTurn(instance: "tundra", mid: "m", chat: nil, text: "Hello.", sent: sent)
        #expect(!turn.isDue(at: sent.addingTimeInterval(9)))
        #expect(turn.isDue(at: sent.addingTimeInterval(10)))
        #expect(!turn.canEnd(at: sent.addingTimeInterval(59)))
        #expect(turn.canEnd(at: sent.addingTimeInterval(60)))
        let confirmed = WatchWaitingTurn(instance: "tundra", mid: "m", chat: "web-1", text: "Hello.", sent: sent, said: "Sent.")
        #expect(confirmed.isDue(at: sent))
        #expect(confirmed.isDue(at: sent.addingTimeInterval(-10)))
        #expect(confirmed.canEnd(at: sent))
        let restored = try JSONDecoder().decode(WatchWaitingTurn.self, from: JSONEncoder().encode(turn))
        #expect(restored == turn)
    }
}

/// Bug (review of PR 667): the last words of a conversation that closed, written down while the next one read its reply,
/// stopped that voice, and its microphone then stayed on.
@Test func lastWordsNeverStopTheVoiceOfWhatWasOpenedAfter() {
    let closed = Date(timeIntervalSince1970: 1_000)
    #expect(WatchSendPlan.now == WatchSendPlan(followed: true, stopsSpeech: true))
    #expect(WatchSendPlan.lastWords(closed: closed, lastSent: nil) == WatchSendPlan(followed: true, stopsSpeech: false))
    #expect(WatchSendPlan.lastWords(closed: closed, lastSent: closed - 5) == WatchSendPlan(followed: true, stopsSpeech: false))
    #expect(WatchSendPlan.lastWords(closed: closed, lastSent: closed + 5) == WatchSendPlan(followed: false, stopsSpeech: false))
}
