import AppKit
import SwiftUI
import Testing

/// The tab under the mouse, in a window off screen and never shown: the strip along its top, the page under it.
@MainActor
struct TabAnchorsTests {
    @Observable final class Row {
        var build = 0
        var tabs = ["a", "b", "c", "d", "e"]
    }

    private struct Strip: View {
        let row: Row
        let anchors: TabAnchors
        let room: CGFloat
        var body: some View {
            ScrollView(.horizontal) {
                HStack(spacing: 0) {
                    ForEach(row.tabs, id: \.self) { tab in
                        Color.clear.frame(width: 100, height: 36).background(TabAnchor(tab: tab, anchors: anchors))
                    }
                }
            }
            .id(row.build)
            .frame(width: room, height: 36)
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        }
    }

    private func settle(_ window: NSWindow) async {
        for _ in 0..<10 {
            window.contentView?.layoutSubtreeIfNeeded()
            try? await Task.sleep(for: .milliseconds(20))
        }
    }

    private func window(_ row: Row, _ anchors: TabAnchors, room: CGFloat = 800) async -> NSWindow {
        let window = NSWindow(contentRect: NSRect(x: -10000, y: -10000, width: 800, height: 100),
                              styleMask: .borderless, backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = NSHostingView(rootView: Strip(row: row, anchors: anchors, room: room))
        await settle(window)
        return window
    }

    /// The window's content built again took the tabs' noted place with it: every wheel press on a tab was "not on a
    /// tab" and closed nothing (1.0.48 to 1.0.57, 2026-12-18).
    @Test func aTabIsFoundAfterTheStripIsBuiltAgain() async {
        let (row, anchors) = (Row(), TabAnchors())
        let window = await window(row, anchors)
        #expect(anchors.tab(at: NSPoint(x: 150, y: 82), in: window) == "b")
        row.build += 1
        await settle(window)
        #expect(anchors.tab(at: NSPoint(x: 150, y: 82), in: window) == "b")
        #expect(anchors.middle(of: "c", in: window) == NSPoint(x: 250, y: 82))
        #expect(anchors.tab(at: NSPoint(x: 550, y: 82), in: window) == nil)
    }

    /// Each tab answers for its own place only: one's visible part reached over its neighbours, and the wheel on a tab
    /// closed another (found driving the app, 2026-12-18).
    @Test func noTabAnswersForAnother() async {
        let (row, anchors) = (Row(), TabAnchors())
        let window = await window(row, anchors)
        for (index, tab) in row.tabs.enumerated() {
            for x in [1, 50, 99] {
                #expect(anchors.tab(at: NSPoint(x: index * 100 + x, y: 82), in: window) == tab)
                #expect(anchors.tab(at: NSPoint(x: index * 100 + x, y: 18), in: window) == nil)      // the page under it
            }
        }
    }

    @Test func aMovedOrClosedTabIsFoundWhereItIsNow() async {
        let (row, anchors) = (Row(), TabAnchors())
        let window = await window(row, anchors)
        row.tabs = ["c", "a"]
        await settle(window)
        #expect(anchors.tab(at: NSPoint(x: 50, y: 82), in: window) == "c")
        #expect(anchors.tab(at: NSPoint(x: 150, y: 82), in: window) == "a")
        #expect(anchors.tab(at: NSPoint(x: 250, y: 82), in: window) == nil)
    }

    /// Past the strip's edge a tab is cut: the + button there is not on it. Nor is another window's point.
    @Test func onlyWhatShowsOfATabInItsOwnWindowCounts() async {
        let (row, anchors) = (Row(), TabAnchors())
        let window = await window(row, anchors, room: 120)
        #expect(anchors.tab(at: NSPoint(x: 110, y: 82), in: window) == "b")
        #expect(anchors.tab(at: NSPoint(x: 150, y: 82), in: window) == nil)
        let other = await self.window(Row(), TabAnchors())
        #expect(anchors.tab(at: NSPoint(x: 50, y: 82), in: other) == nil)
    }
}
