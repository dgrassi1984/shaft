import CoreGraphics
import Testing

struct TabStripTests {
    /// Regression (2026-12-24): short titles left a wide blank before the next tab.
    @Test func shortTabsHugTheirTitles() {
        let layout = TabStripLayout(room: 1000, pinned: 0, naturals: [110, 125])
        #expect(layout.width(at: 0) == 110)
        #expect(layout.width(at: 1) == 125)
        #expect(layout.x(at: 1) == 110)
    }

    @Test func longTitlesAreCapped() {
        let layout = TabStripLayout(room: 1000, pinned: 0, naturals: [300])
        #expect(layout.width(at: 0) == 220)
    }

    @Test func onlyTheWidestTabsShrink() {
        let layout = TabStripLayout(room: 555, pinned: 0, naturals: [220, 110, 125, 200])
        #expect((0..<4).map { layout.width(at: $0) } == [160, 110, 125, 160])
    }

    @Test func tabsScrollPastTheLeastAndShorterTabsStayShort() {
        let layout = TabStripLayout(room: 0, pinned: 1, naturals: [220, 80, 110])
        #expect((0..<4).map { layout.width(at: $0) } == [38, 104, 80, 104])
        #expect(TabStripLayout(room: 0, pinned: 0, naturals: []).x(at: 0) == 0)
        #expect(TabStripLayout(room: 0, pinned: 3, naturals: []).x(at: 3) == 114)
    }

    @Test func widthsRoundDownToFitTheRoom() {
        let layout = TabStripLayout(room: 392.5, pinned: 1, naturals: [105, 220, 220])
        #expect((0..<4).map { layout.width(at: $0) } == [38, 105, 124, 124])
        #expect(layout.x(at: 4) <= 392.5)
    }

    @Test func aDraggedTabTakesThePlaceUnderIt() {
        let layout = TabStripLayout(room: 638, pinned: 1, naturals: [150, 150, 150, 150])
        #expect(layout.x(at: 0) == 0)
        #expect(layout.x(at: 1) == 38)
        #expect(layout.x(at: 3) == 338)
        #expect(layout.index(at: 100, dragging: 2) == 1)
        #expect(layout.index(at: 345, dragging: 2) == 3)
        #expect(layout.index(at: 5000, dragging: 2) == 4)
    }

    @Test func aTabStaysAmongItsKind() {
        let layout = TabStripLayout(room: 700, pinned: 2, naturals: [100, 150, 200])
        #expect(layout.x(at: 2) == 76)
        #expect(layout.x(at: 3) == 176)
        #expect(layout.index(at: -50, dragging: 4) == 2)
        #expect(layout.index(at: 600, dragging: 0) == 1)
        #expect(layout.index(at: -5, dragging: 1) == 0)
    }

    @Test func unequalTabsDoNotSwapBackUnderAStillPointer() {
        let naturals: [CGFloat] = [100, 220]
        let layout = TabStripLayout(room: 320, pinned: 0, naturals: naturals)
        for index in naturals.indices {
            #expect(layout.index(at: 159.5, dragging: index) == 0)
            #expect(layout.index(at: 160, dragging: index) == 1)
            for x in 0...320 {
                let point = CGFloat(x)
                let place = layout.index(at: point, dragging: index)
                var moved = naturals
                let width = moved.remove(at: index)
                moved.insert(width, at: place)
                let reordered = TabStripLayout(room: 320, pinned: 0, naturals: moved)
                #expect(reordered.index(at: point, dragging: place) == place)
            }
        }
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

    @Test func aTabLetGoOverTheSidebarPinsThere() {
        let window = CGRect(x: 0, y: 0, width: 1100, height: 760)
        let content = CGRect(x: 260, y: 88, width: 840, height: 672)
        let sidebar = CGRect(x: 0, y: 0, width: 260, height: 760)
        func drop(_ x: CGFloat, _ y: CGFloat) -> TabDrop {
            .at(CGPoint(x: x, y: y), content: content, window: window, sidebar: sidebar)
        }
        #expect(drop(100, 400) == .sidebar)
        #expect(drop(100, 70) == .sidebar)
        #expect(drop(500, 70) == .strip)
        #expect(drop(1000, 400) == .trailing)
        #expect(TabDrop.at(CGPoint(x: 100, y: 400), content: content, window: window, sidebar: .zero) == .none)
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
