import Foundation

// The /app/v1 models, field for field as docs/app-api.md lists them. A field the contract says is always present is
// non-optional, so a server that drops one fails to decode (the fixture tests catch it); `T?` is a field that can be
// null or absent on an older server. A partial feed († in §4.2) also omits fields: `Feed.content` is nil then.

// MARK: - Pairing (§2)

public struct PairRequest: Codable, Sendable, Equatable {
    public var link: String?
    public var token: String?
    public var platform: String

    public init(link: String? = nil, token: String? = nil, platform: String) {
        self.link = link
        self.token = token
        self.platform = platform
    }
}

public struct PairResponse: Codable, Sendable, Equatable {
    public var device: String
    public var secret: String
    public var name: String
    public var login: String
}

// MARK: - The chat list (§3)

public struct InstancesResponse: Codable, Sendable, Equatable {
    public var instances: [InstanceRow]
    public var badge: Int
    public var instancesRev: OrderRevision? = nil
    public var paused: [PausedInstance]? = nil
    /// Artifacts pinned to the sidebar (§10.9), the last pinned first; nil from a server before pins. The artifacts
    /// alone: read `sidebarPins` when the server sends it.
    public var pins: [SidebarPin]? = nil
    /// Artifacts and documents pinned to the sidebar (§10.9, §10.5.2), the last pinned first; nil from a server
    /// before document pins.
    public var sidebarPins: [SidebarPin]? = nil
    /// The reminder counts for the sidebar; nil from a server before reminders.
    public var reminders: ReminderCounts? = nil
    public var approvals: ApprovalCounts? = nil
    /// The sidebar's Meetings marks; nil from a server before them.
    public var meetings: MeetingCounts? = nil
    /// The Waiting for you row's counts; nil from a server before it.
    public var waiting: WaitingCounts? = nil
    /// Whether the server has the document archive; nil from a server before its sidebar row.
    public var archive: Bool? = nil
}

/// An artifact (§10.9) or a document (§10.5.2) pinned to the sidebar: one list for every device, as the server keeps
/// it. A document's pin is not its favorite star (§10.5.1).
public struct SidebarPin: Codable, Sendable, Equatable, Hashable, Identifiable {
    public enum Kind: String, Codable, Sendable {
        case artifact, document
    }

    public var kind: Kind
    public var instance: String
    /// The artifact's folder in notes/artifacts/; "" for a document.
    public var slug: String
    /// The document's path inside notes/docs/; nil for an artifact.
    public var path: String?
    public var title: String
    /// The artifact's version or the document's sha (empty from a server before it).
    public var version: String
    /// Older servers omit this field. Keep that distinction when encoding the row again.
    private var changedValue: Bool?
    public var changed: Bool {
        get { changedValue ?? false }
        set { changedValue = newValue }
    }

    /// As the server's list names it: `instance/slug`, `instance/doc:path`. Compare pins by this: `==` also sees the
    /// title, version and `changed`, which move while the pin stays the same one (and must, for a view to redraw).
    public var id: String { path.map { "\(instance)/doc:\($0)" } ?? "\(instance)/\(slug)" }

    private enum CodingKeys: String, CodingKey {
        case kind, instance, slug, path, title, version
        case changedValue = "changed"
    }

    public init(instance: String, slug: String, title: String, version: String) {
        self.kind = .artifact
        self.instance = instance
        self.slug = slug
        self.path = nil
        self.title = title
        self.version = version
        self.changedValue = nil
    }

    public init(instance: String, document path: String) {
        self.kind = .document
        self.instance = instance
        self.slug = ""
        self.path = path
        self.title = (path as NSString).lastPathComponent
        self.version = ""
        self.changedValue = nil
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        kind = try c.decodeIfPresent(Kind.self, forKey: .kind) ?? .artifact     // `pins` of a server before documents
        instance = try c.decode(String.self, forKey: .instance)
        title = try c.decode(String.self, forKey: .title)
        switch kind {
        case .artifact:
            slug = try c.decode(String.self, forKey: .slug)
            path = nil
            version = try c.decode(String.self, forKey: .version)
        case .document:
            slug = ""
            path = try c.decode(String.self, forKey: .path)
            version = try c.decodeIfPresent(String.self, forKey: .version) ?? ""
        }
        changedValue = try c.decodeIfPresent(Bool.self, forKey: .changedValue)
    }
}

/// `POST /app/v1/artifacts/<n>/pin`'s and `POST /app/v1/docs/<n>/pin`'s answer: the sidebar's pins now.
public struct PinsResponse: Codable, Sendable, Equatable {
    public var pins: [SidebarPin]
    /// Every pin, documents too; nil from a server before document pins.
    public var sidebarPins: [SidebarPin]? = nil

    /// What the sidebar lists.
    public var shown: [SidebarPin] { sidebarPins ?? pins }
}

public struct PausedInstance: Codable, Sendable, Equatable {
    public var name: String
    public var since: Date?
}

public struct InstanceRow: Codable, Sendable, Equatable, Identifiable {
    public var name: String
    public var state: String
    public var since: String
    public var busyNote: String?
    public var model: String
    public var usdToday: Double
    public var line: String
    public var last: Date?
    public var replying: Bool
    public var unread: Bool
    public var nextCycle: String
    public var voiceMode: String
    /// Its open threads (§3, topic threads); nil from a server before threads, which has one chat per instance.
    public var threads: Int?
    public var threadsRev: OrderRevision? = nil
    public var unreadMain: Bool? = nil
    public var unreadThreads: Int? = nil
    /// What it works on, or did last and does next, a sentence each (§2 `brief`); nil from an older server.
    public var brief: InstanceBrief? = nil

    public var id: String { name }
}

/// The header's one-sentence answers (`cycles.brief`): while in a cycle what it works on; otherwise its last finished
/// cycle and the next action it named.
public struct InstanceBrief: Codable, Sendable, Equatable {
    public struct Last: Codable, Sendable, Equatable {
        public var goal: String
        public var at: Date?
        /// "No goal stated" for a cycle that named none. Its own claim on its success criterion: "yes", "partial",
        /// "no", or nil.
        public var claim: String?

        public init(goal: String, at: Date? = nil, claim: String? = nil) {
            self.goal = goal
            self.at = at
            self.claim = claim
        }
    }
    public var now: String?
    public var last: Last?
    public var next: String?

    public init(now: String? = nil, last: Last? = nil, next: String? = nil) {
        self.now = now
        self.last = last
        self.next = next
    }

    /// The lines the header's popover shows, as the web header writes them (web_views.brief_lines): label and text.
    public var lines: [(label: String, text: String)] {
        if let now, !now.isEmpty { return [(String(localized: "Working on"), now)] }
        var out: [(label: String, text: String)] = []
        if let last {
            let outcome = ["yes": "done", "partial": "partly done", "no": "fell short"][last.claim ?? ""]
            out.append((String(localized: "Last cycle"), last.goal + (outcome.map { " (\($0))" } ?? "")))
        }
        if let next, !next.isEmpty { out.append((String(localized: "Next"), next)) }
        return out
    }
}

// MARK: - Threads (§3.1, `GET /app/v1/threads/<n>`)

/// An instance's open threads and its From feed. A server before threads answers the request `404`: the app then keeps
/// one chat per instance (`InstancesStore.ThreadsState.unsupported`).
public struct ThreadsResponse: Codable, Sendable, Equatable {
    public var threads: [ThreadRow]
    public var from: FromRow
    public var threadsRev: OrderRevision? = nil
    /// `"hand"` once the operator moved an unpinned thread by hand (Sort by Last Update goes back), `"updated"` while
    /// the unpinned threads follow their last update; nil from a server before hand order.
    public var order: String? = nil
    /// Custom groups in display order. Nil from a server before groups: every group command stays hidden. An empty
    /// list is a server that has them and none yet.
    public var groups: [CustomThreadGroup]? = nil

    public init(threads: [ThreadRow], from: FromRow) {
        self.threads = threads
        self.from = from
    }

    public var isHandOrdered: Bool { order == "hand" }

    /// A thread moved by hand among the movable ones: it goes right below `after` (nil: on top of them).
    public struct Move: Equatable, Sendable {
        public var id: String
        public var after: String?
    }

    /// The movable threads' ids (neither pinned nor of an upcoming event), in order: listed together below the others.
    public var movableIDs: [String] { threads.filter { $0.movable == true }.map(\.id) }

    /// Move to Top / Up / Down: `id` moved by `offset` among the movable threads of its home group (ThreadGroups: its
    /// custom group when it has one, otherwise Pinned, otherwise its automatic section; nil offset: to their top).
    /// Nil when it is not movable or cannot move so.
    public func move(_ id: String, by offset: Int?) -> Move? {
        ThreadGroups(self).move(id, by: offset)
    }

    /// Where an unpinned `row` goes among `rows` (the server's order: pinned first, then by last update, newest
    /// first; in hand order the server knows its old place, so it goes on top of the others until the answer comes),
    /// for the row to move at once while the server is asked.
    static func unpinnedPlace(of row: ThreadRow, in rows: [ThreadRow], handOrdered: Bool = false) -> Int {
        if handOrdered { return rows.firstIndex { $0.movable == true } ?? rows.count }
        let moved = row.updated ?? row.last ?? row.created
        return rows.firstIndex { !$0.isPinned && ($0.updated ?? $0.last ?? $0.created) < moved } ?? rows.count
    }

    /// The most recently active thread, used only to adopt historical untargeted data.
    public var newest: ThreadRow? {
        threads.max { ($0.last ?? $0.created) < ($1.last ?? $1.created) }
    }
}

/// One open thread: its own conversation on its own topic.
public struct ThreadRow: Codable, Sendable, Equatable, Identifiable {
    public var id: String
    public var title: String
    public var created: Date
    /// When it last moved; nil when nothing was said in it yet.
    public var last: Date?
    /// Its last line, as the rail's (`"you: …"` for the operator's own).
    public var line: String
    /// `"idle"` or `"replying"`.
    public var state: String
    /// While its reply waits for the instance: what it waits on (`waiting: answering in «…»`); nil otherwise.
    public var waiting: String?
    public var unread: Bool
    public var failed: Bool? = nil
    /// Nothing said in it yet: closing it ends no conversation and writes nothing up. nil from a server before it.
    public var empty: Bool? = nil
    /// Pinned to the top of its instance's threads, on every device; nil from a server before pins.
    public var pinned: Bool? = nil
    /// When it last moved, either side writing (what orders the unpinned threads); nil from a server before pins.
    public var updated: Date? = nil
    public var event: ThreadEvent? = nil
    /// It can be moved by hand among the instance's other unpinned threads (neither pinned nor of an upcoming event);
    /// nil from a server before hand order.
    public var movable: Bool? = nil
    /// `"topic"`, `"meeting"` or `"reminder"`: the group it is listed in (ThreadGroups); nil from a server before kinds.
    public var kindName: String? = nil
    /// The artifact slug of a dedicated artifact thread; nil otherwise or from an older server.
    public var artifact: String? = nil
    /// The Co-work day (YYYY-MM-DD). Nil for other threads and on older servers.
    public var cowork: String? = nil
    public var isEmptyCowork: Bool { cowork != nil && empty == true }
    /// The custom group it belongs to (`group_id`); nil when it is in none, or from a server before groups. An id the
    /// list no longer has counts as none (ThreadGroups): the thread stays in its automatic section.
    public var groupID: String? = nil

