import Foundation
import Observation

/// One reply the operator has not read yet (docs/app-api.md §24.2, `GET /app/v1/unread`).
public struct UnreadReply: Codable, Sendable, Equatable, Identifiable {
    /// The feed item's key.
    public let key: String
    public let ts: Date?
    /// The reply as the chat shows it (Markdown).
    public let text: String
    public let attachments: [Attachment]
    public let maps: [ChatMap]

    public var id: String { key }

    public init(key: String, ts: Date?, text: String) {
        self.key = key
        self.ts = ts
        self.text = text
        self.attachments = []
        self.maps = []
    }

    private enum CodingKeys: String, CodingKey { case key, ts, text, attachments, maps }

    public init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        key = try container.decode(String.self, forKey: .key)
        ts = try container.decodeIfPresent(Date.self, forKey: .ts)
        text = try container.decode(String.self, forKey: .text)
        attachments = try container.decodeIfPresent([Attachment].self, forKey: .attachments) ?? []
        var boxes: [ChatMap] = []
        if var rows = try? container.nestedUnkeyedContainer(forKey: .maps) {
            while !rows.isAtEnd {
                let decoder = try rows.superDecoder()
                if let map = try? ChatMap(from: decoder) { boxes.append(map) }
            }
        }
        maps = boxes
    }
}

/// A conversation with replies not read yet: Main (`cid` "from") or one of an instance's threads.
public struct UnreadConversation: Codable, Sendable, Equatable, Identifiable {
    public let instance: String
    public let cid: String
    /// The thread's title; nil for Main.
    public let title: String?
    /// `"main"`, `"topic"`, `"meeting"` or `"reminder"`; a string, so a kind a newer server adds still shows.
    public let kind: String?
    /// When the newest unread reply came, as the server wrote it: sent back as is to mark it read, since the server
    /// compares its own stamps.
    public let last: String?
    /// The unread replies, oldest first (the newest ones when there are many).
    public let replies: [UnreadReply]
    /// Older unread replies left out of `replies`.
    public let more: Int
    /// As the feed's: changes when the mail the instance may read does.
    public private(set) var mailAccess: String?

    public var id: String { "\(instance)/\(cid)" }

    public var isMain: Bool { cid == "from" }

    /// The chat it opens.
    public var chat: ChatTarget { ChatTarget(instance: instance, cid: cid) }

    /// Every unread reply, those left out included.
    public var count: Int { replies.count + more }

    public var lastDate: Date? { last.flatMap(SHAFTJSON.parseStamp) }

    public init(instance: String, cid: String, title: String?, kind: String?, last: String?, replies: [UnreadReply],
                more: Int = 0) {
        self.instance = instance
        self.cid = cid
        self.title = title
        self.kind = kind
        self.last = last
        self.replies = replies
        self.more = more
    }

    private enum CodingKeys: String, CodingKey { case instance, cid, title, kind, last, replies, more }

    public init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        instance = try container.decode(String.self, forKey: .instance)
        cid = try container.decode(String.self, forKey: .cid)
        title = try container.decodeIfPresent(String.self, forKey: .title)
        kind = try container.decodeIfPresent(String.self, forKey: .kind)
        last = try container.decodeIfPresent(String.self, forKey: .last)
        replies = try container.decodeIfPresent([UnreadReply].self, forKey: .replies) ?? []
        more = try container.decodeIfPresent(Int.self, forKey: .more) ?? 0
    }
}

/// A document or artifact to open in the side panel of the chat that linked it.
public struct DocumentFocus: Hashable, Sendable {
    public let chat: ChatTarget
    public let path: String

    public init(chat: ChatTarget, path: String) {
        self.chat = chat
        self.path = path
    }
}

public struct UnreadResponse: Codable, Sendable, Equatable {
    public let conversations: [UnreadConversation]
}

/// What `POST /app/v1/unread/read` sends: each conversation read up to the newest reply the screen showed, so a reply
/// that arrives after it stays unread.
public struct UnreadReadRequest: Encodable, Sendable, Equatable {
    public struct Mark: Encodable, Sendable, Equatable {
        public let instance: String
        public let cid: String
        public let last: String

        public init(instance: String, cid: String, last: String) {
            self.instance = instance
            self.cid = cid
            self.last = last
        }
    }

    public let conversations: [Mark]

