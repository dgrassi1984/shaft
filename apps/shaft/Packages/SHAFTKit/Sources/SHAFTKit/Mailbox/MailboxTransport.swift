import Foundation

public struct MailboxChanges: Sendable {
    public let items: [MailboxEnvelope]
    public let token: Data

    public init(items: [MailboxEnvelope], token: Data) {
        self.items = items
        self.token = token
    }
}

public protocol MailboxTransport: Sendable {
    func put(_ item: MailboxEnvelope) async throws
    func changes(since token: Data?) async throws -> MailboxChanges
    func delete(_ id: UUID) async throws
}

public struct MailboxUnavailable: LocalizedError, Sendable {
    public let message: String
    public let retryAfter: TimeInterval

    public let requiresSignIn: Bool

    public init(_ message: String, retryAfter: TimeInterval = 0) {
        self.init(message, retryAfter: retryAfter, requiresSignIn: false)
    }

    init(_ message: String, retryAfter: TimeInterval = 0, requiresSignIn: Bool) {
        self.message = message
        self.retryAfter = retryAfter
        self.requiresSignIn = requiresSignIn
    }

    public var errorDescription: String? { message }
}
