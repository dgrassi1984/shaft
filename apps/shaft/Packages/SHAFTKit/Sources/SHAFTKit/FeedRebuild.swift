/// When the scroll view of a blank chat is made anew.
///
/// A lazy feed can open, or be left by a resize, past its last row: it draws nothing there, and going to its foot or its
/// last row again may change nothing. Until 1.1.2 it was sent there 120 times in ten seconds (the scroll bar trembled) and
/// then left blank until the reader scrolled up. Still blank after a few moves, the scroll view is made anew with every row
/// built: its heights are measured, not estimated. Made anew lazy, it stayed blank 11 times in 12 (2026-12-23).
public struct FeedRebuild: Equatable, Sendable {
    /// Moves to the end that leave the feed blank, one after the other, before its scroll view is made anew.
    public static let movesBefore = 5

    /// How many times the scroll view was made anew: its identity.
    public private(set) var count = 0
    /// Every row is built. It stays so while the chat is shown: going back would make the feed anew under the reader.
    public private(set) var eager = false
    /// Made anew since the feed last stayed at its end, or the reader last moved one that showed something.
    private var failures = 0

    public init() {}

    /// Nothing is left to try until `landed`.
    public var exhausted: Bool { failures >= 2 }

    /// The feed is blank. True when it is made anew.
    public mutating func again() -> Bool {
        guard !exhausted else { return false }
        failures += 1
        count += 1
        eager = true
        return true
    }

    /// The feed stayed at its end, or the reader moved one that shows something. A last row seen for a moment is not enough: it would give the
    /// tries back without end.
    public mutating func landed() { failures = 0 }
}
