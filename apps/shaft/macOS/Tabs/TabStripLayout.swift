import CoreGraphics

/// Where each tab sits in the strip, worked out from the room there is rather than measured: a drag asks it which place
/// the pointer is over, and measured frames lag a frame behind the tabs they describe.
struct TabStripLayout: Equatable {
    static let height: CGFloat = 36
    static let pinnedWidth: CGFloat = 38
    static let least: CGFloat = 104
    static let most: CGFloat = 220

    private let pinned: Int
    private let widths: [CGFloat]

    /// Keep the narrower tabs at their natural width. Past the least the strip scrolls.
    init(room: CGFloat, pinned: Int, naturals: [CGFloat]) {
        self.pinned = pinned
        let naturalWidths = naturals.map { min($0, Self.most) }
        let sorted = naturalWidths.sorted()
        var left = room - CGFloat(pinned) * Self.pinnedWidth
        var cap = Self.most
        for (index, width) in sorted.enumerated() {
            cap = max(Self.least, left / CGFloat(sorted.count - index))
            if width > cap { break }
            left -= width
        }
        widths = Array(repeating: Self.pinnedWidth, count: pinned)
            + naturalWidths.map { min($0, cap).rounded(.down) }
    }

    func width(at index: Int) -> CGFloat { widths[index] }

    /// A tab's left edge.
    func x(at index: Int) -> CGFloat {
        widths.prefix(index).reduce(0, +)
    }

    /// The slot nearest the dragged tab's left edge, laid out with that tab removed.
    func index(at x: CGFloat, dragging index: Int) -> Int {
        let kind = index < pinned ? 0..<pinned : pinned..<widths.count
        let edge = x - width(at: index) / 2
        var slot = kind.lowerBound
        var start = self.x(at: slot)
        for other in kind where other != index {
            let width = width(at: other)
            if edge < start + width / 2 { break }
            start += width
            slot += 1
        }
        return slot
    }
}

/// What letting a dragged tab go does, by where the pointer is.
enum TabDrop: Equatable {
    /// Over the sidebar: what the tab shows is pinned there.
    case sidebar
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
    static func at(_ point: CGPoint, content: CGRect, window: CGRect, sidebar: CGRect = .zero) -> TabDrop {
        guard window.contains(point) else { return .window }
        if !sidebar.isEmpty, sidebar.contains(point) { return .sidebar }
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
