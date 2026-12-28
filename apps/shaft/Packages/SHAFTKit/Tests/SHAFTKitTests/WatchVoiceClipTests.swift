import Foundation
import Testing
@testable import SHAFTKit

struct WatchVoiceClipTests {
    private let utterance = UUID()
    private let now = Date(timeIntervalSince1970: 0)

    @Test func aFullPartRoundTripsBelowTheMessageLimit() throws {
        var part = makePart(1, last: true, pcm: Data(repeating: 0xFF, count: WatchVoicePart.maxBytes))
        part.instance = String(repeating: "a", count: 31)
        let encoded = try PropertyListSerialization.data(fromPropertyList: part.dictionary, format: .binary, options: 0)
        #expect(encoded.count < 60_000)
        let decoded = try #require(PropertyListSerialization.propertyList(from: encoded, format: nil) as? [String: Any])
        #expect(WatchVoicePart(decoded) == part)
        #expect(WatchRequest(decoded) == nil)
    }

    @Test(arguments: [
        WatchRequest.instances, .send(instance: "example", text: "Hello", mid: "mid"),
        .latest(instance: "example"), .latestTurn(instance: "example", mid: "mid")
    ])
    func ordinaryRequestsAreNotVoiceParts(_ request: WatchRequest) {
        #expect(WatchVoicePart(request.dictionary) == nil)
        var dictionary = makePart(0).dictionary
        dictionary.merge(request.dictionary) { _, requestValue in requestValue }
        #expect(WatchVoicePart(dictionary) == nil)
    }

    @Test func answersRoundTripAndAnOlderPhoneCanRefuse() throws {
        for answer in [WatchVoiceAnswer(), .init(text: ""), .init(text: "Hello"), .init(error: "Pair first.")] {
            #expect(try WatchVoiceAnswer(roundTrip(answer.dictionary)) == answer)
        }
        let oldAnswer = WatchAnswer.failed("Update the iPhone app.")
        #expect(try WatchVoiceAnswer(roundTrip(oldAnswer.dictionary)) == WatchVoiceAnswer(error: oldAnswer.error))
    }

    @Test func joinsPartsInOrderAndTakesEachOnlyOnce() {
        var clips = WatchVoiceClips()
        let first = makePart(0, pcm: Data([1, 2]))
        let middle = makePart(1, pcm: Data([3, 4]))
        let last = makePart(2, last: true, pcm: Data([5, 6]))
        #expect(clips.take(first, at: now) == .more)
        #expect(clips.take(middle, at: now) == .more)
        #expect(clips.take(first, at: now) == .more)
        #expect(clips.take(middle, at: now) == .more)
        #expect(clips.take(last, at: now) == .whole(Data([1, 2, 3, 4, 5, 6])))
        #expect(clips.take(middle, at: now) == .more)
        #expect(clips.take(last, at: now) == .again)            // its words did not reach the watch
    }

    @Test func aNewFirstPartReplacesAnUnfinishedUtterance() {
        var clips = WatchVoiceClips()
        #expect(clips.take(makePart(0, pcm: Data([1, 2])), at: now) == .more)
        var replacement = makePart(0, pcm: Data([3, 4]))
        replacement.utterance = UUID()
        #expect(clips.take(replacement, at: now) == .more)
        replacement.index = 1
        replacement.last = true
        replacement.pcm = Data([5, 6])
        #expect(clips.take(replacement, at: now) == .whole(Data([3, 4, 5, 6])))
    }

    @Test func anEmptySinglePartCompletes() {
        var clips = WatchVoiceClips()
        let part = makePart(0, last: true, pcm: Data())
        #expect(clips.take(part, at: now) == .whole(Data()))
        #expect(clips.take(part, at: now.addingTimeInterval(60)) == .again)
    }

    @Test func outOfOrderOrInvalidPartsDropTheUtterance() {
        let invalid = [makePart(-1), makePart(2), makePart(1, pcm: Data([1])),
                       makePart(1, pcm: Data(count: WatchVoicePart.maxBytes + 2))]
        for part in invalid {
            var clips = WatchVoiceClips()
            #expect(clips.take(makePart(0), at: now) == .more)
            #expect(isRefused(clips.take(part, at: now)))
            #expect(isRefused(clips.take(makePart(1, last: true), at: now)))
        }
    }

    /// The watch gave up on it and began again: a late part of it must not cost the new one (issue 557).
    @Test func aLatePartOfAnotherUtteranceChangesNothing() {
        var clips = WatchVoiceClips()
        #expect(clips.take(makePart(0, pcm: Data([9, 9])), at: now) == .more)
        var new = makePart(0, pcm: Data([1, 2]))
        new.utterance = UUID()
        #expect(clips.take(new, at: now) == .more)
        #expect(isRefused(clips.take(makePart(1), at: now)))
        #expect(isRefused(clips.take(makePart(0), at: now)))
        new.index = 1
        new.last = true
        #expect(clips.take(new, at: now) == .whole(Data([1, 2, 1, 2])))
    }

    /// The longest turn the watch sends has to fit.
    @Test func acceptsAHundredAndFiveSecondsAndRefusesAnyMore() {
        #expect(WatchVoiceTurn.longest < 105)
        var clips = WatchVoiceClips()
        let pcm = Data(count: WatchVoicePart.maxBytes)
        for index in 0..<69 {
            #expect(clips.take(makePart(index, pcm: pcm), at: now) == .more)
        }
        var unfinished = clips
        #expect(clips.take(makePart(69, last: true, pcm: pcm), at: now) == .whole(Data(count: 105 * 32_000)))
        #expect(unfinished.take(makePart(69, pcm: pcm), at: now) == .more)
        #expect(isRefused(unfinished.take(makePart(70), at: now)))
    }

    @Test func expiresSixtySecondsAfterTheLatestPart() {
        var clips = WatchVoiceClips()
        #expect(clips.take(makePart(0), at: now) == .more)
        let later = now.addingTimeInterval(59)
        #expect(clips.take(makePart(1), at: later) == .more)
        #expect(clips.take(makePart(2), at: later.addingTimeInterval(59)) == .more)
        #expect(isRefused(clips.take(makePart(3, last: true), at: later.addingTimeInterval(119))))
        #expect(clips.take(makePart(0, last: true), at: later.addingTimeInterval(119)) == .whole(Data([0, 0])))
    }

    private func makePart(_ index: Int, last: Bool = false, pcm: Data = Data([0, 0])) -> WatchVoicePart {
        WatchVoicePart(instance: "example", utterance: utterance, index: index, last: last, pcm: pcm)
    }

    private func isRefused(_ taken: WatchVoiceClips.Taken) -> Bool {
        if case .refused = taken { return true }
        return false
    }

    private func roundTrip(_ dictionary: [String: Any]) throws -> [String: Any] {
        let data = try PropertyListSerialization.data(fromPropertyList: dictionary, format: .binary, options: 0)
        return try #require(PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any])
    }
}