    public init(id: String, title: String, created: Date, last: Date?, line: String, state: String, waiting: String?,
                unread: Bool) {
        self.id = id
        self.title = title
        self.created = created
        self.last = last
        self.line = line
        self.state = state
        self.waiting = waiting
        self.unread = unread
    }

    public var replying: Bool { state == "replying" }

    public var isPinned: Bool { pinned == true }

    public var kind: ThreadKind { ThreadKind.of(kind: kindName, event: event != nil, title: title) }

    /// The time its row shows: when it last moved (its last answer from a server before pins); none while nothing was
    /// said in it.
    public var shownTime: Date? {
        guard let updated, empty != true || last != nil else { return last }
        return updated
    }

    /// Closing it asks first only when it holds a conversation (its journal is written up); an empty thread just closes.
    /// A server that does not say asks, as before.
    public var closeNeedsConfirmation: Bool { empty != true }

    private enum CodingKeys: String, CodingKey {
        case id, title, created, last, line, state, waiting, unread, failed, empty, pinned, updated, event, movable
        case kindName = "kind"
        case artifact, cowork
        /// JSON `group_id`. The shared decoder folds snake case before it matches keys, and that fold of `group_id`
        /// is `groupId` (a raw value of `group_id` never matches). Encoding still writes `group_id`.
        case groupID = "groupId"
    }

    /// `last` and `waiting` are null-able; a server that leaves them out means null too.
    public init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        id = try container.decode(String.self, forKey: .id)
        title = try container.decode(String.self, forKey: .title)
        created = try container.decode(Date.self, forKey: .created)
        last = try container.decodeIfPresent(Date.self, forKey: .last)
        line = try container.decode(String.self, forKey: .line)
        state = try container.decode(String.self, forKey: .state)
        waiting = try container.decodeIfPresent(String.self, forKey: .waiting)
        unread = try container.decode(Bool.self, forKey: .unread)
        failed = try container.decodeIfPresent(Bool.self, forKey: .failed)
        empty = try container.decodeIfPresent(Bool.self, forKey: .empty)
        pinned = try container.decodeIfPresent(Bool.self, forKey: .pinned)
        updated = try container.decodeIfPresent(Date.self, forKey: .updated)
        event = try container.decodeIfPresent(ThreadEvent.self, forKey: .event)
        movable = try container.decodeIfPresent(Bool.self, forKey: .movable)
        kindName = try container.decodeIfPresent(String.self, forKey: .kindName)
        artifact = try container.decodeIfPresent(String.self, forKey: .artifact)
        cowork = try container.decodeIfPresent(String.self, forKey: .cowork)
        groupID = try container.decodeIfPresent(String.self, forKey: .groupID)
    }
}

/// `POST /app/v1/threads/<n>/groups/create`: the threads, as `GET /app/v1/threads/<n>` answers, plus the group made.
public struct NewThreadGroupResponse: Decodable, Sendable {
    public var threads: ThreadsResponse
    public var group: CustomThreadGroup

    public init(from decoder: any Decoder) throws {
        threads = try ThreadsResponse(from: decoder)
        group = try decoder.container(keyedBy: CodingKeys.self).decode(CustomThreadGroup.self, forKey: .group)
    }

    private enum CodingKeys: String, CodingKey { case group }
}

public struct ThreadEvent: Codable, Sendable, Equatable {
    public var start: Date
    public var end: Date
    public var cancelled: Bool?
    public var link: String?

    public func upcoming(now: Date = Date()) -> Bool { cancelled != true && end > now }
}

/// The From *instance* feed's row: what it sent from its cycles.
public struct FromRow: Codable, Sendable, Equatable {
    public var line: String
    public var last: Date?
    public var unread: Bool
    public var state: String? = nil
    public var waiting: String? = nil
    public var failed: Bool? = nil

    public init(line: String, last: Date?, unread: Bool) {
        self.line = line
        self.last = last
        self.unread = unread
    }

    private enum CodingKeys: String, CodingKey { case line, last, unread, state, waiting, failed }

    public init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        line = try container.decode(String.self, forKey: .line)
        last = try container.decodeIfPresent(Date.self, forKey: .last)
        unread = try container.decode(Bool.self, forKey: .unread)
        state = try container.decodeIfPresent(String.self, forKey: .state)
        failed = try container.decodeIfPresent(Bool.self, forKey: .failed)
        waiting = try container.decodeIfPresent(String.self, forKey: .waiting)
    }
}

/// A feed message to start a thread from (§7.7).
public struct ThreadFork: Encodable, Sendable {
    public let cid: String
    public let key: String

    public init(cid: String, key: String) {
        self.cid = cid
        self.key = key
    }
}

/// `POST /app/v1/chat/<n>/new` (§7.7): the thread made.
public struct NewThreadResponse: Codable, Sendable, Equatable {
    public struct Chat: Codable, Sendable, Equatable {
        public var id: String
        public var title: String
    }

    public var chat: Chat
    public var said: String
}

// MARK: - The feed (§4)

/// A feed response (§4.2). `content` holds the fields marked †: nil in a partial feed, where only `version`, `live`
/// and `reply` moved. `merging(_:)` lays a partial over the full feed the app holds.
public struct Feed: Codable, Sendable, Equatable {
    public var instance: String
    public var partial: Bool
    public var version: String
    public var live: String
    public var reply: Reply?
    public var content: FeedContent?

    public init(instance: String, partial: Bool, version: String, live: String, reply: Reply?, content: FeedContent?) {
        self.instance = instance
        self.partial = partial
        self.version = version
        self.live = live
        self.reply = reply
        self.content = content
    }

    private enum CodingKeys: String, CodingKey {
        case instance, partial, version, live, reply
    }

    public init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        instance = try container.decode(String.self, forKey: .instance)
        partial = try container.decode(Bool.self, forKey: .partial)
        version = try container.decode(String.self, forKey: .version)
        live = try container.decode(String.self, forKey: .live)
        reply = try container.decode(Reply?.self, forKey: .reply)
        content = partial ? nil : try FeedContent(from: decoder)
    }

    public func encode(to encoder: any Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(instance, forKey: .instance)
        try container.encode(partial, forKey: .partial)
        try container.encode(version, forKey: .version)
        try container.encode(live, forKey: .live)
        try container.encode(reply, forKey: .reply)
        try content?.encode(to: encoder)
    }

    /// This full feed with `newer` laid over it: a full `newer` replaces it, a partial one moves `version`, `live`
    /// and `reply` and keeps the rest (§4.2). The result is always full when `self` is.
    public func merging(_ newer: Feed) -> Feed {
        guard newer.partial else { return newer }
        var merged = self
        merged.version = newer.version
        merged.live = newer.live
        merged.reply = newer.reply
        return merged
    }
}

/// The fields of a full feed that a partial one leaves out († in §4.2).
public struct FeedContent: Codable, Sendable, Equatable {
    public var chat: ChatInfo?
    public var archived: Bool
    public var earlier: Int
    public var items: [FeedItem]
    public var cards: [PinnedCard]
    public var queued: [QueuedMessage]
    public var pendingFeedback: [PendingFeedback]
    public var pendingEdits: [String]
    public var mids: [String]
    public var last: Date?
    public var canStop: Bool
    public var canEnd: Bool
    public var canClear: Bool
    public var canReopen: Bool?
    /// Changes when the mail the instance may read does; nil when it reads none.
    public var mailAccess: String?

    private enum CodingKeys: String, CodingKey {
        case chat, archived, earlier, items, cards, queued, pendingFeedback, pendingEdits, mids, last, canStop, canEnd, canClear, canReopen
        case mailAccess
    }

    public init(from decoder: any Decoder) throws {
        // `chat` and `last` are null-able but never absent in a full feed: decode them as present.
        let container = try decoder.container(keyedBy: CodingKeys.self)
        chat = try container.decode(ChatInfo?.self, forKey: .chat)
        archived = try container.decode(Bool.self, forKey: .archived)
        earlier = try container.decode(Int.self, forKey: .earlier)
        items = try container.decode([FeedItem].self, forKey: .items)
        cards = try container.decodeIfPresent([PinnedCard].self, forKey: .cards) ?? []
        queued = try container.decode([QueuedMessage].self, forKey: .queued)
        pendingFeedback = try container.decode([PendingFeedback].self, forKey: .pendingFeedback)
        pendingEdits = try container.decode([String].self, forKey: .pendingEdits)
        mids = try container.decode([String].self, forKey: .mids)
        last = try container.decode(Date?.self, forKey: .last)
        canStop = try container.decode(Bool.self, forKey: .canStop)
        canEnd = try container.decode(Bool.self, forKey: .canEnd)
        canClear = try container.decode(Bool.self, forKey: .canClear)
        canReopen = try container.decodeIfPresent(Bool.self, forKey: .canReopen)
        mailAccess = try container.decodeIfPresent(String.self, forKey: .mailAccess)
    }

    public func encode(to encoder: any Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(chat, forKey: .chat)
        try container.encode(archived, forKey: .archived)
        try container.encode(earlier, forKey: .earlier)
        try container.encode(items, forKey: .items)
        try container.encode(cards, forKey: .cards)
        try container.encode(queued, forKey: .queued)
        try container.encode(pendingFeedback, forKey: .pendingFeedback)
        try container.encode(pendingEdits, forKey: .pendingEdits)
        try container.encode(mids, forKey: .mids)
        try container.encode(last, forKey: .last)
        try container.encode(canStop, forKey: .canStop)
        try container.encode(canEnd, forKey: .canEnd)
        try container.encode(canClear, forKey: .canClear)
        try container.encodeIfPresent(canReopen, forKey: .canReopen)
        try container.encodeIfPresent(mailAccess, forKey: .mailAccess)
    }
}

public struct PinnedCard: Codable, Sendable, Equatable, Identifiable {
    public var id: String
    public var title: String
    public var body: String
    public var open: String
    public var rev: Int
    public var created: Date
    public var updated: Date
    /// Currently "active" or "closed". Keep unfamiliar values from newer servers.
    public var state: String
    /// Currently "operator", "instance", or "clear".
    public var closedBy: String?
    public var closedAt: Date?
}

