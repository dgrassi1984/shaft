import CoreGraphics
import Testing
@testable import SHAFTKit

struct DrawerMotionTests {
    @Test func aStripOfTheChatStaysBesideTheDrawer() {
        #expect(DrawerMotion.width(window: 393) == 337)
        #expect(DrawerMotion.width(window: 320) == 275)
        #expect(DrawerMotion.width(window: 852) == DrawerMotion.widest)
        #expect(DrawerMotion.width(window: 0) == 0)
    }

    @Test func onlyASidewaysDragTowardsTheOtherStateMovesIt() {
        #expect(DrawerMotion.begins(velocity: CGPoint(x: 300, y: 40), open: false))
        #expect(!DrawerMotion.begins(velocity: CGPoint(x: -300, y: 40), open: false))
        #expect(DrawerMotion.begins(velocity: CGPoint(x: -300, y: 40), open: true))
        #expect(!DrawerMotion.begins(velocity: CGPoint(x: 300, y: 40), open: true))
        // A scroll of the feed that leans sideways is still a scroll.
        #expect(!DrawerMotion.begins(velocity: CGPoint(x: 300, y: 250), open: false))
        #expect(!DrawerMotion.begins(velocity: CGPoint(x: 0, y: 0), open: false))
    }

    @Test func itFollowsTheFingerAndStopsAtItsEnds() {
        #expect(DrawerMotion.progress(from: 0, translation: 150, width: 300) == 0.5)
        #expect(DrawerMotion.progress(from: 0, translation: -50, width: 300) == 0)
        #expect(DrawerMotion.progress(from: 1, translation: -75, width: 300) == 0.75)
        #expect(DrawerMotion.progress(from: 1, translation: 90, width: 300) == 1)
        #expect(DrawerMotion.progress(from: 1, translation: 90, width: 0) == 1)
        // Caught half-way through its own movement, it goes on from there.
        #expect(DrawerMotion.progress(from: 0.5, translation: -30, width: 300) == 0.4)
    }

    @Test func aFlickDecidesBeforeTheMiddle() {
        #expect(!DrawerMotion.opens(progress: 0.2, velocity: 0, width: 300))
        #expect(DrawerMotion.opens(progress: 0.2, velocity: 900, width: 300))
        #expect(DrawerMotion.opens(progress: 0.8, velocity: 0, width: 300))
        #expect(!DrawerMotion.opens(progress: 0.8, velocity: -900, width: 300))
    }
}
