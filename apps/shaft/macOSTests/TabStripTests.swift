import CoreGraphics
import Testing

struct TabStripTests {
    @Test func tabsShareTheRoomWithinBounds() {
        #expect(TabStripLayout(room: 1000, pinned: 0, others: 2).tabWidth == TabStripLayout.most)
        #expect(TabStripLayout(room: 638, pinned: 1, others: 4).tabWidth == 150)
        #expect(TabStripLayout(room: 300, pinned: 0, others: 12).tabWidth == TabStripLayout.least)
        #expect(TabStripLayout(room: 0, pinned: 3, others: 0).tabWidth == TabStripLayout.most)
    }

    @Test func aDraggedTabTakesThePlaceUnderIt() {
        let layout = TabStripLayout(room: 638, pinned: 1, others: 4)
        #expect(layout.x(at: 0) == 0)
        #expect(layout.x(at: 1) == 38)
        #expect(layout.x(at: 3) == 338)
        #expect(layout.index(at: 100, pinned: false) == 1)
        #expect(layout.index(at: 345, pinned: false) == 3)
        #expect(layout.index(at: 5000, pinned: false) == 4)
    }

    @Test func aTabStaysAmongItsKind() {
        let layout = TabStripLayout(room: 700, pinned: 2, others: 3)
        #expect(layout.index(at: -50, pinned: false) == 2)
        #expect(layout.index(at: 600, pinned: true) == 1)
        #expect(layout.index(at: -5, pinned: true) == 0)
    }

    @Test func aClickTakesTheTabUnderIt() {
        let layout = TabStripLayout(room: 376, pinned: 2, others: 2)
        #expect(layout.tab(at: -0.5) == nil)
        #expect(layout.tab(at: 0) == 0)
        #expect(layout.tab(at: 37.5) == 0)
        #expect(layout.tab(at: 38) == 1)
        #expect(layout.tab(at: 75.5) == 1)
        #expect(layout.tab(at: 76) == 2)
        #expect(layout.tab(at: 225.5) == 2)
        #expect(layout.tab(at: 226) == 3)
        #expect(layout.tab(at: 375.5) == 3)
        #expect(layout.tab(at: 376) == nil)
        #expect(layout.tab(at: 5000) == nil)
        #expect(TabStripLayout(room: 600, pinned: 0, others: 1).tab(at: 0) == 0)
        #expect(TabStripLayout(room: 600, pinned: 1, others: 0).tab(at: 38) == nil)
        #expect(TabStripLayout(room: 600, pinned: 0, others: 0).tab(at: 0) == nil)
    }

    @Test func whereATabIsLetGoDecides() {
        let window = CGRect(x: 0, y: 0, width: 1100, height: 760)
        let content = CGRect(x: 260, y: 88, width: 840, height: 672)
        func drop(_ x: CGFloat, _ y: CGFloat) -> TabDrop { .at(CGPoint(x: x, y: y), content: content, window: window) }
        #expect(drop(500, 70) == .strip)
        #expect(drop(1000, 100) == .strip)          // just under the strip: still reordering
        #expect(drop(1000, 400) == .trailing)
        #expect(drop(300, 400) == .leading)
        #expect(drop(680, 400) == .none)
        #expect(drop(100, 400) == .none)            // the sidebar
        #expect(drop(1200, 400) == .window)
        #expect(drop(500, -30) == .window)
    }

    /// Review finding (2026-12-18): suggestions not sent yet went with their page once six others had been shown.
    @Test func aPageThatHoldsSomethingStaysInMemory() {
        var kept: [String] = []
        for id in ["a", "b", "c", "d", "e", "f", "g", "h"] { kept = KeptPages.after([id], in: kept) { $0 == "a" } }
        #expect(kept == ["a", "c", "d", "e", "f", "g", "h"])
        #expect(KeptPages.after(["a"], in: kept) { _ in false } == ["d", "e", "f", "g", "h", "a"])
        #expect(KeptPages.after([], in: ["a"]) { _ in false } == ["a"])
    }

    @Test func aSplitLeavesTheChatItsLeastAndKnowsWhichSideIsClicked() {
        #expect(SplitLayout.pageWidth(0.5, in: 1000) == 500)
        #expect(SplitLayout.pageWidth(0.75, in: 800) == 800 - SplitLayout.chatMinimum - 1)
        #expect(SplitLayout.pageWidth(0.25, in: 1000) == SplitLayout.pageMinimum)
        #expect(SplitLayout.onPage(700, fraction: 0.5, leading: false, in: 1000))
        #expect(!SplitLayout.onPage(300, fraction: 0.5, leading: false, in: 1000))
        #expect(SplitLayout.onPage(300, fraction: 0.5, leading: true, in: 1000))
        #expect(!SplitLayout.onPage(700, fraction: 0.5, leading: true, in: 1000))
    }
}
