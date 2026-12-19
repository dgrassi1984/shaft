import Foundation
import Observation

/// One thing an instance waits on the operator for (`GET /app/v1/waiting`, docs/app-api.md): an approval, a question
/// with choices, a due reminder, or a Contacts message to decide on. An open conversation is not one: the instance
/// waits on nothing there (its state says "in conversation").
public struct WaitingItem: Codable, Sendable, Equatable, Identifiable {
    /// A string, so a kind added by a newer server shows as a plain row and hides nothing.
    public let kind: String
    /// Unique within its kind.
    public let itemID: String
    public let instance: String?
    public let title: String
    public let detail: String?
    /// When it started waiting.
    public let at: Date?
    /// When it stops waiting on its own: an approval expires.
    public let until: Date?
    /// The chat that holds a question: "from" for Main, a thread's id.
    public let cid: String?
    /// A question's feed item, to scroll to.
    public let key: String?
    /// A reminder's revision, so it is completed as it was shown; nil from an older server.
    public let rev: Int?

    public var id: String { "\(kind):\(itemID)" }

    public enum Kind: String, Sendable, CaseIterable {
        case approval, question, reminder, contact
    }

    public var knownKind: Kind? { Kind(rawValue: kind) }

    enum CodingKeys: String, CodingKey {
        case kind, itemID = "id", instance, title, detail, at, until, cid, key, rev
    }

    public init(kind: String, itemID: String, instance: String?, title: String, detail: String? = nil,
                at: Date? = nil, until: Date? = nil, cid: String? = nil, key: String? = nil, rev: Int? = nil) {
        self.kind = kind
        self.itemID = itemID
        self.instance = instance
        self.title = title
        self.detail = detail
        self.at = at
        self.until = until
        self.cid = cid
        self.key = key
        self.rev = rev
    }

    /// The chat a question opens.
    public var chat: ChatTarget? {
        guard let instance, let cid, knownKind == .question else { return nil }
        return ChatTarget(instance: instance, cid: cid)
    }
}

public struct WaitingResponse: Codable, Sendable, Equatable {
    public let items: [WaitingItem]
    public let count: Int
    public let byInstance: [String: Int]
}

/// The counts `GET /app/v1/instances` carries for the sidebar's Waiting for you row; nil from a server before it.
public struct WaitingCounts: Codable, Sendable, Equatable {
    public let count: Int
    public let byInstance: [String: Int]

    public init(count: Int, byInstance: [String: Int]) {
        self.count = count
        self.byInstance = byInstance
    }
}

/// What `POST /app/v1/waiting/ignore` sends: some questions by key, or every question older than a number of days.
public struct WaitingIgnoreRequest: Encodable, Sendable, Equatable {
    public var questions: [String]?
    public var olderThanDays: Int?

    public static func questions(_ keys: [String]) -> WaitingIgnoreRequest { .init(questions: keys, olderThanDays: nil) }
    public static func olderThan(days: Int) -> WaitingIgnoreRequest { .init(questions: nil, olderThanDays: days) }
}

public struct WaitingIgnoreResponse: Decodable, Sendable, Equatable {
    public let ignored: Int
    public let skipped: [String]

    public init(ignored: Int, skipped: [String]) {
        self.ignored = ignored
        self.skipped = skipped
    }
}

/// A question the Waiting for you list asked to show: the chat opens on it, then scrolls to it.
public struct QuestionFocus: Hashable, Sendable {
    public let chat: ChatTarget
    public let key: String

    public init(chat: ChatTarget, key: String) {
        self.chat = chat
        self.key = key
    }
}

@MainActor
@Observable
public final class WaitingStore {
    public private(set) var items: [WaitingItem] = []
    public private(set) var loaded = false
    public private(set) var error: String?
    @ObservationIgnored private let client: APIClient
    @ObservationIgnored private var etag: String?
    @ObservationIgnored private var generation = 0

    public init(client: APIClient) {
        self.client = client
    }

    /// The items for one kind, in the server's order (oldest first).
    public func items(_ kind: WaitingItem.Kind) -> [WaitingItem] {
        items.filter { $0.knownKind == kind }
    }

    /// Kinds a newer server added: shown together, last.
    public var otherItems: [WaitingItem] { items.filter { $0.knownKind == nil } }

    /// Ignore questions (the row's Ignore, the toolbar's Ignore Older): the server archives them as a dismissal, and
    /// they leave the list and the chat's open questions. The rows go at once; a refusal reloads the list and says so.
    @discardableResult
    public func ignore(_ request: WaitingIgnoreRequest) async -> Bool {
        if let keys = request.questions {
            items.removeAll { $0.knownKind == .question && keys.contains($0.itemID) }
        }
        generation += 1            // a read started before this must not bring the rows back
        etag = nil
        do {
            _ = try await client.ignoreWaiting(request)
            await refresh()
            return true
        } catch {
            await refresh()
            self.error = APIError.from(error)?.message ?? "Could not ignore: \(error.localizedDescription)"
            return false
        }
    }

    public func refresh() async {
        await client.restoreCached("/app/v1/waiting", as: WaitingResponse.self,
                                   if: { !loaded && generation == 0 }) { value, tag in
            items = value.items
            etag = tag
            loaded = true
        }
        guard !Task.isCancelled else { return }
        generation += 1
        let request = generation
        do {
            let response = try await client.waiting(etag: etag)
            guard request == generation else { return }
            if case .value(let answer, let etag) = response {
                items = answer.items
                self.etag = etag
            }
            loaded = true
            error = nil
        } catch {
            guard request == generation, let error = APIError.from(error) else { return }
            self.error = error.message
        }
    }
}
