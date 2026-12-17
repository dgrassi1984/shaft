import Foundation
import Observation

/// A comment the composer handed off: a new thread (on `target`, a document's path or an artifact's slug), a reply or
/// an edit, with its own post id so a retry writes it once.
public struct OutgoingComment: Identifiable, Equatable {
    public enum Kind: Equatable {
        case newThread(anchor: CommentAnchor?, target: String?)
        case reply(thread: String)
        case edit(pid: String)
    }

    public enum State: Equatable {
        case sending
        case failed(String)
    }

    public var id: String { pid }
    public let pid: String
    public let kind: Kind
    public let text: String
    public let send: CommentDelivery
    public fileprivate(set) var state: State = .sending

    public init(pid: String, kind: Kind, text: String, send: CommentDelivery) {
        self.pid = pid
        self.kind = kind
        self.text = text
        self.send = send
    }
}

/// Comments on their way to the server, per store: the composer closes as soon as Send is pressed (it used to wait for
/// the write and the reloads after it, seconds while the instance was busy) and the comment shows here until the
/// server's copy is read back; a failure keeps its text, with Retry and Discard, and never blocks the screen.
@MainActor @Observable
public final class CommentOutbox {
    public private(set) var items: [OutgoingComment] = []
    @ObservationIgnored private var attempts: [String: (
        id: UUID, perform: @MainActor () async -> (Bool, String?)
    )] = [:]

    public init() {}

    /// One outbox per instance and kind of store: a pop out's or a Mac document window's own store shares the panel's,
    /// so a comment still sending or failed when that window closes stays on screen in the panel.
    private static var shared: [String: CommentOutbox] = [:]

    public static func shared(_ key: String) -> CommentOutbox {
        if let outbox = shared[key] { return outbox }
        let outbox = CommentOutbox()
        shared[key] = outbox
        return outbox
    }

    /// The write should return success after refreshing the server's threads.
    public func submit(_ item: OutgoingComment, perform: @escaping @MainActor () async -> (Bool, String?)) {
        var sending = item
        sending.state = .sending
        if let index = items.firstIndex(where: { $0.pid == item.pid }) {
            items[index] = sending
        } else {
            items.append(sending)
        }
        let attempt = UUID()
        attempts[item.pid] = (attempt, perform)
        Task { [weak self] in
            let (ok, message) = await perform()
            guard let self, attempts[item.pid]?.id == attempt else { return }
            if ok {
                discard(item.pid)
            } else if let index = items.firstIndex(where: { $0.pid == item.pid }) {
                items[index].state = .failed(message ?? "Not sent")
            }
        }
    }

    public func retry(_ pid: String) {
        guard let item = items.first(where: { $0.pid == pid }), case .failed = item.state,
              let perform = attempts[pid]?.perform else { return }
        submit(item, perform: perform)
    }

    public func discard(_ pid: String) {
        attempts.removeValue(forKey: pid)
        items.removeAll { $0.pid == pid }
    }
}