public struct ChatModelPick: Codable, Sendable, Equatable {
    public var model: String
    public var name: String
    public var effort: String?
    public var once: Bool?
    public var fallback: String?
}

public struct ChatModelMenu: Codable, Sendable, Equatable {
    public struct Backend: Codable, Sendable, Equatable, Identifiable {
        public var id: String
        public var label: String
    }

    public struct Choice: Codable, Sendable, Equatable, Identifiable {
        public var model: String
        public var name: String
        public var backend: String
        public var efforts: [String]
        public var id: String { model }
    }

    public var own: ChatModelPick
    public var backends: [Backend]
    public var choices: [Choice]
}

public struct ChatInfo: Codable, Sendable, Equatable {
    public var id: String
    /// Its title (§4.2): explicit, else the first line of the operator's first message, else "New thread". Nil from a
    /// server before threads.
    public var title: String?
    /// `"idle"`, `"replying"` or `"ended"`.
    public var state: String
    public var created: Date
    public var ended: Date?
    public var cleared: Date?
    public var forked: ForkedFrom? = nil
    public var model: ChatModelPick? = nil
    public var modelOnce: ChatModelPick? = nil
}

/// The source link and message snapshot of a forked thread (§4.2).
public struct ForkedFrom: Codable, Sendable, Equatable {
    public var cid: String
    public var title: String
    public var key: String
    public var by: String
    public var text: String
}

/// The reply running now (§4.6). `activity` and `answer` move `live`, `started` moves `version`.
public struct Reply: Codable, Sendable, Equatable {
    public var started: Date
    public var activity: [String]
    public var answer: String
    /// What the instance said it is about to check or do, before its tools run, oldest first: shown while it works and
    /// gone with the reply (its steps keep them). Nil from a server before working lines.
    public var said: [String]? = nil
    var streamId: String? = nil
    var watchMids: [String]? = nil
}

public struct QueuedMessage: Codable, Sendable, Equatable, Identifiable {
    public var key: String
    public var mid: String
    public var text: String
    public var attachments: [QueuedAttachment]
    public var edited: Date? = nil
    public var model: ChatModelPick? = nil
    /// A page wrote it (§10.8.1a): the server refuses to edit it.
    public var page: UserItem.Page? = nil

    public var id: String { key }
}

/// A queued message's file: not stored yet, so no URL (§4.7).
public struct QueuedAttachment: Codable, Sendable, Equatable {
    public var name: String
    public var bytes: Int
}

public struct PendingFeedback: Codable, Sendable, Equatable, Identifiable {
    public var key: String
    public var id: String
    public var replyTs: Date
}

// MARK: Items (§4.4)

public struct Reaction: Codable, Hashable, Sendable {
    public let by: String
    public let emoji: String

    public init(by: String, emoji: String) {
        self.by = by
        self.emoji = emoji
    }

    /// Picking the current emoji toggles it off. An empty emoji always clears it.
    public static func applying(operatorEmoji emoji: String, to reactions: [Reaction]) -> [Reaction] {
        let others = reactions.filter { $0.by != "operator" }
        guard !emoji.isEmpty, !reactions.contains(Reaction(by: "operator", emoji: emoji)) else { return others }
        return [Reaction(by: "operator", emoji: emoji)] + others
    }
}

public struct MessageRead: Codable, Sendable, Equatable {
    public let at: Date
    public let source: String
}

/// One item of the conversation, by its `type`. A type this build does not know decodes as `.unknown`, so a newer
/// server never breaks the whole feed; the fixture tests refuse it.
public enum FeedItem: Codable, Sendable, Equatable, Identifiable {
    case user(UserItem)
    case assistant(AssistantItem)
    case retried(RetriedItem)
    case sent(SentItem)
    case later(LaterItem)
    case ended(EndedItem)
    case cleared(ClearedItem)
    case unknown(key: String, type: String)

    public var key: String {
        switch self {
        case .user(let item): item.key
        case .assistant(let item): item.key
        case .retried(let item): item.key
        case .sent(let item): item.key
        case .later(let item): item.key
        case .ended(let item): item.key
        case .cleared(let item): item.key
        case .unknown(let key, _): key
        }
    }

    public internal(set) var reactions: [Reaction] {
        get {
            switch self {
            case .user(let item): item.reactions
            case .assistant(let item): item.reactions
            case .sent(let item): item.reactions
            case .later(let item): item.reactions
            default: []
            }
        }
        set {
            switch self {
            case .user(var item):
                item.reactions = newValue
                self = .user(item)
            case .assistant(var item):
                item.reactions = newValue
                self = .assistant(item)
            case .sent(var item):
                item.reactions = newValue
                self = .sent(item)
            case .later(var item):
                item.reactions = newValue
                self = .later(item)
            default: break
            }
        }
    }

    var reactionTarget: (k: Int?, file: String?)? {
        switch self {
        case .user(let item): (item.k, nil)
        case .assistant(let item): (item.k, nil)
        case .sent(let item): item.file.flatMap { $0.isEmpty ? nil : (nil, $0) }
        case .later(let item): item.file.isEmpty ? nil : (nil, item.file)
        default: nil
        }
    }

    public var readReceipt: MessageRead? {
        switch self {
        case .assistant(let item): item.receipt
        case .sent(let item): item.receipt
        default: nil
        }
    }

    func receiptTarget(cid: String?) -> ReceiptTarget? {
        switch self {
        case .assistant(let item): cid.flatMap { $0.isEmpty ? nil : .chat(cid: $0, k: item.k) }
        case .sent(let item): item.file.flatMap { $0.isEmpty ? nil : .message(file: $0) }
        default: nil
        }
    }

    public var id: String { key }

    public var ts: Date? {
        switch self {
        case .user(let item): item.ts
        case .assistant(let item): item.ts
        case .retried(let item): item.ts
        case .sent(let item): item.ts
        case .later(let item): item.ts
        case .ended(let item): item.ts
        case .cleared(let item): item.ts
        case .unknown: nil
        }
    }

    private enum CodingKeys: String, CodingKey { case key, type }

    public init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        let type = try container.decode(String.self, forKey: .type)
        switch type {
        case "user": self = .user(try UserItem(from: decoder))
        case "assistant": self = .assistant(try AssistantItem(from: decoder))
        case "retried": self = .retried(try RetriedItem(from: decoder))
        case "sent": self = .sent(try SentItem(from: decoder))
        case "later": self = .later(try LaterItem(from: decoder))
        case "ended": self = .ended(try EndedItem(from: decoder))
        case "cleared": self = .cleared(try ClearedItem(from: decoder))
        default: self = .unknown(key: try container.decode(String.self, forKey: .key), type: type)
        }
    }

    public func encode(to encoder: any Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        switch self {
        case .user(let item):
            try container.encode("user", forKey: .type)
            try item.encode(to: encoder)
        case .assistant(let item):
            try container.encode("assistant", forKey: .type)
            try item.encode(to: encoder)
        case .retried(let item):
            try container.encode("retried", forKey: .type)
            try item.encode(to: encoder)
        case .sent(let item):
            try container.encode("sent", forKey: .type)
            try item.encode(to: encoder)
        case .later(let item):
            try container.encode("later", forKey: .type)
            try item.encode(to: encoder)
        case .ended(let item):
            try container.encode("ended", forKey: .type)
            try item.encode(to: encoder)
        case .cleared(let item):
            try container.encode("cleared", forKey: .type)
            try item.encode(to: encoder)
        case .unknown(let key, let type):
            try container.encode(type, forKey: .type)
            try container.encode(key, forKey: .key)
        }
    }
}

/// A message from the operator (key `u<k>`). `text` is not Markdown (§4.4): `> ` lines are a quote, ``` fences code.
public struct UserItem: Codable, Sendable, Equatable {
    public struct Page: Codable, Sendable, Equatable {
        public let slug: String
        public let title: String
    }

    public var key: String
    public var k: Int
    public var ts: Date
    public var text: String
    public var mid: String?
    public var interjected: Bool
    var after: Int? = nil
    var watchMids: [String]? = nil
    /// Message IDs combined into this queued turn.
    var mids: [String]? = nil
    public var via: String?
    public var looking: TurnLooking? = nil
    public var page: Page? = nil
    public var attachments: [Attachment]
    public var edits: [String]
    public var deleted: [String]
    public var comments: [CommentRef]
    public var feedback: [String]
    public var reactions: [Reaction]

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        key = try c.decode(String.self, forKey: .key)
        k = try c.decode(Int.self, forKey: .k)
        ts = try c.decode(Date.self, forKey: .ts)
        text = try c.decode(String.self, forKey: .text)
        mid = try c.decodeIfPresent(String.self, forKey: .mid)
        interjected = try c.decode(Bool.self, forKey: .interjected)
        after = try c.decodeIfPresent(Int.self, forKey: .after)
        watchMids = try c.decodeIfPresent([String].self, forKey: .watchMids)
        mids = try c.decodeIfPresent([String].self, forKey: .mids)
        via = try c.decodeIfPresent(String.self, forKey: .via)
        looking = try c.decodeIfPresent(TurnLooking.self, forKey: .looking)
        page = try c.decodeIfPresent(Page.self, forKey: .page)
        attachments = try c.decode([Attachment].self, forKey: .attachments)
        edits = try c.decode([String].self, forKey: .edits)
        deleted = try c.decode([String].self, forKey: .deleted)
        comments = try c.decode([CommentRef].self, forKey: .comments)
        feedback = try c.decode([String].self, forKey: .feedback)
        reactions = try c.decodeIfPresent([Reaction].self, forKey: .reactions) ?? []
    }
}

/// The instance's answer (key `a<k>`). `content` is GFM Markdown.
public struct AssistantItem: Codable, Sendable, Equatable {
    public var key: String
    public var k: Int
    public var ts: Date
    public var content: String
    /// What to say when speech differs from `content`, for example when the reply includes a screen-only note.
    public var aloud: String?
    /// A goodbye that ends the conversation aloud (`ChatStreamEvent.closesTalk`).
    var closesTalk: Bool?
    /// How Co-work delivered the reply: "done", "voice" or "note".
    public var delivery: String?
    public var model: ChatModelPick?
    public var activity: [String]
    public var incomplete: Bool
    var watchMids: [String]?
    public var failure: Failure?
    public var docs: [DocChange]
    /// The artifacts the answer created or changed (servers before 0.90 send none).
    public var artifacts: [ArtifactChange]
    public var maps: [ChatMap]
    /// What it looked at on the operator's screen (screen_look), shown under the answer (none before 0.156).
    public var attachments: [Attachment]
    public var answered: [CommentRef]
    public var opened: [CommentRef]
    public var rating: Rating?
    public var last: Bool
    /// Where the reply's time went (§4.6), shown under "⏱ <whole>" (none before 0.158, nor on older answers).
    public var timing: ReplyTiming?
    public var spoken: SpokenPart?
    /// When and where the operator marked it read, or did something else to this one message (none on older servers).
    public var receipt: MessageRead?
    public var reactions: [Reaction]

