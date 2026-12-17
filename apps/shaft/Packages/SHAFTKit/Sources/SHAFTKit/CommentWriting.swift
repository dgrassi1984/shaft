import Foundation

/// How a comment post goes: kept unsent (`""`), now (a chat message) or for the next cycle (§10.6).
public enum CommentDelivery: String, Sendable, CaseIterable {
    case keep = ""
    case now
    case cycle
}

/// What the comment views write through: a document's threads (DocumentsStore) or an artifact's (ArtifactsStore).
/// Each write reads what it changed again, so the threads on screen are the server's; `false` says it failed, with
/// `error` saying why.
@MainActor
public protocol CommentWriting: AnyObject {
    var error: APIError? { get }
    var outbox: CommentOutbox { get }
    /// A new thread on what is open (`anchor` nil: on the whole of it; on an artifact, text its page showed).
    func comment(anchor: CommentAnchor?, text: String, send: CommentDelivery, pid: String) async -> Bool
    func reply(thread: String, text: String, send: CommentDelivery, pid: String) async -> Bool
    func edit(pid: String, text: String) async -> Bool
    func deletePost(pid: String) async -> Bool
    func sendPost(pid: String, when: CommentDelivery) async -> Bool
    func setState(thread: String, resolved: Bool) async -> Bool
}

extension CommentWriting {
    @discardableResult
    public func comment(anchor: CommentAnchor?, text: String, send: CommentDelivery) async -> Bool {
        await comment(anchor: anchor, text: text, send: send, pid: APIClient.newPid())
    }

    @discardableResult
    public func reply(thread: String, text: String, send: CommentDelivery) async -> Bool {
        await reply(thread: thread, text: text, send: send, pid: APIClient.newPid())
    }
}
