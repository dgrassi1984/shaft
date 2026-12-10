import Foundation

/// The watch keeps just enough information to route an answer after the app has quit.
public struct WatchMailboxPending: Codable, Equatable, Sendable {
    public enum Target: Codable, Equatable, Sendable {
        case instances
        case latest(String)
        case send(instance: String, mid: String)
    }

    public let id: UUID
    public let keyID: String
    public let created: Date
    public let target: Target

    public init(envelope: MailboxEnvelope, request: WatchRequest) {
        id = envelope.id
        keyID = envelope.keyID
        created = envelope.created
        switch request {
        case .instances: target = .instances
        case .latest(let instance): target = .latest(instance)
        case .send(let instance, _, let mid): target = .send(instance: instance, mid: mid)
        }
    }

    public var pollUntil: Date { created.addingTimeInterval(120) }

    public func matches(_ item: MailboxItem) -> Bool {
        guard case .answer(let requestID, let answer) = item, requestID == id else { return false }
        switch (target, answer) {
        case (.send(let instance, let mid), .pushed(let reply)):
            return reply.instance == instance && reply.mid == mid
        case (.send, .immediate(let value)):
            return value.error != nil
        case (.latest(let instance), .immediate(let value)):
            return value.reply.map { $0.instance == instance && $0.mid == nil } ?? true
        case (.instances, .immediate(let value)):
            return value.reply == nil && value.said == nil
        default:
            return false
        }
    }
}