    public var unheard: String? {
        // The server counts Unicode code points, even within a grapheme cluster.
        let scalars = content.unicodeScalars
        guard let chars = spoken?.chars, chars >= 0, chars < scalars.count else { return nil }
        let rest = String(scalars.dropFirst(chars).drop(while: { CharacterSet.whitespacesAndNewlines.contains($0) }))
        return rest.isEmpty ? nil : rest
    }

    private enum CodingKeys: String, CodingKey {
        case key, k, ts, content, activity, incomplete, failure, docs, artifacts, attachments, answered, opened, rating,
             last, watchMids, timing, spoken, delivery, reactions, model, maps, receipt, aloud,
             closesTalk
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        key = try c.decode(String.self, forKey: .key)
        k = try c.decode(Int.self, forKey: .k)
        ts = try c.decode(Date.self, forKey: .ts)
        content = try c.decode(String.self, forKey: .content)
        aloud = try c.decodeIfPresent(String.self, forKey: .aloud)
        closesTalk = try c.decodeIfPresent(Bool.self, forKey: .closesTalk)
        delivery = try c.decodeIfPresent(String.self, forKey: .delivery)
        model = try c.decodeIfPresent(ChatModelPick.self, forKey: .model)
        activity = try c.decode([String].self, forKey: .activity)
        incomplete = try c.decode(Bool.self, forKey: .incomplete)
        watchMids = try c.decodeIfPresent([String].self, forKey: .watchMids)
        failure = try c.decodeIfPresent(Failure.self, forKey: .failure)
        docs = try c.decode([DocChange].self, forKey: .docs)
        artifacts = try c.decodeIfPresent([ArtifactChange].self, forKey: .artifacts) ?? []
        var boxes: [ChatMap] = []
        if var rows = try? c.nestedUnkeyedContainer(forKey: .maps) {
            while !rows.isAtEnd {
                let decoder = try rows.superDecoder()
                if let map = try? ChatMap(from: decoder) { boxes.append(map) }
            }
        }
        maps = boxes
        attachments = try c.decodeIfPresent([Attachment].self, forKey: .attachments) ?? []
        answered = try c.decode([CommentRef].self, forKey: .answered)
        opened = try c.decode([CommentRef].self, forKey: .opened)
        rating = try c.decodeIfPresent(Rating.self, forKey: .rating)
        last = try c.decode(Bool.self, forKey: .last)
        timing = try? c.decodeIfPresent(ReplyTiming.self, forKey: .timing)
        spoken = try? c.decodeIfPresent(SpokenPart.self, forKey: .spoken)
        receipt = try? c.decodeIfPresent(MessageRead.self, forKey: .receipt)
        reactions = try c.decodeIfPresent([Reaction].self, forKey: .reactions) ?? []
    }
}

public struct SpokenPart: Codable, Sendable, Equatable {
    public var chars: Int?
    public var line: String
}

/// Where one reply's time went (§4.6): the whole time as shown, and its phases' lines, longest first, as the server
/// wrote them. The numbers behind them stay on the server's side.
public struct ReplyTiming: Codable, Sendable, Equatable {
    public var whole: String
    public var lines: [String]
}

/// A try that failed and was sent again by Retry (key `a<k>`).
public struct RetriedItem: Codable, Sendable, Equatable {
    public var key: String
    public var k: Int
    public var ts: Date
}

public struct MessageDraft: Codable, Sendable, Equatable {
    public var app: String
    public var label: String
    public var text: String
    public var signature: String?
    public var max: Int
}

public struct MailDraftFile: Codable, Sendable, Equatable {
    public struct Signed: Codable, Sendable, Equatable {
        /// `"signed"`, `"changed"` or `"unsigned"`; kept as a string so unfamiliar values still decode.
        public var state: String
        public var at: String?

        public init(state: String, at: String? = nil) {
            self.state = state
            self.at = at
        }
    }

    public var name: String
    public var size: Int
    public var signed: Signed?

    public init(name: String, size: Int, signed: Signed? = nil) {
        self.name = name
        self.size = size
        self.signed = signed
    }
}

public struct MailDraft: Codable, Sendable, Equatable {
    public var state: String
    public var account: String
    public var from: String
    public var to: String
    public var cc: String
    public var bcc: String
    public var subject: String
    public var text: String
    public var formatted: Bool
    public var attachments: [MailDraftFile]
    public var version: String
    public var max: Int
    public var url: String?
    public var sent: String?
    public var how: String?
    public var reply: Bool? = nil

    // Servers that omit reply also leave the original draft on Don't send.
    public var savesEdits: Bool { reply != nil }
}

/// A message or question the instance sent the operator (key `s<file>`).
public struct SentItem: Codable, Sendable, Equatable {
    public var key: String
    public var file: String?
    public var ts: Date
    /// `"message"` or `"question"`.
    public var kind: String
    /// Written later, in a cycle, for work queued in this thread: part of the thread ("⏾ from its cycle").
    public var fromCycle: Bool
    /// In the From feed: the ended thread it answers, shown as a link to that earlier chat.
    public var re: ThreadLink?
    /// It left the operator's inbox (answered or cleared); `receipt` says whether it was read.
    public var read: Bool
    public var receipt: MessageRead?
    public var text: String
    public var attachments: [Attachment]
    public var rating: Rating?

    public var choices: Choices?
    public var draft: MessageDraft?
    public var mailDraft: MailDraft?
    public var docEdit: DocEdit?
    public var fileRequest: FileRequest?
    public var answer: ChoiceAnswer?
    public var open: Bool
    public var reactions: [Reaction]

    private enum CodingKeys: String, CodingKey {
        case key, file, ts, kind, fromCycle, re, read, text, attachments, rating, choices, draft, mailDraft,
             docEdit, fileRequest, answer, open, reactions, receipt
    }

    /// Older servers omit thread links and structured questions. Missing `open` means false.
    public init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        key = try container.decode(String.self, forKey: .key)
        file = try container.decodeIfPresent(String.self, forKey: .file)
        ts = try container.decode(Date.self, forKey: .ts)
        kind = try container.decode(String.self, forKey: .kind)
        fromCycle = try container.decodeIfPresent(Bool.self, forKey: .fromCycle) ?? false
        re = try container.decodeIfPresent(ThreadLink.self, forKey: .re)
        read = try container.decode(Bool.self, forKey: .read)
        text = try container.decode(String.self, forKey: .text)
        attachments = try container.decode([Attachment].self, forKey: .attachments)
        rating = try container.decodeIfPresent(Rating.self, forKey: .rating)
        choices = try container.decodeIfPresent(Choices.self, forKey: .choices)
        draft = try container.decodeIfPresent(MessageDraft.self, forKey: .draft)
        mailDraft = try container.decodeIfPresent(MailDraft.self, forKey: .mailDraft)
        docEdit = try container.decodeIfPresent(DocEdit.self, forKey: .docEdit)
        fileRequest = try container.decodeIfPresent(FileRequest.self, forKey: .fileRequest)
        answer = try container.decodeIfPresent(ChoiceAnswer.self, forKey: .answer)
        open = try container.decodeIfPresent(Bool.self, forKey: .open) ?? false
        receipt = try? container.decodeIfPresent(MessageRead.self, forKey: .receipt)
        reactions = try container.decodeIfPresent([Reaction].self, forKey: .reactions) ?? []
    }
}

/// A thread a message names (`re`): its id and its title.
public struct ThreadLink: Codable, Sendable, Equatable {
    public var cid: String
    public var title: String
}

/// A message the operator left for the next cycle (key `b<file>`).
public struct LaterItem: Codable, Sendable, Equatable {
    public var key: String
    public var file: String
    public var ts: Date
    public var text: String
    public var mid: String?
    public var cancellable: Bool?
    public var cancelled: Date?
    public var editable: Bool? = nil
    public var edited: Date? = nil
    public var read: Bool
    public var attachments: [Attachment]
    public var comments: [CommentRef]
    public var reactions: [Reaction]

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        key = try c.decode(String.self, forKey: .key)
        file = try c.decode(String.self, forKey: .file)
        ts = try c.decode(Date.self, forKey: .ts)
        text = try c.decode(String.self, forKey: .text)
        mid = try c.decodeIfPresent(String.self, forKey: .mid)
        cancellable = try c.decodeIfPresent(Bool.self, forKey: .cancellable)
        cancelled = try c.decodeIfPresent(Date.self, forKey: .cancelled)
        editable = try c.decodeIfPresent(Bool.self, forKey: .editable)
        edited = try c.decodeIfPresent(Date.self, forKey: .edited)
        read = try c.decode(Bool.self, forKey: .read)
        attachments = try c.decode([Attachment].self, forKey: .attachments)
        comments = try c.decode([CommentRef].self, forKey: .comments)
        reactions = try c.decodeIfPresent([Reaction].self, forKey: .reactions) ?? []
    }
}

/// The chat ended (key `ended`).
public struct EndedItem: Codable, Sendable, Equatable {
    public var key: String
    public var ts: Date
    public var why: String? = nil
}

/// The conversation started fresh here (key `cleared-<i>`).
public struct ClearedItem: Codable, Sendable, Equatable {
    public var key: String
    public var ts: Date
}

/// A file with a message (§4.4). `url` is relative to the base URL: `APIClient.download(_:)` takes it as it is.
public struct Attachment: Codable, Sendable, Equatable {
    public var name: String
    public var bytes: Int
    public var image: Bool
    public var text: Bool
    public var url: String
}

/// A comment thread on a document or an artifact: `{id, doc}` (an artifact's `doc` is `notes/artifacts/<slug>/`).
public struct CommentRef: Codable, Sendable, Equatable {
    public var id: String
    public var doc: String

    /// The artifact the thread is on, when it is on one.
    public var artifact: String? { ArtifactTarget.slug(of: doc) }
}

/// An artifact's comment target, as threads name it: `notes/artifacts/<slug>/`.
public enum ArtifactTarget {
    public static func of(_ slug: String) -> String { "notes/artifacts/\(slug)/" }

    public static func slug(of doc: String) -> String? {
        guard doc.hasPrefix("notes/artifacts/"), doc.hasSuffix("/") else { return nil }
        let slug = doc.dropFirst("notes/artifacts/".count).dropLast()
        return slug.isEmpty || slug.contains("/") ? nil : String(slug)
    }
}

/// An artifact an answer created (`created` true) or changed.
public struct ArtifactChange: Codable, Sendable, Equatable {
    public var slug: String
    public var title: String
    public var created: Bool
}

/// A document an answer created (`created` true) or changed.
public struct DocChange: Codable, Sendable, Equatable {
    public var path: String
    public var created: Bool
}

