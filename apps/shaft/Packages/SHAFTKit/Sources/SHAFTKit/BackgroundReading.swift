import Foundation

/// A value that is slow to read, asked for again and again on the main thread: each ask answers with the last reading
/// and starts the next one in the background. Core Audio takes some 35 ms to say who uses the microphone, and over a
/// second when it is busy; read on the main thread every second or two, it stalled the chat.
@MainActor
public final class BackgroundReading<Value: Sendable & Equatable> {
    /// Called when a background reading differs from the one before it.
    public var onChange: (@MainActor () -> Void)?
    private let read: @Sendable () -> Value
    private var last: (value: Value, at: TimeInterval)?
    private var refreshing = false

    public init(_ read: @escaping @Sendable () -> Value) { self.read = read }

    /// The last reading. With none, or one from before a pause in the asking, it reads here and now: the first answer
    /// must be true of this moment. While a reading is late the last one stands, however old.
    public func value(at now: TimeInterval) -> Value { reading(at: now).value }

    /// The same, with when it was read.
    public func reading(at now: TimeInterval) -> (value: Value, at: TimeInterval) {
        guard let last, refreshing || now - last.at <= Self.fresh else { return (self.now(at: now), now) }
        if !refreshing, now - last.at >= Self.every { refresh(at: now) }
        return last
    }

    /// Read here and now, for a decision that cannot rest on the last reading.
    public func now(at now: TimeInterval) -> Value {
        let value = read()
        last = (value, now)
        return value
    }

    private static var every: TimeInterval { 0.5 }
    private static var fresh: TimeInterval { 5 }

    private func refresh(at now: TimeInterval) {
        refreshing = true
        Task.detached(priority: .userInitiated) { [read, weak self] in
            let value = read()
            await self?.finish(value, at: now)
        }
    }

    private func finish(_ value: Value, at start: TimeInterval) {
        refreshing = false
        if let last, last.at > start { return }   // read again, here and now, in the meantime
        let changed = last?.value != value
        last = (value, start)
        if changed { onChange?() }
    }
}
