import Foundation

/// The watch keeps just enough information to route an answer after the app has quit.
public struct WatchMailboxPending: Codable, Equatable, Sendable {
    public enum Target: Codable, Equatable, Sendable {
        case instances
        case receipt(ReceiptEvent)
        case latest(String)
        case latestTurn(instance: String, mid: String)
        case send(instance: String, mid: String)
    }

    public let id: UUID
    public let keyID: String
    public let created: Date
    public let target: Target
    public var envelope: MailboxEnvelope?
    public var pollStarted: Date?

    public init(envelope: MailboxEnvelope, request: WatchRequest) {
        id = envelope.id
        keyID = envelope.keyID
        created = envelope.created
        self.envelope = envelope
        switch request {
        case .instances: target = .instances
        case .receipt(let event): target = .receipt(event)
        case .latest(let instance): target = .latest(instance)
        case .latestTurn(let instance, let mid, _): target = .latestTurn(instance: instance, mid: mid)
        case .send(let instance, _, let mid): target = .send(instance: instance, mid: mid)
        }
    }

    public var pollUntil: Date {
        let duration: TimeInterval = switch target {
        case .send, .latestTurn: 24 * 60 * 60
        case .instances, .latest, .receipt: 15 * 60
        }
        return (pollStarted ?? created).addingTimeInterval(duration)
    }

    /// The envelope stays pending until CloudKit confirms its put.
    public mutating func upload(using transport: any MailboxTransport) async throws {
        if let envelope {
            try await transport.put(envelope)
            try Task.checkCancellation()
            self.envelope = nil
        }
    }

    public static func pollDeadline(_ pending: some Sequence<WatchMailboxPending>, after now: Date) -> Date? {
        pending.map(\.pollUntil).filter { $0 > now }.max()
    }

    public static func pollInterval(_ pending: some Sequence<WatchMailboxPending>, after now: Date) -> TimeInterval {
        pollInterval(pending, after: now, fast: true)
    }

    public static func pollInterval(_ pending: some Sequence<WatchMailboxPending>, after now: Date,
                                    fast: Bool) -> TimeInterval {
        pending.filter { $0.pollUntil > now }.map { entry -> TimeInterval in
            let age = now.timeIntervalSince(entry.pollStarted ?? entry.created)
            if !fast { return age < 120 ? 15 : 60 }
            if age < 120 { return 2 }
            if age < 900 { return 10 }
            return 60
        }.min() ?? 10
    }

    public func matches(_ item: MailboxItem) -> Bool {
        guard case .answer(let requestID, let answer) = item, requestID == id else { return false }
        switch (target, answer) {
        case (.send(let instance, let mid), .pushed(let reply)):
            return reply.instance == instance && reply.mid == mid
        case (.send, .immediate(let value)):
            return value.error != nil
        case (.latest(let instance), .immediate(let value)):
            return value.reply.map { $0.instance == instance && $0.mid == nil } ?? true
        case (.latestTurn(let instance, let mid), .immediate(let value)):
            return value.reply.map { $0.instance == instance && $0.mid == mid } ?? true
        case (.instances, .immediate(let value)), (.receipt, .immediate(let value)):
            return value.reply == nil && value.said == nil
        default:
            return false
        }
    }
}

/// CloudKit authentication is retried when the Watch app next becomes active.
public struct WatchMailboxSignIn {
    public private(set) var canPoll = true

    public init() {}

    public mutating func becameActive() { canPoll = true }

    public mutating func record(_ error: any Error) {
        if (error as? MailboxUnavailable)?.requiresSignIn == true { canPoll = false }
    }
}