    /// The marks for what is on screen; a conversation without a time (nothing to bound it by) is left unread.
    public init(_ shown: [UnreadConversation]) {
        conversations = shown.compactMap { conversation in
            conversation.last.map { Mark(instance: conversation.instance, cid: conversation.cid, last: $0) }
        }
    }
}

public struct UnreadReadResponse: Decodable, Sendable, Equatable {
    public let marked: Int
    public let skipped: [String]
}

extension Array where Element == InstanceRow {
    /// The conversations with replies not read yet, across every instance: the sidebar's Unread count. Main and each
    /// thread count once; an older server that only says the instance is unread counts it once.
    public var unreadConversations: Int {
        reduce(0) { total, row in
            if row.unreadMain == nil && row.unreadThreads == nil { return total + (row.unread ? 1 : 0) }
            return total + (row.unreadMain == true ? 1 : 0) + (row.unreadThreads ?? 0)
        }
    }
}

/// The Unread screen's list: every reply not read yet, by conversation, newest conversation first.
@MainActor
@Observable
public final class UnreadStore {
    public private(set) var conversations: [UnreadConversation] = []
    public private(set) var loaded = false
    public private(set) var listRead = ReadState()
    public private(set) var actionError: String?
    public var error: String? { actionError ?? listRead.failure }
    @ObservationIgnored var onUnpaired: (@MainActor (APIError) -> Void)?
    @ObservationIgnored private let client: APIClient
    @ObservationIgnored private var etag: String?
    @ObservationIgnored private var generation = 0
    /// Conversations being marked read: a list read meanwhile (begun before the mark reached the server) does not bring
    /// them back.
    @ObservationIgnored private var marking: Set<String> = []

    public init(client: APIClient) {
        self.client = client
    }

    public var replies: Int { conversations.reduce(0) { $0 + $1.count } }

    /// Mark these read up to what the screen shows (Mark as Read, Mark All as Read). The rows go at once; a refusal
    /// reloads the list and says so.
    @discardableResult
    public func markRead(_ shown: [UnreadConversation]) async -> Bool {
        let request = UnreadReadRequest(shown)
        guard !request.conversations.isEmpty else { return true }
        let ids = Set(shown.map(\.id))
        conversations.removeAll { ids.contains($0.id) }
        marking.formUnion(ids)
        generation += 1            // a read started before this must not bring the rows back
        etag = nil
        do {
            let answer = try await client.markUnreadRead(request)
            marking.subtract(ids)
            await refresh()
            if !answer.skipped.isEmpty {
                actionError = answer.skipped.count == 1
                    ? "1 conversation could not be marked read."
                    : "\(answer.skipped.count) conversations could not be marked read."
                return false
            }
            return true
        } catch {
            marking.subtract(ids)
            await refresh()
            actionError = APIError.from(error)?.message ?? "Could not mark them read: \(error.localizedDescription)"
            return false
        }
    }

    func restore() async {
        guard !loaded, generation == 0,
              let cached = await client.cachedValue("/app/v1/unread", as: UnreadResponse.self),
              !Task.isCancelled, !loaded, generation == 0 else { return }
        conversations = cached.value.conversations
        etag = cached.etag
        loaded = true
    }

    public func refresh() async {
        await restore()
        guard !Task.isCancelled else { return }
        generation += 1
        let request = generation
        do {
            let response = try await client.unread(etag: etag)
            guard !Task.isCancelled, request == generation else { return }
            if case .value(let answer, let etag) = response {
                for conversation in answer.conversations {
                    MailPreviewCache.shared.access(conversation.instance, conversation.mailAccess)
                }
                conversations = answer.conversations.filter { !marking.contains($0.id) }
                self.etag = marking.isEmpty ? etag : nil
            }
            loaded = true
            listRead.succeed()
            actionError = nil
        } catch {
            guard !Task.isCancelled, request == generation, let error = APIError.from(error) else { return }
            listRead.fail(error)
            if error.isUnpaired { onUnpaired?(error) }
        }
    }
}

extension InstancesStore {
    /// The chat a reply from Unread goes into: the conversation's own store, so the answer is its draft and the chat
    /// opened later shows it; nil once the thread has ended (an earlier chat takes no message).
    public func replyChat(for conversation: UnreadConversation) -> ChatStore? {
        let ref = resolve(conversation.instance, conversation.chat.ref)
        guard !ref.isEarlier else { return nil }
        return chat(conversation.instance, ref)
    }
}
