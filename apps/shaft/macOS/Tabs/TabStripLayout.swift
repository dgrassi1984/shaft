import CoreGraphics

/// Where each tab sits in the strip, worked out from the room there is rather than measured: a drag asks it which place
/// the pointer is over, and measured frames lag a frame behind the tabs they describe.
struct TabStripLayout: Equatable {
    static let height: CGFloat = 36
    static let pinnedWidth: CGFloat = 38
    static let least: CGFloat = 96
    static let most: CGFloat = 220

    /// The room for the tabs, the chat's own and the + button aside.
    let room: CGFloat
    let pinned: Int
    let others: Int

    /// The unpinned tabs share what is left, within bounds; past the least the strip scrolls.
    var tabWidth: CGFloat {
        guard others > 0 else { return Self.most }
        let left = room - CGFloat(pinned) * Self.pinnedWidth
        return min(Self.most, max(Self.least, (left / CGFloat(others)).rounded(.down)))
    }

    func width(at index: Int) -> CGFloat { index < pinned ? Self.pinnedWidth : tabWidth }

    /// A tab's left edge.
    func x(at index: Int) -> CGFloat {
        CGFloat(min(index, pinned)) * Self.pinnedWidth + CGFloat(max(0, index - pinned)) * tabWidth
    }

    /// Hit testing for clicks: the empty space before and after the row has no tab.
    func tab(at x: CGFloat) -> Int? {
        guard x >= 0, x < self.x(at: pinned + others) else { return nil }
        let start = self.x(at: pinned)
        if x < start { return Int(x / Self.pinnedWidth) }
        return pinned + Int((x - start) / tabWidth)
    }

    /// The place a tab dragged with its centre at `x` takes among its own kind: a pinned tab stays among the pinned.
    func index(at x: CGFloat, pinned isPinned: Bool) -> Int {
        if isPinned {
            return min(max(0, Int((x / Self.pinnedWidth).rounded(.down))), max(0, pinned - 1))
        }
        let start = CGFloat(pinned) * Self.pinnedWidth
        return pinned + min(max(0, Int(((x - start) / tabWidth).rounded(.down))), max(0, others - 1))
    }
}

/// What letting a dragged tab go does, by where the pointer is.
enum TabDrop: Equatable {
    /// Over the strip: the tab takes its place there.
    case strip
    /// Over the left or right part of the page: the tab shows beside the chat, on that side.
    case leading, trailing
    /// Outside the window: a window of its own.
    case window
    /// Over the middle of the page: nothing, the tab goes back.
    case none

    /// `window` and `content` in the same space as `point`; `content` is the page under the strip. The strip keeps a
    /// tab a little past its foot, so a hand that drifts while reordering does not split the window.
    static func at(_ point: CGPoint, content: CGRect, window: CGRect) -> TabDrop {
        guard window.contains(point) else { return .window }
        if point.y < content.minY + 24 { return .strip }
        guard content.contains(point) else { return .none }
        let share = (point.x - content.minX) / max(1, content.width)
        if share >= 0.6 { return .trailing }
        if share <= 0.4 { return .leading }
        return .none
    }
}

/// How the window is shared between the chat and the page beside it.
enum SplitLayout {
    static let chatMinimum: CGFloat = 380
    static let pageMinimum: CGFloat = 340

    /// The page's width: the share asked for, leaving the chat its least.
    static func pageWidth(_ fraction: Double, in width: CGFloat) -> CGFloat {
        let most = max(0, width - chatMinimum - 1)
        return min(most, max(min(pageMinimum, most), (width * fraction).rounded()))
    }

    /// Whether a click at `x` (from the pages' left edge) is on the page rather than the chat.
    static func onPage(_ x: CGFloat, fraction: Double, leading: Bool, in width: CGFloat) -> Bool {
        let page = pageWidth(fraction, in: width)
        return leading ? x <= page : x >= width - page
    }
}

/// The pages kept in memory behind the one on screen, the latest shown last.
enum KeptPages {
    /// An artifact's page is a web view of its own: more than these and the Mac pays for pages nobody looks at.
    static let most = 6

    /// Once `shown` is on screen: the latest ones, and any that holds something of the operator's (text being edited,
    /// suggestions not sent), which would go with it.
    static func after(_ shown: [String], in kept: [String], holds: (String) -> Bool) -> [String] {
        let all = kept.filter { !shown.contains($0) } + shown
        let recent = Set(all.suffix(most))
        return all.filter { recent.contains($0) || holds($0) }
    }
}
