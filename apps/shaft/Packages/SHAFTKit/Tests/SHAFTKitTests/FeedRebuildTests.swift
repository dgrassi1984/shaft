import SHAFTKit
import Testing

/// Bug (operator's Mac, 2026-12-23): a thread opened with the scroll bar trembling for ten seconds, then stayed blank until
/// scrolled up: the feed was past its last row, and was sent to its end again and again in the same scroll view.
struct FeedRebuildTests {
    @Test func aFeedThatDoesNotLandIsMadeAnewThenWithEveryRowBuilt() {
        var rebuild = FeedRebuild()
        #expect(rebuild.count == 0 && !rebuild.eager && !rebuild.exhausted)
        let first = rebuild.again()
        #expect(first && rebuild.count == 1 && !rebuild.eager)
        let second = rebuild.again()
        #expect(second && rebuild.count == 2 && rebuild.eager)
    }

    @Test func itIsNeverMadeAnewWithoutEnd() {
        var rebuild = FeedRebuild()
        let made = (0..<10).filter { _ in rebuild.again() }.count
        #expect(made == 2 && rebuild.count == 2 && rebuild.exhausted)
    }

    @Test func aLandingGivesTheTriesBackAndKeepsTheScrollView() {
        var rebuild = FeedRebuild()
        _ = rebuild.again()
        rebuild.landed()
        #expect(rebuild.count == 1 && !rebuild.exhausted)
        let again = rebuild.again()
        #expect(again && rebuild.count == 2 && !rebuild.eager)
    }

    @Test func aFeedWithEveryRowBuiltStaysSo() {
        var rebuild = FeedRebuild()
        _ = rebuild.again()
        _ = rebuild.again()
        rebuild.landed()
        _ = rebuild.again()
        #expect(rebuild.eager)
    }
}