/// Why a reply failed and how to recover (§4.4).
public struct Failure: Codable, Sendable, Equatable {
    /// `"stopped"`, `"connection"`, `"service"`, `"model"`, `"interrupted"` or `"unknown"`.
    public var kind: String
    public var why: String
    public var action: String?
    public var detail: String
    public var retry: FailureRetry?
    public var links: [FailureLink]
}

public struct FailureRetry: Codable, Sendable, Equatable {
    public var text: String
    /// Send with `retry_of` (§6) so the failed try folds into one line; nil: a new message.
    public var retryOf: Int?
    /// Ask this first; nil: one tap.
    public var confirm: String?
}

/// A web UI path to check before retrying (`/i/<n>/activity`, `/services`), opened in the browser at the base URL.
public struct FailureLink: Codable, Sendable, Equatable {
    public var label: String
    public var url: String
}

/// The operator's thumb on an answer, a sent message, or a cycle.
public struct Rating: Codable, Sendable, Equatable {
    public var id: String
    /// `"up"` or `"down"`.
    public var thumb: String
    public var reason: String
    public var sent: RatingSent?
    public var pending: Bool
    /// Optional subject of the rating: `"delivery"` for "Notification not needed", nil for an ordinary rating.
    public var about: String? = nil

    public init(id: String, thumb: String, reason: String = "", sent: RatingSent? = nil, pending: Bool = false,
                about: String? = nil) {
        self.id = id
        self.thumb = thumb
        self.reason = reason
        self.sent = sent
        self.pending = pending
        self.about = about
    }

    /// Whether this rating is about delivery ("Notification not needed") rather than content quality.
    public var isAboutDelivery: Bool { about == "delivery" }
}

public struct RatingSent: Codable, Sendable, Equatable {
    public var ts: Date
    /// `"chat"` or `"inbox"`.
    public var via: String
    public var message: String?
}

// MARK: - Earlier chats (§5)

public struct ChatsResponse: Codable, Sendable, Equatable {
    public var chats: [ChatSummary]
}

public struct ChatSummary: Codable, Sendable, Equatable, Identifiable {
    public var id: String
    public var created: Date
    public var ended: Date
    public var excerpt: String
    public var messages: Int
    /// Its title and kind (`"topic"`, `"meeting"`, `"reminder"`) and when it last moved; nil from a server before the
    /// Archive.
    public var title: String? = nil
    public var kindName: String? = nil
    public var updated: Date? = nil
    public var why: String? = nil

    public init(id: String, created: Date, ended: Date, excerpt: String, messages: Int, title: String? = nil,
                kindName: String? = nil, updated: Date? = nil) {
        self.id = id
        self.created = created
        self.ended = ended
        self.excerpt = excerpt
        self.messages = messages
        self.title = title
        self.kindName = kindName
        self.updated = updated
    }

    public var kind: ThreadKind { ThreadKind.of(kind: kindName, event: false, title: title ?? "") }

    /// What the Archive lists it by: its title, or its first line for a chat from before titles.
    public var shownTitle: String { (title?.isEmpty == false ? title : nil) ?? excerpt }

    private enum CodingKeys: String, CodingKey {
        case id, created, ended, excerpt, messages, title, updated, why
        case kindName = "kind"
    }
}

// MARK: - Sending and actions (§6, §7)

/// `mode` of a send (§6).
public enum SendMode: String, Codable, Sendable, CaseIterable {
    /// A new reply, or an interjection while one runs ("Send now").
    case now
    /// After the running reply ("Queue after reply"); sent now when idle.
    case queue
    /// To the inbox for the next cycle ("Next cycle").
    case background
}

/// A ↩ Reply card: the quoted text, its own answer, and the document it came from (`""` for the chat).
public struct Quote: Codable, Sendable, Equatable, Hashable {
    public var inReplyTo: String?
    public var card: String?
    public var quote: String
    public var answer: String
    public var doc: String

    public static func selectionText(_ passage: String, source: String) -> String {
        let text = passage.trimmingCharacters(in: .whitespacesAndNewlines)
        return source.isEmpty || text.isEmpty ? text : source + "\n" + text
    }

    public init(quote: String, answer: String = "", doc: String = "") {
        self.quote = quote
        self.answer = answer
        self.doc = doc
    }
}

public struct SendResponse: Codable, Sendable, Equatable {
    public var said: String
    public var chat: String?
    public var file: String?
    public var answer: ChoiceAnswer?

    public init(said: String, chat: String? = nil, file: String? = nil, answer: ChoiceAnswer? = nil) {
        self.said = said
        self.chat = chat
        self.file = file
        self.answer = answer
    }
}

/// `{"said": str}`: most actions' answer.
public struct SaidResponse: Codable, Sendable, Equatable {
    public var said: String
    /// Stop (§7.2): the stopped reply's id, as its stream events name it. Nil from any other action, or a server before
    /// it said so.
    public var reply: String?
}

public struct SeenResponse: Codable, Sendable, Equatable {
    public var unread: Bool
    public var badge: Int
}

public struct OkResponse: Codable, Sendable, Equatable {
    public var ok: Bool
}

// MARK: - Feedback (§9)

public struct FeedbackRequest: Codable, Sendable, Equatable {
    /// `rate`, `clear`, `send` or `unpend`.
    public var op: String
    public var kind: String?
    public var cid: String?
    public var k: Int?
    public var file: String?
    public var ts: String?
    public var thumb: String?
    public var reason: String?
    public var about: String?
    public var id: String?

    public init(op: String, kind: String? = nil, cid: String? = nil, k: Int? = nil, file: String? = nil,
                thumb: String? = nil, reason: String? = nil, id: String? = nil, about: String? = nil) {
        self.op = op
        self.kind = kind
        self.cid = cid
        self.k = k
        self.file = file
        self.thumb = thumb
        self.reason = reason
        self.about = about
        self.id = id
    }

    public static func rateChat(cid: String, k: Int, thumb: String, reason: String? = nil,
                                about: String? = nil) -> FeedbackRequest {
        FeedbackRequest(op: "rate", kind: "chat", cid: cid, k: k, thumb: thumb, reason: reason, about: about)
    }

    public static func rateMessage(file: String, thumb: String, reason: String? = nil,
                                   about: String? = nil) -> FeedbackRequest {
        FeedbackRequest(op: "rate", kind: "message", file: file, thumb: thumb, reason: reason, about: about)
    }

    public static func rateCycle(ts: String, thumb: String, reason: String? = nil) -> FeedbackRequest {
        var request = FeedbackRequest(op: "rate", kind: "cycle", thumb: thumb, reason: reason)
        request.ts = ts
        return request
    }
}

public struct FeedbackResponse: Codable, Sendable, Equatable {
    public var said: String
    public var id: String?
    /// A cycle's rating as it now stands, nil once cleared; never sent for a chat's, which its feed carries.
    public var rating: Rating?
}

// MARK: - Documents and comments (§10)

public struct DocsList: Codable, Sendable, Equatable {
    public var dir: String
    public var maxBytes: Int
    public var docs: [DocEntry]
    public var canRename = false
    public var archive: DocumentArchiveMembership? = nil

    private enum CodingKeys: String, CodingKey { case dir, maxBytes, docs, canRename, archive }
}

extension DocsList {
    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        dir = try c.decode(String.self, forKey: .dir)
        maxBytes = try c.decode(Int.self, forKey: .maxBytes)
        docs = try c.decode([DocEntry].self, forKey: .docs)
        canRename = try c.decodeIfPresent(Bool.self, forKey: .canRename) ?? false
        archive = try c.decodeIfPresent(DocumentArchiveMembership.self, forKey: .archive)
    }
}

public struct DocumentRename: Codable, Sendable, Equatable {
    public var said: String
    public var path: String
    public var title: String
    public var pins: [SidebarPin]
    public var sidebarPins: [SidebarPin]? = nil
}

public struct ArtifactsList: Codable, Sendable, Equatable {
    public var dir: String
    public var artifacts: [ArtifactEntry]
    public var canDelete = false

    public var canRename = false

    private enum CodingKeys: String, CodingKey { case dir, artifacts, canDelete, canRename }
}

extension ArtifactsList {
    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        dir = try c.decode(String.self, forKey: .dir)
        artifacts = try c.decode([ArtifactEntry].self, forKey: .artifacts)
        canDelete = try c.decodeIfPresent(Bool.self, forKey: .canDelete) ?? false
        canRename = try c.decodeIfPresent(Bool.self, forKey: .canRename) ?? false
    }
}

public struct ArtifactDeletion: Codable, Sendable, Equatable {
    public var said: String
    public var pins: [SidebarPin]
    /// Every pin, documents too; nil from a server before document pins.
    public var sidebarPins: [SidebarPin]? = nil
}

public struct ArtifactRename: Codable, Sendable, Equatable {
    public var said: String
    public var slug: String
    public var title: String
    public var pins: [SidebarPin]
    public var sidebarPins: [SidebarPin]? = nil
}

public struct WordArtifact: Codable, Sendable, Equatable {
    public var slug: String
    public var title: String
}

public struct ArtifactEntry: Codable, Sendable, Equatable, Identifiable {
    public var slug: String
    public var title: String
    public var kind: String
    public var word: String?
    public var mtime: Date
    public var bytes: Int
    public var version: String
    /// What the page saved with SHAFT.state, independently of its displayed files.
    public var stateRev: String
    public var problems: [String]
    /// Open comment threads on it (servers before 0.90 send none).
    public var openComments: Int
    /// Moves whenever one of its comment threads changes (an answer, a resolve): the open page's threads are read again.
    public var commentsRev: String
    /// Pinned to the sidebar (§10.9); nil from a server before pins, which offers no Pin.
    public var pinned: Bool?
    /// Older servers omit this field. Keep that distinction when encoding the row again.
    private var changedValue: Bool?
    public var changed: Bool {
        get { changedValue ?? false }
        set { changedValue = newValue }
    }

    public var id: String { slug }

    private enum CodingKeys: String, CodingKey {
        case slug, title, kind, word, mtime, bytes, version, stateRev, problems, openComments, commentsRev, pinned
        case changedValue = "changed"
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        slug = try c.decode(String.self, forKey: .slug)
        title = try c.decode(String.self, forKey: .title)
        kind = try c.decodeIfPresent(String.self, forKey: .kind) ?? "page"
        word = try c.decodeIfPresent(String.self, forKey: .word)
        mtime = try c.decode(Date.self, forKey: .mtime)
        bytes = try c.decode(Int.self, forKey: .bytes)
        version = try c.decode(String.self, forKey: .version)
        stateRev = try c.decodeIfPresent(String.self, forKey: .stateRev) ?? ""
        problems = try c.decode([String].self, forKey: .problems)
        openComments = try c.decodeIfPresent(Int.self, forKey: .openComments) ?? 0
        commentsRev = try c.decodeIfPresent(String.self, forKey: .commentsRev) ?? ""
        pinned = try c.decodeIfPresent(Bool.self, forKey: .pinned)
        changedValue = try c.decodeIfPresent(Bool.self, forKey: .changedValue)
    }
}

