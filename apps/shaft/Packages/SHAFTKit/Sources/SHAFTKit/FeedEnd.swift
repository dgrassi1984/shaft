import Foundation

/// Where a reader is relative to the end of a chat's feed, and which pill that calls for.
///
/// The pill is worked out from this state where it is drawn, never copied elsewhere with `onChange`: SwiftUI skips an
/// action that would run several times in one frame, so a copy could keep "↓ New below" at the very end of a chat, over
/// its last lines, where neither scrolling nor a tap changed anything any more.
public struct FeedEnd: Equatable, Sendable {
    /// The end of the feed within 40 points of the visible part (pinned there), within 200 (no pill), or further.
    public enum Distance: Equatable, Sendable {
        case atEnd, near, far

        public init(_ points: Double) {
            self = points < 40 ? .atEnd : points > 200 ? .far : .near
        }
    }

    public enum Pill: Equatable, Sendable {
        case latest, newBelow
    }

    /// The feed follows its end as it grows or moves.
    public private(set) var pinned = true
    public private(set) var distance = Distance.atEnd
    /// Something arrived below while the reader was scrolled up.
    public private(set) var newBelow = false
    /// A finger (or the wheel) is moving the feed.
    public private(set) var interacting = false
    /// The feed was sent to its end and has not been seen to stay there yet (`landed`).
    public private(set) var landing = false

    public init() {}

    public var pill: Pill? {
        guard !pinned && distance == .far else { return nil }
        return newBelow ? .newBelow : .latest
    }

    /// The feed may be moved to its end: it follows it, and the reader is not moving it.
    public var follows: Bool { pinned && !interacting }

    public mutating func measured(_ new: Distance) {
        distance = new
        if new == .atEnd {
            newBelow = false
            if !interacting { pinned = true }
        }
    }

    /// The reader began to move the feed (`touched`: a finger is down, not moving yet).
    public mutating func moving(touched: Bool) {
        interacting = true
        landing = false
        if !touched { pinned = false }
    }

    /// The reader let go or the feed came to rest, `new` from its end as measured now, which holds over the band
    /// reported: SwiftUI may have skipped a report. Except for a feed still pinned, which no reader moved: it can
    /// rest while a reply grows or its rows are being measured, and unpinned there it would stop following its end.
    /// True when the feed should go to its end: a move there came to rest short of it.
    public mutating func released(at new: Distance) -> Bool {
        let short = landing && new != .atEnd
        interacting = false
        if new == .atEnd || !pinned { distance = new }
        pinned = distance == .atEnd || short
        if pinned { newBelow = false }
        return short
    }

    /// The feed moves by itself (a jump's animation).
    public mutating func animating() { interacting = false }

    /// A new last row. True when the feed should go to it.
    public mutating func arrived() -> Bool {
        if follows { landing = true } else { newBelow = true }
        return follows
    }

    /// The reader asked for the end.
    public mutating func jumped() {
        landing = true
        pinned = true
        newBelow = false
    }

    /// The feed stayed at its end, or enough was tried: one still far from it is the reader's again, with the pill.
    public mutating func landed() {
        landing = false
        if distance == .far { pinned = false }
    }

    /// The reader asked for another place in the feed.
    public mutating func left() {
        pinned = false
        landing = false
    }
}
