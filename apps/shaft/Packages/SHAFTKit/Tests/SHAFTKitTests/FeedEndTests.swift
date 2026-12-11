import Foundation
import SHAFTKit
import Testing

struct FeedEndTests {
    /// Scrolled up, with a reply that landed below.
    private func readingAbove() -> FeedEnd {
        var end = FeedEnd()
        end.moving(touched: false)
        end.measured(.far)
        _ = end.released(at: .far)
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
        end.moving(touched: false)
        end.measured(.atEnd)
        #expect(end.pill == nil)
        _ = end.released(at: .atEnd)
        #expect(end.pill == nil && end.pinned && !end.newBelow)
    }

    /// Bug (operator's Mac, 2026-12-11): "New below" stayed at the very end of a chat, over its last lines. SwiftUI had
    /// skipped an update that came several times in one frame; coming to rest measures again, so a skipped band heals.
    @Test func restingAtTheEndClearsThePillWhenTheBandChangeWasSkipped() {
        var end = readingAbove()
        end.moving(touched: false)       // no `measured(.atEnd)` follows: skipped
        _ = end.released(at: .atEnd)
        #expect(end.pill == nil && end.pinned)
    }

    @Test func aReaderWhoLetsGoAwayFromTheEndIsNotPulledBackByASkippedReport() {
        var end = FeedEnd()
        end.moving(touched: false)                 // no `measured(.far)` follows: skipped
        let goes = end.released(at: .far)
        #expect(!goes && !end.pinned && end.pill == .latest)
    }

    /// A feed at rest whose reply grew in the same frame measures away from its end before it is moved there.
    @Test func aRestWhileRowsAreMeasuredKeepsThePin() {
        var end = FeedEnd()
        let goes = end.released(at: .near)
        #expect(!goes && end.follows)
        end.measured(.far)                         // reported away from the end: scrolled there by a key
        _ = end.released(at: .far)
        #expect(!end.pinned)
    }

    /// The same bug: a tap on the pill did nothing, as nothing changed in the feed's own state.
    @Test func aTapAlwaysClearsThePill() {
        var end = readingAbove()
        end.jumped()
        #expect(end.pill == nil && end.follows)
    }

    /// A reply that grows while the jump runs must not leave the feed short of its end, unpinned and with no pill.
    @Test func aJumpThatComesToRestShortGoesOnToTheEnd() {
        var end = readingAbove()
        end.jumped()
        end.animating()
        let goesOn = end.released(at: .near)
        #expect(goesOn && end.follows && end.pill == nil)
        end.landed()
        let again = end.released(at: .near)        // landed: a rest away from the end is the reader's own
        #expect(!again && !end.pinned)
    }

    /// Bug (iPhone Simulator, 2026-12-11): a tap on "New below" stopped a paragraph short of the end, with no pill.
    @Test func aMoveToTheEndIsFollowedUntilItLands() {
        var end = FeedEnd()
        #expect(!end.landing)
        _ = end.arrived()
        #expect(end.landing)
        end.measured(.far)
        #expect(end.landing && end.follows)
        end.measured(.atEnd)
        #expect(end.landing)                       // it has to stay there
        end.landed()
        #expect(!end.landing)
    }

    @Test func aMoveThatNeverLandsGivesThePillBack() {
        var end = FeedEnd()
        end.jumped()
        end.measured(.far)
        end.landed()
        #expect(end.pill == .latest)
    }

    @Test func aReaderWhoCatchesTheJumpKeepsTheirPlace() {
        var end = readingAbove()
        end.jumped()
        end.moving(touched: false)
        let goesOn = end.released(at: .far)
        #expect(!goesOn && !end.pinned && !end.landing && end.pill == .latest)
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
        end.moving(touched: true)
        #expect(end.pinned && !end.follows)
        let moves = end.arrived()                  // a reply that lands under a resting finger
        #expect(!moves && !end.landing && end.newBelow)
        end.moving(touched: false)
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