public struct ArtifactPage: Codable, Sendable, Equatable {
    public var slug: String
    public var title: String
    public var kind: String
    public var word: String?
    public var version: String
    public var problems: [String]
    public var html: String
    /// Its comment threads (on the whole artifact), and what they are on (`notes/artifacts/<slug>/`).
    public var threads: [CommentThread]
    public var target: String
    /// As ArtifactEntry's: the threads' revision when this page was read.
    public var commentsRev: String

    private enum CodingKeys: String, CodingKey { case slug, title, kind, word, version, problems, html, threads, target, commentsRev }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        slug = try c.decode(String.self, forKey: .slug)
        title = try c.decode(String.self, forKey: .title)
        kind = try c.decodeIfPresent(String.self, forKey: .kind) ?? "page"
        word = try c.decodeIfPresent(String.self, forKey: .word)
        version = try c.decode(String.self, forKey: .version)
        problems = try c.decode([String].self, forKey: .problems)
        html = try c.decode(String.self, forKey: .html)
        threads = try c.decodeIfPresent([CommentThread].self, forKey: .threads) ?? []
        target = try c.decodeIfPresent(String.self, forKey: .target) ?? ArtifactTarget.of(slug)
        commentsRev = try c.decodeIfPresent(String.self, forKey: .commentsRev) ?? ""
    }
}

public struct PageMark: Encodable, Sendable {
    public let offset: Int
    public let kind: String

    public init(offset: Int, kind: String) {
        self.offset = offset
        self.kind = kind
    }

    public func encode(to encoder: Encoder) throws {
        var pair = encoder.unkeyedContainer()
        try pair.encode(offset)
        try pair.encode(kind)
    }
}

public struct ArtifactPlaces: Decodable, Sendable {
    public let slug: String
    public let version: String
    public let places: [String: CommentPlace?]
}

/// The whole state a page keeps (§10.8.1), as JSON text.
public struct ArtifactState: Codable, Sendable {
    public var slug: String
    public var json: String
    public var rev: String? = nil
}

public struct PageMessageResponse: Decodable, Sendable, Equatable {
    public let said: String
    public let chat: String
    public let title: String
}

/// The live deck state (§10.10). Image bytes are fetched separately when the runtime asks for them.
public struct DeckState: Codable, Sendable, Equatable {
    public struct Slide: Codable, Sendable, Equatable {
        public var id: String
        public var sha: String
        public var html: String
    }

    public struct Image: Codable, Sendable, Equatable {
        public var sha: String
        public var data: String?
    }

    public var slug: String
    public var title: String
    public var version: String
    public var sha: String?
    public var size: String
    public var css: String
    public var order: [String]
    public var skipped: [String]
    public var problems: [String]
    public var slides: [Slide]
    public var images: [String: Image]
}

public struct DeckLooking: Codable, Sendable, Equatable {
    public struct Selection: Codable, Sendable, Equatable {
        public let el: String
        public let kind: String
        public let label: String

        public init(el: String, kind: String, label: String) {
            self.el = el
            self.kind = kind
            self.label = label
        }
    }

    public let slug: String
    public let slide: String
    public let selected: [Selection]
    public private(set) var title: String?

    public init(slug: String, slide: String, selected: [Selection]) {
        self.slug = slug
        self.slide = slide
        self.selected = selected
    }
}

/// A combined queued turn can carry several contexts.
public enum TurnLooking: Codable, Sendable, Equatable {
    case one(DeckLooking)
    case several([DeckLooking])

    public var contexts: [DeckLooking] {
        switch self {
        case .one(let context): [context]
        case .several(let contexts): contexts
        }
    }

    public init(from decoder: any Decoder) throws {
        let value = try decoder.singleValueContainer()
        if let one = try? value.decode(DeckLooking.self) { self = .one(one) }
        else { self = .several(try value.decode([DeckLooking].self)) }
    }

    public func encode(to encoder: any Encoder) throws {
        var value = encoder.singleValueContainer()
        switch self {
        case .one(let one): try value.encode(one)
        case .several(let several): try value.encode(several)
        }
    }
}

public struct DeckEdit: Codable, Sendable, Equatable {
    public struct Base: Codable, Sendable, Equatable {
        public var deck: String?
        public var slides: [String: String]?
    }

    public var base: Base
    public var slides: [String: String?]?
    public var order: [String]?
    public var skipped: [String]?
    public var title: String?
}

public struct DeckVersion: Codable, Sendable, Equatable {
    public var version: String
    public var at: Date
    public var by: String
    public var slides: [String]
}

public struct DeckGoogleAccount: Codable, Sendable, Equatable, Identifiable {
    public var alias: String
    public var email: String
    public var ready: Bool
    public var why: String
    /// The steps that make it ready, when it is not (a missing scope).
    public var fix: GoogleFix? = nil
    public var id: String { alias }
}

/// Names of the Desktop OAuth clients saved on the server.
public struct GoogleClients: Codable, Sendable, Equatable {
    public var clients: [String]
}

/// How the last login started from the app went (`GET /google/<alias>/login`): none, waiting, done or failed.
public struct ClaudePlanStatus: Decodable, Sendable, Equatable {
    public enum Login: String, Decodable, Sendable {
        case ok, expired, missing
    }

    public let login: Login
    public let longLived: Bool
    /// Estimated expiry as a local calendar date (YYYY-MM-DD).
    public let expires: String?
    public let problem: String?
}

public struct ClaudeLoginStatus: Decodable, Sendable, Equatable {
    public enum State: String, Decodable, Sendable {
        case none, waiting, checking, done, failed
    }

    public let state: State
    public let url: URL?
    public let error: String?
}

public struct GoogleLoginState: Codable, Sendable, Equatable {
    public var state: String
    public var granted: [String]?
    public var missing: [String]?
    public var error: String?
}

/// The way out of an operator Google account's refusal (§1.5 `fix`, supervisor/google.py `fix`): a scope its login lacks
/// (`google_scope`: add it on Google Cloud's Data Access page, then log in again) or a login Google no longer takes
/// (`google_login`: log in again). The apps offer each step as a button where the refusal is shown.
public struct GoogleFix: Codable, Sendable, Equatable {
    public var kind: String
    public var alias: String
    /// Empty when the account is not logged in at all: then only the command (with `<address>`) is offered.
    public var address: String
    public var client: String
    /// `shaft google login …`, to run in a terminal on the Mac that runs SHAFT.
    public var command: String
    /// Whether the server has the Web application client a browser's login needs (the web UI's Log in again).
    public var web: Bool?
    /// The scope (or scopes, comma-separated) the login lacks, by its short name (drive.file).
    public var scope: String?
    /// Google Cloud's Data Access page for the account's client's project.
    public var console: String?

    public init(kind: String, alias: String, address: String, client: String, command: String, web: Bool? = nil,
                scope: String? = nil, console: String? = nil) {
        (self.kind, self.alias, self.address, self.client, self.command) = (kind, alias, address, client, command)
        (self.web, self.scope, self.console) = (web, scope, console)
    }

    public var missingScope: Bool { kind == "google_scope" }

    /// The Data Access page, only on Google Cloud's own console.
    public var consoleURL: URL? {
        guard let console, let url = URL(string: console), url.scheme == "https",
              url.host() == "console.cloud.google.com" else { return nil }
        return url
    }

    /// `shaft google login` arguments that log this account in again (nil without its address).
    public var loginArguments: [String]? {
        guard !address.isEmpty else { return nil }
        return ["google", "login", alias, address] + (client.isEmpty || client == alias ? [] : ["--client", client])
    }
}

public struct DeckImage: Codable, Sendable, Equatable {
    public var path: String
    public var sha: String
    public var data: String
}

public struct DocEntry: Codable, Sendable, Equatable, Identifiable {
    public var path: String
    private var titleValue: String?
    public var title: String {
        get { titleValue ?? (path as NSString).lastPathComponent }
        set { titleValue = newValue }
    }
    public var favoriteTitle: String {
        let folder = (path as NSString).deletingLastPathComponent
        return folder.isEmpty ? title : "\(folder)/\(title)"
    }
    public var bytes: Int
    public var mtime: Date
    /// SHA-256 hex, `"too-big"` when `tooBig`.
    public var sha: String
    public var tooBig: Bool
    public var openComments: Int
    public var inChat: Bool
    /// Moves whenever one of its comment threads changes; nil from a server before it.
    public var commentsRev: String? = nil
    /// Older servers omit this field. Keep that distinction when encoding the row again.
    private var favoriteValue: Bool?
    public var favoriteSupported: Bool { favoriteValue != nil }
    public internal(set) var favorite: Bool {
        get { favoriteValue ?? false }
        set { favoriteValue = newValue }
    }
    /// Pinned to the sidebar (§10.5.2), as listed; nil from a server before document pins. The sidebar's own list
    /// (InstancesStore.pins) is what the apps show, as it changes at once on a pin.
    public var pinned: Bool?
    /// Older servers omit this field. Keep that distinction when encoding the row again.
    private var changedValue: Bool?
    public var changed: Bool {
        get { changedValue ?? false }
        set { changedValue = newValue }
    }

    public var id: String { path }

    private enum CodingKeys: String, CodingKey {
        case path, bytes, mtime, sha, tooBig, openComments, inChat, commentsRev, pinned
        case favoriteValue = "favorite"
        case titleValue = "title"
        case changedValue = "changed"
    }

    init(path: String, bytes: Int, mtime: Date, sha: String, tooBig: Bool, openComments: Int, inChat: Bool,
         favorite: Bool? = nil, changed: Bool? = nil) {
        self.path = path
        self.bytes = bytes
        self.mtime = mtime
        self.sha = sha
        self.tooBig = tooBig
        self.openComments = openComments
        self.inChat = inChat
        self.favoriteValue = favorite
        self.changedValue = changed
    }
}

/// `POST /app/v1/artifacts/<n>/seen`'s and `POST /app/v1/docs/<n>/seen`'s answer.
public struct PageSeenResponse: Codable, Sendable, Equatable {
    public var seen: Bool
}

public struct DocFavoriteResponse: Codable, Sendable, Equatable {
    public var path: String
    public var favorite: Bool
}

public struct DocumentDetail: Codable, Sendable, Equatable {
    public var path: String
    public var title: String
    public var text: String
    public var sha: String
    public var inChat: Bool
    public var threads: [CommentThread]
    public var overwritten: Overwritten?
    public var history: Bool

    private enum CodingKeys: String, CodingKey {
        case path, title, text, sha, inChat, threads, overwritten, history
    }

