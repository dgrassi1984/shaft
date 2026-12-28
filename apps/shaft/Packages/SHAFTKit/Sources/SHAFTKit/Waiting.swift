import Foundation
import Observation

/// A work referenced by a waiting item (`work: {id, title}` in `GET /app/v1/waiting`).
public struct WorkRef: Codable, Sendable, Equatable, Hashable {
    public let id: String
    public let title: String

    public init(id: String, title: String) {
        self.id = id
        self.title = title
    }

    public init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        id = (try? container.decodeIfPresent(String.self, forKey: .id)) ?? ""
        title = (try? container.decodeIfPresent(String.self, forKey: .title)) ?? ""
    }
}

/// One item that needs the operator's attention (`GET /app/v1/waiting`, docs/app-api.md).
/// The feed also includes due reminders and meetings to name or file, which have their own sidebar badges.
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
    /// The chat that holds a question or ask: "from" for Main, a thread's id.
    public let cid: String?
    /// A question's feed item, to scroll to.
    public let key: String?
    private var file: String?
    private var text: String?
    /// A reminder's revision, so it is completed as it was shown; nil from an older server.
    public let rev: Int?
    /// The work this waiting item belongs to, if filed.
    public let work: WorkRef?
    /// Voices waiting for a name on a meeting; zero when only filing is needed.
    public let voices: Int?

    public var id: String { "\(kind):\(itemID)" }

    public enum Kind: String, Sendable, CaseIterable {
        case approval, question, ask, draft, reminder, contact, login, ssh, meeting
    }

    public var knownKind: Kind? { Kind(rawValue: kind) }

    /// Whether this item contributes to the Work badge.
    public var instanceWaits: Bool { Self.instanceWaits(for: knownKind) }

    static func instanceWaits(for kind: Kind?) -> Bool {
        switch kind {
        case .reminder, .meeting: false
        case .approval, .question, .ask, .draft, .contact, .login, .ssh, nil: true
        }
    }

    /// The work's title when filed, otherwise the item's own title.
    public var displayTitle: String {
        if let workTitle = work?.title, !workTitle.isEmpty { return workTitle }
        return title
    }

    enum CodingKeys: String, CodingKey {
        case kind, itemID = "id", instance, title, detail, at, until, cid, key, file, text, rev, work, voices
    }

    public init(kind: String, itemID: String, instance: String?, title: String, detail: String? = nil,
                at: Date? = nil, until: Date? = nil, cid: String? = nil, key: String? = nil, rev: Int? = nil,
                work: WorkRef? = nil) {
        self.init(kind: kind, itemID: itemID, instance: instance, title: title, detail: detail, at: at,
                  until: until, cid: cid, key: key, rev: rev, work: work, voices: nil)
    }

    public init(kind: String, itemID: String, instance: String?, title: String, detail: String? = nil,
                at: Date? = nil, until: Date? = nil, cid: String? = nil, key: String? = nil, rev: Int? = nil,
                work: WorkRef? = nil, voices: Int?) {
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
        self.work = work
        self.voices = voices
    }

    /// Lenient decoding: missing optional keys or malformed timestamps never drop a waiting row.
    public init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        kind = (try? container.decodeIfPresent(String.self, forKey: .kind)) ?? ""
        itemID = (try? container.decodeIfPresent(String.self, forKey: .itemID)) ?? ""
        instance = try? container.decodeIfPresent(String.self, forKey: .instance)
        title = (try? container.decodeIfPresent(String.self, forKey: .title)) ?? ""
        detail = try? container.decodeIfPresent(String.self, forKey: .detail)
        at = Self.decodeDate(container, forKey: .at)
        until = Self.decodeDate(container, forKey: .until)
        cid = try? container.decodeIfPresent(String.self, forKey: .cid)
        key = try? container.decodeIfPresent(String.self, forKey: .key)
        file = try? container.decodeIfPresent(String.self, forKey: .file)
        text = try? container.decodeIfPresent(String.self, forKey: .text)
        rev = try? container.decodeIfPresent(Int.self, forKey: .rev)
        voices = try? container.decodeIfPresent(Int.self, forKey: .voices)
        if let ref = try? container.decodeIfPresent(WorkRef.self, forKey: .work), !ref.id.isEmpty {
            work = ref
        } else {
            work = nil
        }
    }

    private static func decodeDate(_ container: KeyedDecodingContainer<CodingKeys>, forKey key: CodingKeys) -> Date? {
        if let date = try? container.decodeIfPresent(Date.self, forKey: key) { return date }
        if let text = try? container.decodeIfPresent(String.self, forKey: key) { return SHAFTJSON.parseStamp(text) }
        return nil
    }

    /// The chat a question or ask opens.
    public var chat: ChatTarget? {
        guard let instance, let cid, knownKind == .question || knownKind == .ask else { return nil }
        return ChatTarget(instance: instance, cid: cid)
    }
}

public struct WaitingResponse: Codable, Sendable, Equatable {
    public let items: [WaitingItem]
    /// The number of items an instance waits on, including unknown kinds.
    public let count: Int
    public let byInstance: [String: Int]

    public init(items: [WaitingItem], count: Int, byInstance: [String: Int]) {
        self.items = items
        self.count = count
        self.byInstance = byInstance
    }

    public init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        items = (try? container.decodeIfPresent([WaitingItem].self, forKey: .items)) ?? []
        count = (try? container.decodeIfPresent(Int.self, forKey: .count)) ?? items.filter(\.instanceWaits).count
        byInstance = (try? container.decodeIfPresent([String: Int].self, forKey: .byInstance)) ?? [:]
    }
}

/// The counts of items instances wait on, carried by `GET /app/v1/instances` for the Work badge.
public struct WaitingCounts: Codable, Sendable, Equatable {
    public let count: Int
    public let byInstance: [String: Int]

    public init(count: Int, byInstance: [String: Int]) {
        self.count = count
        self.byInstance = byInstance
    }
}

/// What `POST /app/v1/waiting/ignore` sends: some questions by key, every question older than a number of days,
/// or ask, draft and meeting items by their `<kind>:<id>` ids.
public struct WaitingIgnoreRequest: Encodable, Sendable, Equatable {
    public var questions: [String]?
    public var olderThanDays: Int?
    public var items: [String]?

    public static func questions(_ keys: [String]) -> WaitingIgnoreRequest {
        .init(questions: keys, olderThanDays: nil, items: nil)
    }
    public static func olderThan(days: Int) -> WaitingIgnoreRequest {
        .init(questions: nil, olderThanDays: days, items: nil)
    }
    public static func items(_ ids: [String]) -> WaitingIgnoreRequest {
        .init(questions: nil, olderThanDays: nil, items: ids)
    }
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
        if let ids = request.items {
            let drop = Set(ids)
            items.removeAll { drop.contains($0.id) }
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
