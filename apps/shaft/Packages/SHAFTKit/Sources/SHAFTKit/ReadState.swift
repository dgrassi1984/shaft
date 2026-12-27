import Foundation

/// What a page knows about one read behind it. Rows restored from the disk are shown but answer nothing: a page says it
/// is empty only when the server said so, and the last read of it did not fail. A cancelled read changes nothing.
public struct ReadState: Equatable, Sendable {
    /// The server has answered for what is asked now, changed or not (200 or 304).
    public private(set) var answered = false
    /// Why the last read failed, until one succeeds.
    public private(set) var failure: String?

    public init() {}

    public var confirmed: Bool { answered && failure == nil }

    public mutating func succeed() {
        answered = true
        failure = nil
    }

    public mutating func fail(_ message: String) { failure = message }

    /// A thrown read. A cancellation is no answer and no failure.
    public mutating func fail(_ error: Error) {
        if let api = APIError.from(error) { failure = api.message }
    }

    /// What is asked changed (another instance, filter or query): nothing is known of it yet.
    public mutating func reset() { self = ReadState() }

    /// Nothing to show, and not known to be empty: the page says it is loading.
    public func isPending(hasRows: Bool) -> Bool { !hasRows && !answered && failure == nil }

    /// Rows last known, before the server has answered.
    public func isUpdating(hasRows: Bool) -> Bool { hasRows && !answered && failure == nil }

    /// Truly empty.
    public func isEmpty(hasRows: Bool) -> Bool { !hasRows && confirmed }

    /// Several reads behind one page: answered when all are, failed when any is. The same message is said once.
    public static func all(_ states: [ReadState]) -> ReadState {
        var joined = ReadState()
        joined.answered = states.allSatisfy(\.answered)
        let messages = states.compactMap(\.failure).reduce(into: [String]()) { if !$0.contains($1) { $0.append($1) } }
        joined.failure = messages.isEmpty ? nil : messages.joined(separator: "; ")
        return joined
    }
}