    public init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        path = try fields.decode(String.self, forKey: .path)
        title = try fields.decodeIfPresent(String.self, forKey: .title) ?? (path as NSString).lastPathComponent
        text = try fields.decode(String.self, forKey: .text)
        sha = try fields.decode(String.self, forKey: .sha)
        inChat = try fields.decode(Bool.self, forKey: .inChat)
        threads = try fields.decode([CommentThread].self, forKey: .threads)
        overwritten = try fields.decodeIfPresent(Overwritten.self, forKey: .overwritten)
        history = try fields.decodeIfPresent(Bool.self, forKey: .history) ?? false
    }
}

public struct DocumentVersions: Codable, Sendable, Equatable {
    public var versions: [DocumentVersion]
}

public struct DocumentVersion: Codable, Sendable, Equatable, Identifiable {
    public var id: Int
    public var sha: String
    public var at: Date
    public var by: String
    public var bytes: Int
    public var added: Int
    public var removed: Int
}

public struct DocumentVersionDetail: Codable, Sendable, Equatable {
    public var version: DocumentVersion
    public var path: String
    public var text: String
    public var changes: String
    public var first: Bool

    private enum CodingKeys: String, CodingKey { case path, text, changes, first }

    public init(from decoder: Decoder) throws {
        version = try DocumentVersion(from: decoder)
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        path = try fields.decode(String.self, forKey: .path)
        text = try fields.decode(String.self, forKey: .text)
        changes = try fields.decode(String.self, forKey: .changes)
        first = try fields.decode(Bool.self, forKey: .first)
    }

    public func encode(to encoder: Encoder) throws {
        try version.encode(to: encoder)
        var fields = encoder.container(keyedBy: CodingKeys.self)
        try fields.encode(path, forKey: .path)
        try fields.encode(text, forKey: .text)
        try fields.encode(changes, forKey: .changes)
        try fields.encode(first, forKey: .first)
    }
}

/// Lines the operator wrote that a later write of the instance dropped (§10.2).
public struct Overwritten: Codable, Sendable, Equatable {
    public var lines: Int
    public var ts: Date
    public var diff: String
    public var text: String
}

public struct CommentThread: Codable, Sendable, Equatable, Identifiable {
    public var id: String
    public var doc: String
    public var by: String
    /// `"open"` or `"resolved"`.
    public var state: String
    public var created: Date
    public var anchor: CommentAnchor?
    public var docChanged: Bool
    public var posts: [CommentPost]
    public var unsectioned: [String]
    public var place: Placement = .absent

    public enum Placement: Sendable, Equatable {
        case absent
        case missing
        case found(CommentPlace)
    }

    private enum CodingKeys: String, CodingKey {
        case id, doc, by, state, created, anchor, docChanged, posts, unsectioned, place
    }
}

extension CommentThread {
    public init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        id = try fields.decode(String.self, forKey: .id)
        doc = try fields.decode(String.self, forKey: .doc)
        by = try fields.decode(String.self, forKey: .by)
        state = try fields.decode(String.self, forKey: .state)
        created = try fields.decode(Date.self, forKey: .created)
        anchor = try fields.decodeIfPresent(CommentAnchor.self, forKey: .anchor)
        docChanged = try fields.decode(Bool.self, forKey: .docChanged)
        posts = try fields.decode([CommentPost].self, forKey: .posts)
        unsectioned = try fields.decode([String].self, forKey: .unsectioned)
        if let value = try? fields.decode(CommentPlace.self, forKey: .place) {
            place = .found(value)
        } else if (try? fields.decodeNil(forKey: .place)) == true {
            place = .missing
        }
    }

    public func encode(to encoder: Encoder) throws {
        var fields = encoder.container(keyedBy: CodingKeys.self)
        try fields.encode(id, forKey: .id)
        try fields.encode(doc, forKey: .doc)
        try fields.encode(by, forKey: .by)
        try fields.encode(state, forKey: .state)
        try fields.encode(created, forKey: .created)
        try fields.encodeIfPresent(anchor, forKey: .anchor)
        try fields.encode(docChanged, forKey: .docChanged)
        try fields.encode(posts, forKey: .posts)
        try fields.encode(unsectioned, forKey: .unsectioned)
        switch place {
        case .absent: break
        case .missing: try fields.encodeNil(forKey: .place)
        case .found(let place): try fields.encode(place, forKey: .place)
        }
    }
}

public struct CommentPlace: Codable, Sendable, Equatable {
    public var how: String
    public var exact: String
    public var prefix: String
    public var suffix: String
    public var start: Int

    public var loose: Bool { how != "same" && how != "rewritten" }

    public init(how: String, exact: String, prefix: String, suffix: String, start: Int) {
        self.how = how
        self.exact = exact
        self.prefix = prefix
        self.suffix = suffix
        self.start = start
    }

    var anchor: CommentAnchor { CommentAnchor(exact: exact, prefix: prefix, suffix: suffix, start: start) }
}

/// Where a comment sits, in the document's rendered text (UTF-16 offsets, §10.2).
public struct CommentAnchor: Codable, Sendable, Equatable {
    public var exact: String
    public var prefix: String
    public var suffix: String
    public var start: Int
    public var slide: String?
    public var el: String?
    public var kind: String?
    /// How often an artifact's page had that text there, with the same text around it (§10.8.0).
    public var times: Int?

    public var isPageText: Bool { slide == nil && el == nil && kind == nil }

    public init(exact: String, prefix: String, suffix: String, start: Int) {
        self.exact = exact
        self.prefix = prefix
        self.suffix = suffix
        self.start = start
    }
}

public struct CommentPost: Codable, Sendable, Equatable, Identifiable {
    public var pid: String
    public var by: String
    public var text: String
    public var ts: Date
    public var unsent: Bool
    public var sent: String?
    public var turn: String?
    public var seen: String?
    public var suggestions: [DocumentSuggestion]

    public var id: String { pid }

    private enum CodingKeys: String, CodingKey {
        case pid, by, text, ts, unsent, sent, turn, seen, suggestions
    }

    public init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        pid = try fields.decode(String.self, forKey: .pid)
        by = try fields.decode(String.self, forKey: .by)
        text = try fields.decode(String.self, forKey: .text)
        ts = try fields.decode(Date.self, forKey: .ts)
        unsent = try fields.decode(Bool.self, forKey: .unsent)
        sent = try fields.decodeIfPresent(String.self, forKey: .sent)
        turn = try fields.decodeIfPresent(String.self, forKey: .turn)
        seen = try fields.decodeIfPresent(String.self, forKey: .seen)
        suggestions = try fields.decodeIfPresent([DocumentSuggestion].self, forKey: .suggestions) ?? []
    }
}

public struct DocumentSuggestion: Codable, Sendable, Equatable, Identifiable {
    public struct DiffPart: Codable, Sendable, Equatable {
        public var op: String
        public var text: String

        public init(from decoder: Decoder) throws {
            var fields = try decoder.unkeyedContainer()
            op = try fields.decode(String.self)
            text = try fields.decode(String.self)
        }

        public func encode(to encoder: Encoder) throws {
            var fields = encoder.unkeyedContainer()
            try fields.encode(op)
            try fields.encode(text)
        }
    }

    public var n: Int
    public var state: String
    public var old: String
    public var new: String
    public var diff: [DiffPart]
    public var applies: Bool

    public var id: Int { n }
}

public struct SuggestionItem: Codable, Sendable, Hashable {
    public var pid: String
    public var n: Int

    public init(pid: String, n: Int) {
        self.pid = pid
        self.n = n
    }
}

public enum SuggestionAction: String, Codable, Sendable {
    case accept, reject
}

public struct SuggestResponse: Codable, Sendable, Equatable {
    public var said: String
    public var threads: [String]
}

public struct SuggestionResponse: Codable, Sendable, Equatable {
    public var said: String
    public var threads: [String]
}

public struct DocSaveResponse: Codable, Sendable, Equatable {
    public var said: String
    public var path: String
    public var sha: String
}

/// An autosave's answer (§10.4 with `base`): the server merged the operator's text into what the document holds now.
/// `text` is what it holds after (the operator's text with any change the instance made meanwhile); `conflicts` counts
/// the places both changed differently, where the operator's text was kept (`dropped`: the instance's text there).
public struct DocAutosaveResponse: Codable, Sendable, Equatable {
    public var said: String
    public var path: String
    public var sha: String
    public var text: String
    public var conflicts: Int
    public var dropped: [String]
    /// Whether the save this one asked about (its `save_id`, with the text unchanged) is in; nil: nothing was asked, or an
    /// older server.
    public var known: Bool?

    public init(said: String = "saved", path: String, sha: String, text: String, conflicts: Int = 0,
                dropped: [String] = [], known: Bool? = nil) {
        self.said = said
        self.path = path
        self.sha = sha
        self.text = text
        self.conflicts = conflicts
        self.dropped = dropped
        self.known = known
    }

    enum CodingKeys: String, CodingKey { case said, path, sha, text, conflicts, dropped, known }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        said = try c.decodeIfPresent(String.self, forKey: .said) ?? "saved"
        path = try c.decode(String.self, forKey: .path)
        sha = try c.decode(String.self, forKey: .sha)
        text = try c.decode(String.self, forKey: .text)
        conflicts = try c.decodeIfPresent(Int.self, forKey: .conflicts) ?? 0
        dropped = try c.decodeIfPresent([String].self, forKey: .dropped) ?? []
        known = try c.decodeIfPresent(Bool.self, forKey: .known)
    }
}

public struct CommentResponse: Codable, Sendable, Equatable {
    public var said: String
    public var thread: String
    /// The conversation the comment was sent to (`"from"` for Main, otherwise a thread id); nil when kept unsent or
    /// from an older server.
    public var chat: String? = nil
}

// MARK: - Push (§11)

public struct PushRegisterRequest: Codable, Sendable, Equatable {
    public var token: String
    public var env: String
    public var topic: String
    public var platform: String
    /// `"enabled"`, `"disabled"` or `"unsupported"`; nil when omitted.
    public var timeSensitive: String?

    public init(token: String, env: String, topic: String, platform: String, timeSensitive: String? = nil) {
        self.token = token
        self.env = env
        self.topic = topic
        self.platform = platform
        self.timeSensitive = timeSensitive
    }
}

public struct PushRegisterResponse: Codable, Sendable, Equatable {
    public var push: PushState
}

public struct PushState: Codable, Sendable, Equatable {
    public var on: Bool
    public var env: String?
    public var reason: String
    public var timeSensitive: String? = nil
}

public struct PushStatus: Codable, Sendable, Equatable {
    public var on: Bool
    public var env: String?
    public var reason: String
    public var problem: String?
    public var timeSensitive: String? = nil

