/// Keeps the screen awake while any reason is held. Dictation gets no touches, so iOS would lock the screen and end it.
@MainActor
public final class ScreenAwake {
    public static let shared = ScreenAwake()
    public var apply: (Bool) -> Void = { _ in }

    private var reasons: Set<String> = []
    public var isHeld: Bool { !reasons.isEmpty }

    public func hold(_ reason: String) {
        let wasHeld = isHeld
        reasons.insert(reason)
        if isHeld != wasHeld { apply(isHeld) }
    }

    public func release(_ reason: String) {
        let wasHeld = isHeld
        reasons.remove(reason)
        if isHeld != wasHeld { apply(isHeld) }
    }
}
