import CoreGraphics

/// How the iPhone's conversation drawer follows a finger: 0 is closed, 1 is open.
public enum DrawerMotion {
    /// The most the drawer takes of the window: the strip of chat left beside it says where one is, and closes it.
    public static let share: CGFloat = 0.86
    /// As wide as the iPad's sidebar at most (a phone on its side, an unfolded one).
    public static let widest: CGFloat = 380
    /// Where a drag opens the drawer whatever lies under the finger, from the screen's leading edge.
    public static let edge: CGFloat = 24
    /// How far ahead a flick counts.
    static let foresight: CGFloat = 0.15

    public static func width(window: CGFloat) -> CGFloat {
        min(widest, (window * share).rounded(.down))
    }

    /// Whether a drag starting with this velocity moves the drawer: mostly sideways (a scroll stays a scroll), and
    /// towards the side it is not on already.
    public static func begins(velocity: CGPoint, open: Bool) -> Bool {
        abs(velocity.x) > abs(velocity.y) * 1.5 && (open ? velocity.x < 0 : velocity.x > 0)
    }

    /// `start`: where the drawer stood as the finger took it, mid-way when it was still moving.
    public static func progress(from start: CGFloat, translation: CGFloat, width: CGFloat) -> CGFloat {
        guard width > 0 else { return start }
        return min(1, max(0, start + translation / width))
    }

    /// Whether the drawer is open once the finger leaves: past the middle, or thrown past it.
    public static func opens(progress: CGFloat, velocity: CGFloat, width: CGFloat) -> Bool {
        guard width > 0 else { return progress > 0.5 }
        return progress + velocity * foresight / width > 0.5
    }
}
