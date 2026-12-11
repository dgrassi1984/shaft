import Foundation
import SHAFTKit
import Testing

struct FeedEndTests {
    /// Scrolled up, with a reply that landed below.
    private func readingAbove() -> FeedEnd {
        var end = FeedEnd()
        end.moving(touched: false, at: .near)
        end.measured(.far)
        end.released(at: .far)
        #expect(end.pill == .latest)
        let follows = end.arrived()
        #expect(!follows)
        #expect(end.pill == .newBelow)
        return end
    }

    @Test func aChatOpensPinnedWithNoPill() {
        var end = FeedEnd()
        #expect(end.pill == nil && end.follows)
        let follows = end.arrived()
        #expect(follows)
    }

    @Test func reachingTheEndClearsThePillAndPins() {
        var end = readingAbove()
        end.moving(touched: false, at: .far)
        end.measured(.atEnd)
        #expect(end.pill == nil)
        end.released(at: .atEnd)
        #expect(end.pill == nil && end.pinned && !end.newBelow)
    }

    /// Bug (operator's Mac, 2026-12-11): "New below" stayed at the very end of a chat, over its last lines. SwiftUI had
    /// skipped an update that came several times in one frame; coming to rest measures again, so a skipped band heals.
    @Test func restingAtTheEndClearsThePillWhenTheBandChangeWasSkipped() {
        var end = readingAbove()
        end.moving(touched: false, at: .far)       // no `measured(.atEnd)` follows: skipped
        end.released(at: .atEnd)
        #expect(end.pill == nil && end.pinned)
    }

    /// The same bug: a tap on the pill did nothing, as nothing changed in the feed's own state.
    @Test func aTapAlwaysClearsThePill() {
        var end = readingAbove()
        end.jumped()
        #expect(end.pill == nil && end.follows)
    }

    @Test func aReaderWhoScrolledUpIsNotMoved() {
        var end = readingAbove()
        #expect(!end.follows)
        let follows = end.arrived()
        #expect(!follows)
        end.measured(.near)
        #expect(end.pill == nil && !end.follows)
    }

    @Test func theFeedDoesNotFollowUnderAFinger() {
        var end = FeedEnd()
        end.moving(touched: true, at: .atEnd)
        #expect(end.pinned && !end.follows)
        end.moving(touched: false, at: .atEnd)
        end.measured(.atEnd)
        #expect(!end.follows)
    }

    @Test func theBands() {
        #expect(FeedEnd.Distance(-600) == .atEnd)
        #expect(FeedEnd.Distance(39) == .atEnd)
        #expect(FeedEnd.Distance(40) == .near)
        #expect(FeedEnd.Distance(200) == .near)
        #expect(FeedEnd.Distance(201) == .far)
    }
}
