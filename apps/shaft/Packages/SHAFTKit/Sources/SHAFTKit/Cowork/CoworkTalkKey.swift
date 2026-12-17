import Foundation

public struct CoworkTalkKey {
    public static let tapThreshold: TimeInterval = 0.3

    public enum Action { case begin, latch, finish }

    public private(set) var latched = false
    private var pressedAt: TimeInterval?

    public init() {}

    public mutating func press(at: TimeInterval) -> Action? {
        guard pressedAt == nil else { return nil }
        if latched {
            latched = false
            return .finish
        }
        pressedAt = at
        return .begin
    }

    public mutating func release(at: TimeInterval) -> Action? {
        guard let pressedAt else { return nil }
        self.pressedAt = nil
        if at < pressedAt + Self.tapThreshold {
            latched = true
            return .latch
        }
        return .finish
    }

    public mutating func reset() {
        latched = false
        pressedAt = nil
    }
}