    /// The status and registration can both report the same setup problem.
    public static func notes(_ status: PushStatus?, loadProblem: String?, registered: String?) -> [String] {
        let messages: [String?]
        if let status {
            let problem = status.problem.flatMap { $0.isEmpty ? nil : $0 }
            if status.on {
                messages = [problem]
            } else if let problem {
                messages = [String(localized: "This server is not set up to send notifications."),
                            problem, status.reason, registered]
            } else {
                messages = [status.reason, registered]
            }
        } else {
            messages = [loadProblem, registered]
        }
        return messages.compactMap { $0?.isEmpty == false ? $0 : nil }.uniqued()
    }
}

private extension Array where Element == String {
    func uniqued() -> [String] {
        var seen = Set<String>()
        return filter { seen.insert($0).inserted }
    }
}

public struct RemovedResponse: Codable, Sendable, Equatable {
    public var removed: Bool
}

public struct PushLatest: Codable, Sendable, Equatable {
    public var events: [PushEvent]
    public var badge: Int
}

public struct PushEvent: Codable, Sendable, Equatable {
    public var title: String
    public var body: String
    public var url: String
    public var tag: String
    public var instance: String?
    /// The thread it is about (a chat id), `"from"` for the From feed, nil for the instance's current chat or from a
    /// server before threads.
    public var cid: String?
    public var question: NotificationQuestion? = nil
    /// The meeting it is about (ready or failed), nil for any other event or from an older server.
    public var meeting: String? = nil
    /// The reminder it is about (fallen due), nil for any other event or from an older server.
    public var reminder: String? = nil
    /// The firing of that reminder it shows: its buttons act on that one only (a reminder moved since is refused).
    public var reminderAt: String? = nil
    /// The push tells several reminders a car connection fired; `reminder` is the first of them.
    public var grouped: Bool? = nil
    public var approval: String? = nil
    public var timeSensitive: Bool? = nil
    public var event: String? = nil
}

// MARK: - Errors (§1.5)

public struct ErrorBody: Codable, Sendable, Equatable {
    public var error: ServerError
}

/// The server's error: `code` for the app, `message` for the screen. `sha`/`diff` come with `stale`, `version` with
/// `stale_version`, `done` (the setup steps already done) with a refused `POST /setup/instance` (§18.1).
public struct ServerError: Codable, Sendable, Equatable {
    public var code: String
    public var message: String
    public var sha: String?
    public var diff: String?
    public var version: String?
    public var settings: InstanceSettings? = nil
    public var done: [String]? = nil
    public var answer: ChoiceAnswer? = nil
    public var cleaned: String? = nil
    public var state: DeckState? = nil
    /// An operator Google account's way out of this refusal, when it has one.
    public var fix: GoogleFix? = nil
    /// The confirmation token and document list for an `unsaved_documents` refusal.
    public var token: String? = nil
    public var documents: [UnsavedDocument]? = nil

    public init(code: String, message: String, sha: String? = nil, diff: String? = nil, version: String? = nil) {
        self.code = code
        self.message = message
        self.sha = sha
        self.diff = diff
        self.version = version
    }
}

public struct UnsavedDocument: Codable, Sendable, Equatable {
    public var path: String
    public var why: String
}

// MARK: - Cycles (§16)

public struct CyclePlan: Codable, Sendable, Equatable {
    public var now: Now
    public var check: Check
    public var nextStep: NextStep?
    public var unfinished: [String]
    public var commitments: [Commitment]
    public var commitmentsError: String
    public var queue: Queue
    /// The instance's projects (`memory/projects.jsonl`); nil from a server before they were sent.
    public var projects: Projects?
    public var goals: String
    public var goalsError: String
    public var improvement: Improvement?
    public var improvementError: String

    public struct Now: Codable, Sendable, Equatable {
        public var state: String?
        public var since: String?
        public var goal: String?
    }

    public struct Check: Codable, Sendable, Equatable {
        public var next: String
        public var skipped: String
        public var paused: Bool
    }

    public struct NextStep: Codable, Sendable, Equatable {
        public var at: Date?
        public var action: String
        public var reviseIf: String?
    }

    public struct Commitment: Codable, Sendable, Equatable {
        public var id: String
        public var promise: String
        public var due: String?
        public var status: String
    }

    public struct Queue: Codable, Sendable, Equatable {
        public var state: String
        public var open: Int
        public var overdue: Int
        public var error: String
        public var rows: [Row]

        public struct Row: Codable, Sendable, Equatable {
            public var id: Int
            public var task: String
            public var dueAt: Date?
            public var dueAtIsDate: Bool
            public var dueAtText: String?
            public var overdue: Bool

            private enum CodingKeys: String, CodingKey { case id, task, dueAt, dueAtText, overdue }

            public init(from decoder: any Decoder) throws {
                let container = try decoder.container(keyedBy: CodingKeys.self)
                id = try container.decode(Int.self, forKey: .id)
                task = try container.decode(String.self, forKey: .task)
                dueAtText = try container.decodeIfPresent(String.self, forKey: .dueAtText)
                overdue = try container.decode(Bool.self, forKey: .overdue)
                if let text = try container.decodeIfPresent(String.self, forKey: .dueAt) {
                    dueAtIsDate = text.range(of: #"^\d{4}-\d{2}-\d{2}$"#, options: .regularExpression) != nil
                    // A plain due date has no time zone. Represent it at midnight UTC, never in the device's zone.
                    let stamp = dueAtIsDate ? text + "T00:00:00Z" : text
                    guard let date = SHAFTJSON.parseStamp(stamp) else {
                        throw DecodingError.dataCorruptedError(
                            forKey: .dueAt, in: container, debugDescription: "Invalid queue due date: \(text)")
                    }
                    dueAt = date
                } else {
                    dueAt = nil
                    dueAtIsDate = false
                }
            }
        }
    }

    public struct Improvement: Codable, Sendable, Equatable {
        public var at: Date?
        public var text: String
    }

    /// Open projects first (soonest deadline first) with how they stand against their boundaries, then closed ones
    /// (newest first) with their outcome and evidence. `error` is set, with no rows, when the record is unreadable.
    public struct Projects: Codable, Sendable, Equatable {
        public var open: Int
        public var rows: [Project]
        public var error: String
    }

    public struct Project: Codable, Sendable, Equatable {
        public var id: String
        public var name: String
        /// What "done" means for it, as the instance wrote when it opened it.
        public var success: String
        /// "open", "done", "abandoned" or "failed".
        public var status: String
        public var openedAt: Date?
        public var deadline: Date?
        /// Open only: "on track", "at risk: …" or "past boundary: …".
        public var health: String?
        public var hoursLeft: Double?
        public var calls: Int?
        public var budgetCalls: Int?
        /// Nil for a closed project and for a plan-billed model (no per-call cost).
        public var usd: Double?
        public var budgetUsd: Double?
        public var evidence: String?
        public var closedAt: Date?

        public var isOpen: Bool { status == "open" }
    }
}

public struct CycleDaysResponse: Codable, Sendable, Equatable {
    public var days: [CycleDay]
    public var next: String?
    public var judgeError: String
}

public struct CycleDay: Codable, Sendable, Equatable {
    public var date: String
    public var skippedLines: Int
    public var counts: Counts
    public var rows: [CycleRow]

    public struct Counts: Codable, Sendable, Equatable {
        public var cycles: Int
        public var yes: Int
        public var partial: Int
        public var no: Int
        public var none: Int
        public var judged: Int
        public var forYou: Int
        /// Cycles that delivered something; nil from a server before v0.92.0.
        public var delivered: Int?
        /// Cycles the `short` filter keeps (claim not "yes", or a judge's partial or no); nil before v0.92.0.
        public var fellShort: Int?
    }
}

public struct CycleRow: Codable, Sendable, Equatable, Identifiable {
    public var id: String
    public var at: Date?
    public var kind: String
    public var goal: String?
    public var claim: String?
    public var verdict: String?
    public var delivered: Bool
    public var origin: String?
    public var endedBy: String?
    public var rating: Rating?
    /// Nil from a server before cycle feedback.
    public var rateable: Bool?
}

public struct CycleDetail: Codable, Sendable, Equatable {
    public var id: String
    public var at: Date?
    public var kind: String
    public var content: String?
    public var planned: Planned?
    public var did: Did
    public var result: Result?
    public var left: Left?
    public var rating: Rating?
    /// Nil from a server before cycle feedback.
    public var rateable: Bool?

    public struct Planned: Codable, Sendable, Equatable {
        public var goal: String?
        public var successCriterion: String?
        public var origin: String?
        public var originRef: String?
        public var confidence: Double?
        public var predictions: [String]
        public var attention: [String]
    }

    public struct Did: Codable, Sendable, Equatable {
        public var whatHappened: String?
        public var durationS: Int?
        public var usd: Double?
        public var toolCalls: Int
        public var endedBy: String?
        public var wrappedUp: String?
        public var deliveredVia: String?
    }

    public struct Result: Codable, Sendable, Equatable {
        public var claim: String?
        public var surprises: [String]
        public var doubts: [String]
        public var judgeError: String
        public var judge: Judgment?
        public var second: Judgment?
    }

    public struct Judgment: Codable, Sendable, Equatable {
        public var verdict: String?
        public var claimSupported: Bool?
        public var firstError: String?
        public var reasoning: String?
        public var model: String?
        public var error: String
    }

    public struct Left: Codable, Sendable, Equatable {
        public var unfinished: [String]
        public var nextAction: NextAction?
        public var nextGoal: String?
    }

    public struct NextAction: Codable, Sendable, Equatable {
        public var action: String?
        public var reviseIf: String?
    }
}

/// Content revisions are opaque; saved order counters can also arrive as strings.
public enum OrderRevision: Codable, Sendable, Equatable {
    case text(String)
    case number(Int)

    public init(from decoder: any Decoder) throws {
        let value = try decoder.singleValueContainer()
        if let number = try? value.decode(Int.self) { self = .number(number) }
        else { self = .text(try value.decode(String.self)) }
    }

    public func encode(to encoder: any Encoder) throws {
        var value = encoder.singleValueContainer()
        switch self {
        case .text(let text): try value.encode(text)
        case .number(let number): try value.encode(number)
        }
    }

    public var counter: Int? {
        switch self {
        case .number(let number): number
        case .text(let text): Int(text)
        }
    }
}

public struct OrderMoveResponse: Codable, Sendable, Equatable {
    public var rev: OrderRevision?
    public var ids: [String]?
}

public struct PendingNotesResponse: Codable, Sendable, Equatable {
    public var notes: [PendingNote]?
}

public struct PendingNote: Codable, Sendable, Equatable, Identifiable {
    public var file: String?
    public var mid: String?
    public var text: String?
    public var ts: Date?
    public var cid: String?
    public var title: String?
    public var cancellable: Bool?
    public var id: String { file ?? mid ?? "" }
}
