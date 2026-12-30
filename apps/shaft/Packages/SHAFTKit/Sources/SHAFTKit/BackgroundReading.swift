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
    private var reading = false

    public init(_ read: @escaping @Sendable () -> Value) { self.read = read }

    /// The last reading. With none, or one from before a pause in the asking, it reads here and now: the first answer
    /// must be true of this moment. While a reading is late the last one stands, however old.
    public func value(at now: TimeInterval, every: TimeInterval = 0.5, fresh: TimeInterval = 5) -> Value {
        if let last, reading || now - last.at <= fresh {
            if !reading, now - last.at >= every { refresh(at: now) }
            return last.value
        }
        let value = read()
        last = (value, now)
        return value
    }

    private func refresh(at now: TimeInterval) {
        reading = true
        Task.detached(priority: .userInitiated) { [read, weak self] in
            let value = read()
            await self?.finish(value, at: now)
        }
    }

    private func finish(_ value: Value, at start: TimeInterval) {
        reading = false
        let changed = last?.value != value
        last = (value, start)
        if changed { onChange?() }
    }
}
