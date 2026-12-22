import Foundation

/// Requests in send order while active, and the last five in the order they finished.
public struct CoworkQueue: Sendable {
    public struct Request: Sendable, Equatable, Identifiable {
        public let id: String
        public let text: String
        public let created: TimeInterval
        public fileprivate(set) var state: State
    }

    public enum State: Sendable, Equatable {
        case sending, queued, working
        case done(CoworkDelivery.Delivery, line: String)
        case failed(reason: String)
    }

    public private(set) var active: [Request] = []
    public private(set) var finished: [Request] = []

    public init() {}

    public mutating func enqueue(_ message: OutgoingMessage, created: TimeInterval) {
        guard !active.contains(where: { $0.id == message.mid }),
              !finished.contains(where: { $0.id == message.mid }) else { return }
        active.append(Request(id: message.mid, text: message.text, created: created, state: .sending))
    }

    public mutating func removeFailed(id: String) {
        finished.removeAll { request in
            guard request.id == id, case .failed = request.state else { return false }
            return true
        }
    }

    /// The stream or feed may advance a request before the send is acknowledged. Late events leave it advanced.
    public mutating func transition(id: String, to state: State) {
        guard let index = active.firstIndex(where: { $0.id == id }) else { return }
        switch (active[index].state, state) {
        case (_, .done), (_, .failed):
            active[index].state = state
            finished.append(active.remove(at: index))
            if finished.count > 5 { finished.removeFirst() }
        case (.sending, .queued), (.sending, .working), (.queued, .working):
            active[index].state = state
        default:
            break
        }
    }
}
