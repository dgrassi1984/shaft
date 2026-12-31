import Foundation
import Observation

/// Known server states for a work (`GET /app/v1/work/<instance>`). Stored on the wire as a string so newer states
/// decode cleanly and are never hidden.
public enum WorkState: String, Sendable, CaseIterable, Codable {
    case waiting
    case working
    case stuck
    case scheduled
    case delivered
    case open
    case quiet
}

/// Lenient decoding helpers shared across the Work wire models so missing keys or unexpected formats never drop a row.
enum WorkDecoding {
    static func date<K: CodingKey>(in container: KeyedDecodingContainer<K>, forKey key: K) -> Date? {
        if let date = try? container.decodeIfPresent(Date.self, forKey: key) { return date }
        if let text = try? container.decodeIfPresent(String.self, forKey: key) { return parseDate(text) }
        return nil
    }

    /// Parses an RFC 3339 timestamp with offset, or a plain `YYYY-MM-DD` date (midnight UTC) for sorting.
    static func parseDate(_ text: String) -> Date? {
        if let stamp = SHAFTJSON.parseStamp(text) { return stamp }
        let parts = text.split(separator: "-")
        guard parts.count == 3, let year = Int(parts[0]), let month = Int(parts[1]), let day = Int(parts[2]) else {
            return nil
        }
        var components = DateComponents()
        components.calendar = Calendar(identifier: .gregorian)
        components.timeZone = TimeZone(secondsFromGMT: 0)
        components.year = year
        components.month = month
        components.day = day
        return components.date
    }

    static func string<K: CodingKey>(in container: KeyedDecodingContainer<K>, forKey key: K) -> String {
        (try? container.decodeIfPresent(String.self, forKey: key)) ?? ""
    }

    static func optionalString<K: CodingKey>(in container: KeyedDecodingContainer<K>, forKey key: K) -> String? {
        guard let value = try? container.decodeIfPresent(String.self, forKey: key), !value.isEmpty else { return nil }
        return value
    }
}

/// One concrete output or delivery recorded for a cycle (`Fact` in the Work API).
public struct WorkFact: Codable, Sendable, Equatable, Identifiable {
    public enum KnownKind: String, Sendable, CaseIterable {
        case message
        case document
        case artifact
        case draft
        case remarkable
        case chatDraft = "chat_draft"
    }

    /// Kept as a string so kinds added by a newer server still show as plain rows.
    public var kind: String
    public var at: Date?
    public var ref: String
    public var title: String
    public var cid: String?

    public var knownKind: KnownKind? { KnownKind(rawValue: kind) }
    public var id: String { "\(kind):\(ref):\(cid ?? ""):\(at?.timeIntervalSince1970 ?? 0)" }

    public var displayTitle: String {
        if !title.isEmpty { return title }
        if !ref.isEmpty { return (ref as NSString).lastPathComponent }
        return kind.isEmpty ? "Result" : kind
    }

    public init(kind: String, at: Date? = nil, ref: String = "", title: String = "", cid: String? = nil) {
        self.kind = kind
        self.at = at
        self.ref = Self.normalizedRef(kind: kind, ref: ref)
        self.title = title
        self.cid = cid
    }

    enum CodingKeys: String, CodingKey {
        case kind, at, ref, title, cid
    }

    public init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        kind = WorkDecoding.string(in: container, forKey: .kind)
        at = WorkDecoding.date(in: container, forKey: .at)
        ref = Self.normalizedRef(kind: kind, ref: WorkDecoding.string(in: container, forKey: .ref))
        title = WorkDecoding.string(in: container, forKey: .title)
        cid = WorkDecoding.optionalString(in: container, forKey: .cid)
    }
    private static func normalizedRef(kind: String, ref: String) -> String {
        guard kind == "artifact", ref.hasPrefix("notes/artifacts/") else { return ref }
        return String(ref.dropFirst("notes/artifacts/".count).split(separator: "/").first ?? "")
    }

}

/// When the next check or due promise for a work falls (`next: {at, text}`).
public struct WorkNext: Codable, Sendable, Equatable {
    public var at: Date?
    /// The wire string when `at` is a plain date or non-ISO description.
    public var atRaw: String?
    public var text: String

    public var isDateOnly: Bool { atRaw.map { Self.dateOnlyEnd($0) != nil } ?? false }

    private static func dateOnlyEnd(_ text: String, calendar: Calendar = .current) -> Date? {
        let parts = text.split(separator: "-", omittingEmptySubsequences: false)
        guard parts.map(\.count) == [4, 2, 2], let year = Int(parts[0]),
              let month = Int(parts[1]), let day = Int(parts[2]) else { return nil }
        var gregorian = Calendar(identifier: .gregorian)
        gregorian.timeZone = calendar.timeZone
        guard let date = gregorian.date(from: DateComponents(year: year, month: month, day: day)),
              let interval = gregorian.dateInterval(of: .day, for: date) else { return nil }
        let actual = gregorian.dateComponents([.year, .month, .day], from: date)
        guard actual.year == year, actual.month == month, actual.day == day else { return nil }
        // The whole day follows any timed deadline on that day.
        return interval.end.addingTimeInterval(-0.000001)
    }

    public init(at: Date? = nil, atRaw: String? = nil, text: String = "") {
        self.at = at ?? atRaw.flatMap { Self.dateOnlyEnd($0) }
        self.atRaw = atRaw
        self.text = text
    }

    enum CodingKeys: String, CodingKey {
        case at, text
    }

    public init(from decoder: any Decoder) throws {
        try self.init(from: decoder, calendar: .current)
    }

    init(from decoder: any Decoder, calendar: Calendar) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        let raw = WorkDecoding.optionalString(in: container, forKey: .at)
        atRaw = raw
        at = raw.flatMap { Self.dateOnlyEnd($0, calendar: calendar) } ?? WorkDecoding.date(in: container, forKey: .at)
        text = WorkDecoding.string(in: container, forKey: .text)
    }

    public func encode(to encoder: any Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        if isDateOnly, let atRaw {
            try container.encode(atRaw, forKey: .at)
        } else if let at {
            try container.encode(at, forKey: .at)
        } else if let atRaw {
            try container.encode(atRaw, forKey: .at)
        }
        try container.encode(text, forKey: .text)
    }
}

/// What the instance is running right now (`now: {goal, since, work, paused}|null`).
public struct WorkNow: Codable, Sendable, Equatable {
    public var goal: String
    public var since: Date?
    /// Work id if already filed to a work; nil while filing is still running in the background.
    public var work: String?
    public var paused: Bool
    private var workRef: WorkRef?

    public init(goal: String, since: Date? = nil, work: String? = nil, paused: Bool = false) {
        self.goal = goal
        self.since = since
        self.work = work
        self.paused = paused
    }

    enum CodingKeys: String, CodingKey {
        case goal, since, work, paused
    }

    public init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        goal = WorkDecoding.string(in: container, forKey: .goal)
        since = WorkDecoding.date(in: container, forKey: .since)
        paused = (try? container.decodeIfPresent(Bool.self, forKey: .paused)) ?? false
        // Accept either a bare work id string or a `{id, title}` object.
        if let id = WorkDecoding.optionalString(in: container, forKey: .work) {
            work = id
        } else if let ref = try? container.decodeIfPresent(WorkRef.self, forKey: .work), !ref.id.isEmpty {
            work = ref.id
            workRef = ref
        } else {
            work = nil
        }
    }

    public func encode(to encoder: any Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(goal, forKey: .goal)
        try container.encode(paused, forKey: .paused)
        try container.encodeIfPresent(since, forKey: .since)
        if let workRef, workRef.id == work {
            try container.encode(workRef, forKey: .work)
        } else {
            try container.encodeIfPresent(work, forKey: .work)
        }
    }
}

/// Internal maintenance tasks done by the instance in the last 24 hours (`upkeep: {count, rows}`).
public struct WorkUpkeep: Codable, Sendable, Equatable {
    public struct Row: Codable, Sendable, Equatable, Identifiable {
        public var at: Date?
        public var goal: String

        public var id: String { "\(at?.timeIntervalSince1970 ?? 0):\(goal)" }

        public init(at: Date? = nil, goal: String = "") {
            self.at = at
            self.goal = goal
        }

        enum CodingKeys: String, CodingKey {
            case at, goal
        }

        public init(from decoder: any Decoder) throws {
            let container = try decoder.container(keyedBy: CodingKeys.self)
            at = WorkDecoding.date(in: container, forKey: .at)
            goal = WorkDecoding.string(in: container, forKey: .goal)
        }
    }

    public var count: Int
    public var rows: [Row]

    public init(count: Int = 0, rows: [Row] = []) {
        self.count = count
        self.rows = rows
    }

    enum CodingKeys: String, CodingKey {
        case count, rows
    }

    public init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        rows = (try? container.decodeIfPresent([Row].self, forKey: .rows)) ?? []
        count = (try? container.decodeIfPresent(Int.self, forKey: .count)) ?? rows.count
    }
}

/// When and why a work was closed (`closed: {at, by, why}|null`).
public struct WorkClosed: Codable, Sendable, Equatable {
    public var at: Date?
    public var by: String
    public var why: String

    public init(at: Date? = nil, by: String = "", why: String = "") {
        self.at = at
        self.by = by
        self.why = why
    }

    enum CodingKeys: String, CodingKey {
        case at, by, why
    }

    public init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        let at = WorkDecoding.date(in: container, forKey: .at)
        let by = WorkDecoding.string(in: container, forKey: .by)
        let why = WorkDecoding.string(in: container, forKey: .why)
        guard at != nil || !by.isEmpty || !why.isEmpty else {
            throw DecodingError.dataCorrupted(
                DecodingError.Context(codingPath: decoder.codingPath, debugDescription: "Malformed closed object")
            )
        }
        self.at = at
        self.by = by
        self.why = why
    }
}

/// One work row returned by `GET /app/v1/work/<instance>`.
public struct WorkRow: Codable, Sendable, Equatable, Identifiable {
    public var id: String
    public var title: String
    public var why: String
    /// Stored as a string so unknown states from newer servers decode cleanly and remain visible.
    public var state: String
    public var change: String
    /// Timestamp of the newest record.
    public var at: Date?
    public var next: WorkNext?
    /// True when the newest change is later than the operator's shared `seen_at`.
    public var changed: Bool
    public var deliveredAt: Date?
    public var group: WorkGroupRef?
    public var count: Int
    public var stopped = false
    public var closed: WorkClosed? = nil
    public var closable = false

    public var knownState: WorkState? { WorkState(rawValue: state) }

    public var displayTitle: String {
        if !title.isEmpty { return title }
        if !id.isEmpty { return id }
        return "Untitled work"
    }

    public init(id: String, title: String, why: String = "", state: String = "open", change: String = "",
                at: Date? = nil, next: WorkNext? = nil, changed: Bool = false, deliveredAt: Date? = nil,
                group: WorkGroupRef? = nil, count: Int = 0, closed: WorkClosed? = nil, closable: Bool = false) {
        self.id = id
        self.title = title
        self.why = why
        self.state = state
        self.change = change
        self.at = at
        self.next = next
        self.changed = changed
        self.deliveredAt = deliveredAt
        self.group = group
        self.count = count
        self.closed = closed
        self.closable = closable
    }

    enum CodingKeys: String, CodingKey {
        case id, title, why, state, change, at, next, changed, deliveredAt, group, count, stopped, closed, closable
    }

    public init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        id = WorkDecoding.string(in: container, forKey: .id)
        title = WorkDecoding.string(in: container, forKey: .title)
        why = WorkDecoding.string(in: container, forKey: .why)
        state = WorkDecoding.string(in: container, forKey: .state)
        change = WorkDecoding.string(in: container, forKey: .change)
        at = WorkDecoding.date(in: container, forKey: .at)
        next = try? container.decodeIfPresent(WorkNext.self, forKey: .next)
        changed = (try? container.decodeIfPresent(Bool.self, forKey: .changed)) ?? false
        deliveredAt = WorkDecoding.date(in: container, forKey: .deliveredAt)
        group = try? container.decodeIfPresent(WorkGroupRef.self, forKey: .group)
        count = (try? container.decodeIfPresent(Int.self, forKey: .count)) ?? 0
        stopped = (try? container.decodeIfPresent(Bool.self, forKey: .stopped)) ?? false
        closed = try? container.decodeIfPresent(WorkClosed.self, forKey: .closed)
        closable = (try? container.decodeIfPresent(Bool.self, forKey: .closable)) ?? false
    }
}

/// Something an instance is waiting for from someone else.
public struct WorkWait: Codable, Sendable, Equatable, Identifiable {
    public var id: String
    public var what: String
    public var source: String
    public var person: String
    public var since: Date?
    public var due: Date
    public var cid: String?

    enum CodingKeys: String, CodingKey {
        case id, what, source, person, since, due, cid
    }

    public init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        guard let id = WorkDecoding.optionalString(in: container, forKey: .id),
              let what = WorkDecoding.optionalString(in: container, forKey: .what),
              let source = WorkDecoding.optionalString(in: container, forKey: .source),
              let due = WorkDecoding.date(in: container, forKey: .due) else {
            throw DecodingError.dataCorrupted(
                DecodingError.Context(codingPath: decoder.codingPath, debugDescription: "Malformed wait")
            )
        }
        self.id = id
        self.what = what
        self.source = source
        self.due = due
        person = WorkDecoding.string(in: container, forKey: .person)
        since = WorkDecoding.date(in: container, forKey: .since)
        cid = WorkDecoding.optionalString(in: container, forKey: .cid)
    }
}

/// Top-level payload of `GET /app/v1/work/<instance>`.
public struct InstanceWork: Codable, Sendable, Equatable {
    public var now: WorkNow?
    public var lastCycle: Date?
    public var works: [WorkRow]
    public var waits: [WorkWait] = []
    public var upkeep: WorkUpkeep
    public var unfiled: Int
    public var error: String

    public init(now: WorkNow? = nil, works: [WorkRow] = [], upkeep: WorkUpkeep = WorkUpkeep(),
                unfiled: Int = 0, error: String = "", lastCycle: Date? = nil) {
        self.now = now
        self.lastCycle = lastCycle
        self.works = works
        self.upkeep = upkeep
        self.unfiled = unfiled
        self.error = error
    }

    enum CodingKeys: String, CodingKey {
        case now, works, waits, upkeep, unfiled, error, lastCycle
    }

    public init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        now = try? container.decodeIfPresent(WorkNow.self, forKey: .now)
        lastCycle = WorkDecoding.date(in: container, forKey: .lastCycle)
        works = (try? container.decodeIfPresent([WorkRow].self, forKey: .works)) ?? []
        if var rows = try? container.nestedUnkeyedContainer(forKey: .waits) {
            while !rows.isAtEnd {
                let decoder = try rows.superDecoder()
                if let wait = try? WorkWait(from: decoder) { waits.append(wait) }
            }
        }
        upkeep = (try? container.decodeIfPresent(WorkUpkeep.self, forKey: .upkeep)) ?? WorkUpkeep()
        unfiled = (try? container.decodeIfPresent(Int.self, forKey: .unfiled)) ?? 0
        error = WorkDecoding.string(in: container, forKey: .error)
    }
}

/// One change entry in a work's timeline (`GET /app/v1/work/<instance>/<id>`).
public struct WorkEvent: Codable, Sendable, Equatable, Identifiable {
    public var at: Date?
    public var text: String
    public var facts: [WorkFact]
    public var asked: Bool

    public var id: String { "\(at?.timeIntervalSince1970 ?? 0):\(text):\(asked)" }

    public init(at: Date? = nil, text: String = "", facts: [WorkFact] = [], asked: Bool = false) {
        self.at = at
        self.text = text
        self.facts = facts
        self.asked = asked
    }

    enum CodingKeys: String, CodingKey {
        case at, text, facts, asked
    }

    public init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        at = WorkDecoding.date(in: container, forKey: .at)
        text = WorkDecoding.string(in: container, forKey: .text)
        facts = (try? container.decodeIfPresent([WorkFact].self, forKey: .facts)) ?? []
        asked = (try? container.decodeIfPresent(Bool.self, forKey: .asked)) ?? false
    }
}

/// A promise linked to a work (`promises` in `GET /app/v1/work/<instance>/<id>`).
public struct WorkPromise: Codable, Sendable, Equatable, Identifiable {
    public var id: String
    public var promise: String
    public var due: String?
    public var status: String
    public var criterion: String
    public var madeTo: String
    public var isSelf: Bool
    public var group: WorkGroupRef? = nil

    public init(id: String, promise: String, due: String? = nil, status: String = "open",
                criterion: String = "", madeTo: String = "operator", isSelf: Bool = false) {
        self.id = id
        self.promise = promise
        self.due = due
        self.status = status
        self.criterion = criterion
        self.madeTo = madeTo
        self.isSelf = isSelf
    }

    /// Converts to `InstanceCommitments.Promise` so detail and fallback views share the same `PromiseRow`.
    public var asCommitmentPromise: InstanceCommitments.Promise {
        InstanceCommitments.Promise(id: id, promise: promise, due: due, status: status,
                                    madeTo: madeTo, criterion: criterion, isSelf: isSelf, group: group)
    }

    enum CodingKeys: String, CodingKey {
        case id, promise, due, status, criterion, madeTo, group
        case isSelf = "self"
    }

    public init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        id = WorkDecoding.string(in: container, forKey: .id)
        promise = WorkDecoding.string(in: container, forKey: .promise)
        due = WorkDecoding.optionalString(in: container, forKey: .due)
        status = WorkDecoding.string(in: container, forKey: .status)
        criterion = WorkDecoding.string(in: container, forKey: .criterion)
        let to = WorkDecoding.string(in: container, forKey: .madeTo)
        madeTo = to.isEmpty ? "operator" : to
        isSelf = (try? container.decodeIfPresent(Bool.self, forKey: .isSelf)) ?? false
        group = try? container.decodeIfPresent(WorkGroupRef.self, forKey: .group)
    }
}

/// A conversation linked to a work (`chats` in `GET /app/v1/work/<instance>/<id>`).
public struct WorkChat: Codable, Sendable, Equatable, Identifiable {
    public var cid: String
    public var title: String

    public var id: String { cid }
    public var ref: ChatRef { cid == ChatRef.fromID ? .from : .thread(cid) }

    public var displayTitle: String {
        if !title.isEmpty { return title }
        return cid == ChatRef.fromID ? "Main" : cid
    }

    public init(cid: String, title: String = "") {
        self.cid = cid
        self.title = title
    }

    enum CodingKeys: String, CodingKey {
        case cid, title
    }

    public init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        cid = WorkDecoding.string(in: container, forKey: .cid)
        title = WorkDecoding.string(in: container, forKey: .title)
    }
}

/// Full detail of a single work (`GET /app/v1/work/<instance>/<id>`).
/// The server flattens the `WorkRow` fields alongside `events`, `results`, `promises`, `chats` and `stopped`.
public struct WorkDetail: Codable, Sendable, Equatable, Identifiable {
    public var row: WorkRow
    public var events: [WorkEvent]
    public var results: [WorkFact]
    public var promises: [WorkPromise]
    public var chats: [WorkChat]
    public var stopped: Bool

    public var id: String { row.id }

    public func chat(for fact: WorkFact) -> WorkChat? {
        guard let cid = fact.cid, !cid.isEmpty else { return nil }
        return chats.first { $0.cid == cid }
    }

    public init(row: WorkRow, events: [WorkEvent] = [], results: [WorkFact] = [],
                promises: [WorkPromise] = [], chats: [WorkChat] = [], stopped: Bool = false) {
        self.row = row
        self.events = events
        self.results = results
        self.promises = promises
        self.chats = chats
        self.stopped = stopped
    }

    enum CodingKeys: String, CodingKey {
        case events, results, promises, chats, stopped
    }

    public init(from decoder: any Decoder) throws {
        row = try WorkRow(from: decoder)
        let container = try decoder.container(keyedBy: CodingKeys.self)
        events = (try? container.decodeIfPresent([WorkEvent].self, forKey: .events)) ?? []
        results = (try? container.decodeIfPresent([WorkFact].self, forKey: .results)) ?? []
        promises = (try? container.decodeIfPresent([WorkPromise].self, forKey: .promises)) ?? []
        chats = (try? container.decodeIfPresent([WorkChat].self, forKey: .chats)) ?? []
        stopped = (try? container.decodeIfPresent(Bool.self, forKey: .stopped)) ?? false
    }

    public func encode(to encoder: any Encoder) throws {
        try row.encode(to: encoder)
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(events, forKey: .events)
        try container.encode(results, forKey: .results)
        try container.encode(promises, forKey: .promises)
        try container.encode(chats, forKey: .chats)
        try container.encode(stopped, forKey: .stopped)
    }
}

/// Actions accepted by `POST /app/v1/work/<instance>/<id>`.
public enum WorkAction: Encodable, Sendable, Equatable {
    case merge(into: String)
    case stop
    case follow
    case done
    case reopen
    case seen(at: Date)

    private enum CodingKeys: String, CodingKey {
        case action, into, at
    }

    public func encode(to encoder: any Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        switch self {
        case .merge(let into):
            try container.encode("merge", forKey: .action)
            try container.encode(into, forKey: .into)
        case .stop:
            try container.encode("stop", forKey: .action)
        case .follow:
            try container.encode("follow", forKey: .action)
        case .done:
            try container.encode("done", forKey: .action)
        case .reopen:
            try container.encode("reopen", forKey: .action)
        case .seen(let at):
            try container.encode("seen", forKey: .action)
            try container.encode(at, forKey: .at)
        }
    }
}

/// Lenient response for Work mutation endpoints (`POST /work/<n>/<id>` and `POST /work/<n>`).
public struct WorkActionResponse: Decodable, Sendable, Equatable {
    public var ok: Bool?
    public var id: String?
    public var mergedInto: String?

    enum CodingKeys: String, CodingKey {
        case ok, id, mergedInto
    }

    public init(ok: Bool? = nil, id: String? = nil, mergedInto: String? = nil) {
        self.ok = ok
        self.id = id
        self.mergedInto = mergedInto
    }

    public init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        ok = try? container.decodeIfPresent(Bool.self, forKey: .ok)
        id = WorkDecoding.optionalString(in: container, forKey: .id)
        mergedInto = WorkDecoding.optionalString(in: container, forKey: .mergedInto)
    }
}

// MARK: - API Client

extension APIClient {
    /// `GET /app/v1/work/<instance>` (with ETag and optional `?all=1`).
    public func work(_ instance: String, all: Bool = false,
                     etag: String? = nil) async throws -> Conditional<InstanceWork> {
        let query = all ? [URLQueryItem(name: "all", value: "1")] : []
        return try await conditionalGet("/app/v1/work/\(instance)", etag: etag, query: query, caching: !all)
    }

    /// `POST /app/v1/waits/<instance>/close`.
    public func closeWait(_ instance: String, id: String) async throws -> OkResponse {
        try await post("/app/v1/waits/\(instance)/close", json: ["id": id])
    }

    /// `GET /app/v1/work/<instance>/<id>`.
    public func workDetail(_ instance: String, id: String,
                           etag: String? = nil) async throws -> Conditional<WorkDetail> {
        try await conditionalGet("/app/v1/work/\(instance)/\(id)", etag: etag, caching: true)
    }

    /// `POST /app/v1/work/<instance>/<id>`.
    public func workAction(_ instance: String, id: String, _ action: WorkAction) async throws -> WorkActionResponse {
        try await post("/app/v1/work/\(instance)/\(id)", json: action)
    }

    /// `POST /app/v1/work/<instance>` `{action: "seen_all", at}`.
    public func markAllWorkSeen(_ instance: String, at: Date) async throws -> WorkActionResponse {
        struct Body: Encodable {
            let action = "seen_all"
            let at: Date
        }
        return try await post("/app/v1/work/\(instance)", json: Body(at: at))
    }
}

// MARK: - Presentation & Grouping

/// Stable identity of a work across instances.
public struct WorkKey: Hashable, Codable, Sendable {
    public var instance: String
    public var id: String

    public var rawID: String { "\(instance)/\(id)" }

    public init(instance: String, id: String) {
        self.instance = instance
        self.id = id
    }
}

/// One work row paired with its instance and live-cycle status.
public struct WorkEntry: Identifiable, Equatable, Sendable {
    public var instance: String
    public var row: WorkRow
    public var isLive: Bool
    public var liveGoal: String?
    public var liveSince: Date?
    public var paused: Bool

    public var key: WorkKey { WorkKey(instance: instance, id: row.id) }
    public var id: String { key.rawID }

    public init(instance: String, row: WorkRow, isLive: Bool = false, liveGoal: String? = nil, liveSince: Date? = nil,
                paused: Bool = false) {
        self.instance = instance
        self.row = row
        self.isLive = isLive
        self.liveGoal = liveGoal
        self.liveSince = liveSince
        self.paused = paused
    }
}

/// A live cycle shown separately when its work is absent or belongs in Waiting for you.
public struct WorkLiveItem: Identifiable, Hashable, Sendable {
    public var instance: String
    public var goal: String
    public var since: Date?
    public var paused: Bool
    public var work: String?

    public var id: String { "live:\(instance)" }
    public var workKey: WorkKey? { work.map { WorkKey(instance: instance, id: $0) } }

    public init(instance: String, goal: String, since: Date? = nil, paused: Bool = false, work: String? = nil) {
        self.instance = instance
        self.goal = goal
        self.since = since
        self.paused = paused
        self.work = work
    }

    public func isSameCycle(as other: WorkLiveItem) -> Bool {
        guard instance == other.instance else { return false }
        if let since, let otherSince = other.since {
            if since == otherSince { return true }
            // While a cycle prepares, the server knows only the minute the run took the instance (HH:MM); the exact
            // start, a little later, replaces it. Two exact starts are two cycles, however close.
            func isMinute(_ date: Date) -> Bool { date.timeIntervalSince1970.truncatingRemainder(dividingBy: 60) == 0 }
            guard isMinute(since) != isMinute(otherSince) else { return false }
            let (minute, exact) = isMinute(since) ? (since, otherSince) : (otherSince, since)
            return (0..<300).contains(exact.timeIntervalSince(minute))
                && (goal == other.goal || goal.isEmpty || other.goal.isEmpty)
        }
        return goal == other.goal || goal.isEmpty || other.goal.isEmpty
    }
}

public enum WorkCycleStatus: Equatable, Sendable {
    case live(WorkLiveItem)
    case filed(WorkLiveItem, WorkEntry)
    case ended
}

/// A scheduled routine (job) paired with its instance.
public struct WorkJobItem: Identifiable, Equatable, Sendable {
    public var instance: String
    public var job: InstanceCommitments.Job

    public var id: String { "\(instance)/job:\(job.plugin)" }

    public init(instance: String, job: InstanceCommitments.Job) {
        self.instance = instance
        self.job = job
    }
}

/// An open promise shown on the 404 fallback when the server does not serve `/work`.
public struct WorkPromiseItem: Identifiable, Equatable, Sendable {
    public var instance: String
    public var promise: InstanceCommitments.Promise

    public var id: String { "\(instance)/promise:\(promise.id)" }

    public init(instance: String, promise: InstanceCommitments.Promise) {
        self.instance = instance
        self.promise = promise
    }
}

/// One upkeep task row paired with its instance.
public struct WorkUpkeepItem: Identifiable, Equatable, Sendable {
    public var instance: String
    public var at: Date?
    public var goal: String

    public var id: String { "\(instance):\(at?.timeIntervalSince1970 ?? 0):\(goal)" }

    public init(instance: String, at: Date? = nil, goal: String) {
        self.instance = instance
        self.at = at
        self.goal = goal
    }
}

/// A wait paired with its instance for the Work screen.
public struct WorkWaitItem: Identifiable, Equatable, Sendable {
    public var instance: String
    public var wait: WorkWait

    public var key: WorkKey { WorkKey(instance: instance, id: wait.id) }
    public var id: String { key.rawID }
}

/// The ordered Work sections with expandable previews.
public enum WorkSectionKind: String, CaseIterable, Hashable, Sendable {
    case waiting
    case meetings
    case waits
    case inProgress
    case stuck
    case open
    case scheduled
    case delivered
}

/// One row in the waiting or meetings section: either an item (linked to its work if any), or a
/// `waiting` work whose waiting item was absent from `/waiting` so no row is ever hidden.
public enum WorkWaitingRow: Identifiable, Equatable, Sendable {
    case item(WaitingItem, work: WorkEntry?)
    case work(WorkEntry)

    public var id: String {
        switch self {
        case .item(let item, _): "waiting:\(item.id)"
        case .work(let entry): "work:\(entry.id)"
        }
    }

    public var linkedWork: WorkEntry? {
        switch self {
        case .item(_, let work): work
        case .work(let entry): entry
        }
    }
}

/// Grouped, filtered, and ordered rows for the Work screen.
public struct WorkSections: Equatable, Sendable {
    public var waiting: [WorkWaitingRow]
    public var meetings: [WorkWaitingRow]
    public var waits: [WorkWaitItem]
    /// Live cycles displayed separately from their work, including cycles on waiting works.
    public var liveUnfiled: [WorkLiveItem]
    /// Live or working work rows.
    public var inProgress: [WorkEntry]
    public var stuckWorks: [WorkEntry]
    public var failingRoutines: [WorkJobItem]
    public var open: [WorkEntry]
    public var scheduled: [WorkEntry]
    public var delivered: [WorkEntry]
    /// Promises shown only for instances whose server returned 404 for `/work`.
    public var fallbackPromises: [WorkPromiseItem]
    public var ownPromises: [WorkPromiseItem]
    public var routines: [WorkJobItem]
    public var upkeep: [WorkUpkeepItem]
    public var upkeepCount: Int
    public var changedCount: Int

    public var changedWorks: [WorkEntry] {
        let entries = (waiting + meetings).compactMap(\.linkedWork) + inProgress + stuckWorks + open + scheduled + delivered
        var seen: Set<WorkKey> = []
        return entries.filter { $0.row.changed && seen.insert($0.key).inserted }
    }

    public var inProgressCount: Int { liveUnfiled.count + inProgress.count }
    public var stuckCount: Int { stuckWorks.count + failingRoutines.count }

    public var isEmpty: Bool {
        waiting.isEmpty && meetings.isEmpty && waits.isEmpty && liveUnfiled.isEmpty && inProgress.isEmpty && stuckWorks.isEmpty
            && failingRoutines.isEmpty && open.isEmpty && scheduled.isEmpty && delivered.isEmpty
            && fallbackPromises.isEmpty && ownPromises.isEmpty && routines.isEmpty && upkeepCount == 0
    }
}

/// Pure grouping, ordering, deduplication, and filtering rules for the Work screen.
public enum WorkPage {
    public static let sectionPreviewLimit = 8
    public static let deliveredWindowDays = 7

    public static func cycle(_ item: WorkLiveItem, live: [WorkLiveItem], works: [WorkEntry]) -> WorkCycleStatus {
        if let current = live.first(where: { item.isSameCycle(as: $0) }) {
            return .live(current)
        }
        for entry in works where entry.isLive && entry.instance == item.instance {
            guard let goal = entry.liveGoal else { continue }
            let current = WorkLiveItem(instance: entry.instance, goal: goal, since: entry.liveSince,
                                       paused: entry.paused, work: entry.row.id)
            if item.isSameCycle(as: current) { return .filed(current, entry) }
        }
        return .ended
    }

    public static func sections(
        works: [WorkEntry],
        waiting: [WaitingItem],
        live: [WorkLiveItem],
        routines: [WorkJobItem],
        fallbackPromises: [WorkPromiseItem],
        upkeep: [WorkUpkeepItem],
        upkeepCount: Int,
        instance: String?,
        query: String,
        now: Date = Date()
    ) -> WorkSections {
        sections(works: works, waiting: waiting, live: live, routines: routines, fallbackPromises: fallbackPromises,
                 ownPromises: [], upkeep: upkeep, upkeepCount: upkeepCount, instance: instance, query: query, now: now)
    }

    public static func sections(
        works: [WorkEntry],
        waiting: [WaitingItem],
        live: [WorkLiveItem],
        routines: [WorkJobItem],
        fallbackPromises: [WorkPromiseItem],
        ownPromises: [WorkPromiseItem],
        upkeep: [WorkUpkeepItem],
        upkeepCount: Int,
        instance: String?,
        query: String,
        now: Date = Date()
    ) -> WorkSections {
        sections(works: works, waiting: waiting, waits: [], live: live, routines: routines,
                 fallbackPromises: fallbackPromises, ownPromises: ownPromises, upkeep: upkeep,
                 upkeepCount: upkeepCount, instance: instance, query: query, now: now)
    }

    public static func sections(
        works: [WorkEntry],
        waiting: [WaitingItem],
        waits: [WorkWaitItem],
        live: [WorkLiveItem],
        routines: [WorkJobItem],
        fallbackPromises: [WorkPromiseItem],
        ownPromises: [WorkPromiseItem],
        upkeep: [WorkUpkeepItem],
        upkeepCount: Int,
        instance: String?,
        query: String,
        now: Date = Date()
    ) -> WorkSections {
        let trimmed = query.trimmingCharacters(in: .whitespacesAndNewlines)
        func matches(_ fields: [String]) -> Bool {
            trimmed.isEmpty || fields.contains {
                $0.range(of: trimmed, options: [.caseInsensitive, .diacriticInsensitive]) != nil
            }
        }
        func keepsInstance(_ name: String?) -> Bool {
            guard let instance else { return true }
            return name == instance
        }

        // Index all works by (instance, id) before filtering so waiting rows can always pick up their work's title
        // and changed state.
        let worksByKey = Dictionary(works.map { ($0.key, $0) }, uniquingKeysWith: { first, _ in first })

        func workFields(_ entry: WorkEntry) -> [String] {
            [entry.instance, entry.row.title, entry.row.why, entry.row.change,
             entry.row.next?.text ?? "", entry.liveGoal == "" ? String(localized: "Choosing what to do") : entry.liveGoal ?? "",
             entry.row.group?.name ?? ""]
        }
        var filteredWaitingItems: [WorkWaitingRow] = []
        var filteredMeetings: [WorkWaitingRow] = []
        for item in waiting where item.instanceWaits || item.knownKind == .meeting {
            guard item.instance == nil || keepsInstance(item.instance) else { continue }
            let linked = item.instance.flatMap { inst in
                item.work.flatMap { worksByKey[WorkKey(instance: inst, id: $0.id)] }
            }
            let searchable = [item.instance ?? "", item.title, item.displayTitle, item.detail ?? ""]
                + (linked.map(workFields) ?? [])
            guard matches(searchable) else { continue }
            let row = WorkWaitingRow.item(item, work: linked)
            if item.instanceWaits {
                filteredWaitingItems.append(row)
            } else {
                filteredMeetings.append(row)
            }
        }
        let coveredWorkKeys = Set((filteredWaitingItems + filteredMeetings).compactMap { $0.linkedWork?.key })
        let filteredWorks = works.filter {
            keepsInstance($0.instance) && (coveredWorkKeys.contains($0.key) || matches(workFields($0)))
        }

        var unmatchedWaiting: [WorkEntry] = []
        var inProgress: [WorkEntry] = []
        var stuck: [WorkEntry] = []
        var open: [WorkEntry] = []
        var unfiledByInstance: [String: WorkLiveItem] = [:]
        var scheduled: [WorkEntry] = []
        var delivered: [WorkEntry] = []
        let deliveredCutoff = now.addingTimeInterval(-Double(deliveredWindowDays) * 86_400)

        for entry in filteredWorks {
            let isLive = entry.isLive || entry.row.knownState == .working
            let covered = coveredWorkKeys.contains(entry.key)
            if isLive && (covered || entry.row.knownState == .waiting),
               unfiledByInstance[entry.instance] == nil || entry.liveGoal != nil {
                unfiledByInstance[entry.instance] = WorkLiveItem(instance: entry.instance,
                    goal: entry.liveGoal ?? entry.row.displayTitle, since: entry.liveSince, paused: entry.paused,
                    work: entry.row.id)
            }
            if covered { continue }
            switch entry.row.knownState {
            case .waiting:
                unmatchedWaiting.append(entry)
            case .working:
                inProgress.append(entry)
            case _ where entry.isLive:
                inProgress.append(entry)
            case .open, .quiet, nil:
                open.append(entry)
            case .stuck:
                stuck.append(entry)
            case .scheduled:
                scheduled.append(entry)
            case .delivered:
                let stamp = entry.row.deliveredAt ?? entry.row.at
                if stamp == nil || stamp! >= deliveredCutoff {
                    delivered.append(entry)
                }
            }
        }

        unmatchedWaiting.sort(by: newestFirst)
        inProgress.sort(by: newestFirst)
        stuck.sort(by: newestFirst)
        open.sort(by: newestFirst)
        scheduled.sort { lhs, rhs in
            let lhsNext = lhs.row.next?.at
            let rhsNext = rhs.row.next?.at
            switch (lhsNext, rhsNext) {
            case let (l?, r?) where l != r: return l < r
            case (_?, nil): return true
            case (nil, _?): return false
            default: return newestFirst(lhs, rhs)
            }
        }
        delivered.sort { lhs, rhs in
            let lhsAt = lhs.row.deliveredAt ?? lhs.row.at
            let rhsAt = rhs.row.deliveredAt ?? rhs.row.at
            switch (lhsAt, rhsAt) {
            case let (l?, r?) where l != r: return l > r
            case (_?, nil): return true
            case (nil, _?): return false
            default: return lhs.id < rhs.id
            }
        }

        for item in live where keepsInstance(item.instance) && matches([item.instance,
            item.goal.isEmpty ? String(localized: "Choosing what to do") : item.goal]) {
            unfiledByInstance[item.instance] = item
        }
        let filteredLive = unfiledByInstance.values.sorted { lhs, rhs in
            switch (lhs.since, rhs.since) {
            case let (l?, r?) where l != r: return l > r
            default: return lhs.instance < rhs.instance
            }
        }

        let filteredRoutines = routines.filter { item in
            keepsInstance(item.instance) && matches([item.instance, item.job.plugin, item.job.description, item.job.group?.name ?? ""])
        }
        let failingRoutines = filteredRoutines.filter { $0.job.state == "failing" }

        func matchesPromise(_ item: WorkPromiseItem) -> Bool {
            keepsInstance(item.instance)
                && matches([item.instance, item.promise.promise, item.promise.criterion, item.promise.madeTo, item.promise.group?.name ?? ""])
        }

        let filteredUpkeep = upkeep.filter { item in
            keepsInstance(item.instance) && matches([item.instance, item.goal])
        }
        let shownUpkeepCount = (instance == nil && trimmed.isEmpty) ? upkeepCount : filteredUpkeep.count

        let filteredWaits = waits.filter {
            keepsInstance($0.instance) && matches([$0.wait.what, $0.wait.person])
        }.sorted { $0.wait.due < $1.wait.due }

        var sections = WorkSections(
            waiting: filteredWaitingItems + unmatchedWaiting.map(WorkWaitingRow.work),
            meetings: filteredMeetings,
            waits: filteredWaits,
            liveUnfiled: filteredLive,
            inProgress: inProgress,
            stuckWorks: stuck,
            failingRoutines: failingRoutines,
            open: open,
            scheduled: scheduled,
            delivered: delivered,
            fallbackPromises: fallbackPromises.filter(matchesPromise),
            ownPromises: ownPromises.filter(matchesPromise),
            routines: filteredRoutines,
            upkeep: filteredUpkeep,
            upkeepCount: shownUpkeepCount,
            changedCount: 0
        )
        sections.changedCount = sections.changedWorks.count
        return sections
    }

    private static func newestFirst(_ lhs: WorkEntry, _ rhs: WorkEntry) -> Bool {
        let lhsAt = lhs.liveSince ?? lhs.row.at
        let rhsAt = rhs.liveSince ?? rhs.row.at
        switch (lhsAt, rhsAt) {
        case let (l?, r?) where l != r: return l > r
        case (_?, nil): return true
        case (nil, _?): return false
        default: return lhs.id < rhs.id
        }
    }
}

// MARK: - Observable Store

public enum WorkLoadSource: Equatable, Sendable {
    case all, routines, upkeep
}

public struct WorkLoadState: Sendable {
    public let answered: Bool
    public let updating: Bool
    public let failures: [String: String]
    public var hasFailure: Bool { !failures.isEmpty }
    public var confirmed: Bool { answered && !hasFailure }
}

/// Coordinates `/app/v1/work/<instance>`, `/app/v1/waiting`, and `/app/v1/commitments/<instance>` across instances.
/// Falls back cleanly to waiting items, promises, and routines when a server returns 404 for `/work`.
@MainActor
@Observable
public final class WorkStore {
    public private(set) var works: [WorkEntry] = []
    public private(set) var live: [WorkLiveItem] = []
    public private(set) var lastCycles: [String: Date] = [:]
    public private(set) var waiting: [WaitingItem] = []
    public private(set) var routines: [WorkJobItem] = []
    public private(set) var fallbackPromises: [WorkPromiseItem] = []
    public private(set) var ownPromises: [WorkPromiseItem] = []
    public private(set) var upkeep: [WorkUpkeepItem] = []
    public private(set) var upkeepCount = 0
    public private(set) var unfiledCount = 0
    /// Instances whose server answered 404 for `/work/<instance>`.
    public private(set) var fallbackInstances: Set<String> = []
    /// Per-instance read errors (never includes a 404 fallback on `/work`).
    public private(set) var failures: [String: String] = [:]
    /// Per-instance informational notices (jobs switched off, schedules not run, plugins being changed).
    public private(set) var notices: [String: [String]] = [:]
    public private(set) var waitingError: String?
    public var loaded: Bool {
        !sections(instance: nil, query: "").isEmpty || unfiledCount > 0 || !notices.isEmpty
            || state(instance: nil).confirmed
    }
    public var isRefreshing: Bool { refreshCount > 0 }

    private var refreshCount = 0
    private var waitingAnswered = false
    private var workAnswered: Set<String> = []
    private var commitmentsAnswered: Set<String> = []

    public private(set) var detail: WorkDetail?
    public private(set) var detailKey: WorkKey?
    public private(set) var detailLoading = false
    public private(set) var detailRead = ReadState()
    public var detailError: String? { detailRead.failure }
    public var actionError: String?
    private let groupChanges = WorkGroupChanges()
    public var changingGroup: Set<String> { groupChanges.changingGroup }
    public var groupError: APIError? { groupChanges.groupError }

    public func dismissGroupError() { groupChanges.clearError() }

    public func groups(for instance: String) -> [WorkGroupRef] {
        lastCommitmentsByInstance[instance]?.groups ?? []
    }

    public func promiseGroup(instance: String, id: String) -> WorkGroupRef? {
        if detailKey?.instance == instance, let promise = detail?.promises.first(where: { $0.id == id }) {
            return promise.group
        }
        return lastCommitmentsByInstance[instance]?.commitments.first(where: { $0.id == id })?.group
    }

    public func setGroup(instance: String, work: String, group: String?) async {
        await groupChanges.setGroup(client: client, instance: instance, work: work, group: group) {
            await self.refresh(instances: self.lastInstances, manual: true)
        }
    }

    @ObservationIgnored private let client: APIClient
    @ObservationIgnored private var waitingETag: String?
    @ObservationIgnored private var workETags: [String: String] = [:]
    private var lastWorkByInstance: [String: InstanceWork] = [:]
    private var lastCommitmentsByInstance: [String: InstanceCommitments] = [:]
    private var lastInstances: [String] = []
    @ObservationIgnored private var generation = 0
    @ObservationIgnored private var detailGeneration = 0
    @ObservationIgnored private var detailETag: String?
    @ObservationIgnored private var waitingMutations = 0
    @ObservationIgnored private var waitingGeneration = 0
    @ObservationIgnored private var waitMutations: [String: Int] = [:]
    @ObservationIgnored private var waitGenerations: [String: Int] = [:]
    @ObservationIgnored private var commitmentsETags: [String: String] = [:]
    @ObservationIgnored private var commitmentsFetched: [String: Date] = [:]
    @ObservationIgnored private var commitmentsGenerations: [String: Int] = [:]
    private var workErrors: [String: String] = [:]
    private var commitmentsErrors: [String: String] = [:]

    public init(client: APIClient) {
        self.client = client
    }

    public func state(instance: String?, instances: [String]? = nil, source: WorkLoadSource = .all) -> WorkLoadState {
        let names = instance.map { [$0] } ?? instances ?? lastInstances
        var unanswered = false
        var pending = false
        var messagesByName: [String: [String]] = [:]

        // `failed`: the request itself. An error inside a page can come from the disk, with the answer still on its way.
        func include(_ name: String, answered: Bool, failed: Bool, errors: [String?]) {
            let messages = errors.compactMap { $0 }.filter { !$0.isEmpty }
            unanswered = unanswered || !answered
            pending = pending || (!answered && !failed)
            // One server fault often fails both of an instance's reads: say it once.
            for message in messages where !messagesByName[name, default: []].contains(message) {
                messagesByName[name, default: []].append(message)
            }
        }

        if source == .all { include("", answered: waitingAnswered, failed: waitingError != nil, errors: [waitingError]) }
        for name in names {
            if source != .routines {
                include(name, answered: workAnswered.contains(name), failed: workErrors[name] != nil,
                        errors: workFailureMessages(name))
            }
            if source != .upkeep {
                include(name, answered: commitmentsAnswered.contains(name), failed: commitmentsErrors[name] != nil,
                        errors: commitmentsFailureMessages(name))
            }
        }
        let failures = messagesByName.mapValues { $0.joined(separator: "; ") }
        return WorkLoadState(answered: !unanswered,
                             updating: pending && (failures.isEmpty || isRefreshing), failures: failures)
    }

    public func hasCachedRoutines(instance: String?, instances: [String]) -> Bool {
        (instance.map { [$0] } ?? instances).contains {
            !commitmentsAnswered.contains($0) && lastCommitmentsByInstance[$0] != nil
        }
    }

    public func unfiledCount(for instance: String?) -> Int {
        guard let instance else { return unfiledCount }
        return lastWorkByInstance[instance]?.unfiled ?? 0
    }

    private func workFailureMessages(_ name: String) -> [String?] {
        [workErrors[name], lastWorkByInstance[name]?.error]
    }

    private func commitmentsFailureMessages(_ name: String) -> [String?] {
        let page = lastCommitmentsByInstance[name]
        return [commitmentsErrors[name], page?.jobsError, page?.commitmentsError]
    }

    public func sections(instance: String?, query: String, now: Date = Date()) -> WorkSections {
        let waits = lastInstances.flatMap { name in
            (lastWorkByInstance[name]?.waits ?? []).map { WorkWaitItem(instance: name, wait: $0) }
        }
        return WorkPage.sections(
            works: works,
            waiting: waiting,
            waits: waits,
            live: live,
            routines: routines,
            fallbackPromises: fallbackPromises,
            ownPromises: ownPromises,
            upkeep: upkeep,
            upkeepCount: upkeepCount,
            instance: instance,
            query: query,
            now: now
        )
    }

    public func cycle(_ item: WorkLiveItem) -> WorkCycleStatus {
        WorkPage.cycle(item, live: live, works: works)
    }

    /// Other works of the same instance that `key` can merge into.
    public func mergeTargets(for key: WorkKey) -> [WorkEntry] {
        works.filter { $0.instance == key.instance && $0.row.id != key.id }
    }

    /// Refresh waiting items, works, and commitments concurrently across `instances`.
    public func refresh(instances: [String]) async {
        await refresh(instances: instances, manual: false)
    }

    public func refresh(instances: [String], manual: Bool) async {
        guard !Task.isCancelled else { return }
        let orderedInstances = instances.reduce(into: [String]()) { if !$0.contains($1) { $0.append($1) } }
        let removed = Set(lastInstances).subtracting(orderedInstances)
        lastInstances = orderedInstances
        for name in removed {
            workAnswered.remove(name)
            commitmentsAnswered.remove(name)
            fallbackInstances.remove(name)
            lastWorkByInstance[name] = nil
            lastCommitmentsByInstance[name] = nil
            workETags[name] = nil
            commitmentsETags[name] = nil
            workErrors[name] = nil
            commitmentsErrors[name] = nil
            commitmentsFetched[name] = nil
            commitmentsGenerations[name] = nil
        }
        if !removed.isEmpty { rebuildAggregates(instances: orderedInstances) }
        refreshCount += 1
        defer { refreshCount -= 1 }

        if generation == 0 {
            await restoreCached(instances: orderedInstances)
        }
        guard !Task.isCancelled else { return }

        generation += 1
        let requestGen = generation
        let client = client
        let currentWaitingETag = waitingETag
        let currentWorkETags = workETags
        let currentWaitGenerations = waitGenerations
        let waitingGen = waitingGeneration
        let refreshDetailKey = detailKey
        async let detailRefresh: Void = refreshOpenDetail(refreshDetailKey)
        let now = Date()
        let commitmentNames = orderedInstances.filter {
            manual || now.timeIntervalSince(commitmentsFetched[$0] ?? .distantPast) >= 60
        }
        for name in commitmentNames {
            commitmentsGenerations[name] = requestGen
        }

        enum FetchResult: Sendable {
            case waiting(Result<Conditional<WaitingResponse>, APIError>)
            case work(String, Result<Conditional<InstanceWork>, APIError>)
            case commitments(String, Result<Conditional<InstanceCommitments>, APIError>)
        }

        do {
            try await withThrowingTaskGroup(of: FetchResult.self) { group in
                group.addTask {
                    do { return .waiting(.success(try await client.waiting(etag: currentWaitingETag))) }
                    catch {
                        guard let api = APIError.from(error) else { throw CancellationError() }
                        return .waiting(.failure(api))
                    }
                }
                for name in orderedInstances {
                    let etag = currentWorkETags[name]
                    group.addTask {
                        do { return .work(name, .success(try await client.work(name, etag: etag))) }
                        catch {
                            guard let api = APIError.from(error) else { throw CancellationError() }
                            return .work(name, .failure(api))
                        }
                    }
                    guard commitmentNames.contains(name) else { continue }
                    let commitmentsETag = commitmentsETags[name]
                    group.addTask {
                        do { return .commitments(name, .success(try await client.commitments(name, etag: commitmentsETag))) }
                        catch {
                            guard let api = APIError.from(error) else { throw CancellationError() }
                            return .commitments(name, .failure(api))
                        }
                    }
                }
                for try await result in group {
                    guard !Task.isCancelled else { continue }
                    switch result {
                    case .waiting(let result):
                        // A read begun before a mutation finished can contain the removed item.
                        guard generation == requestGen, waitingMutations == 0, waitingGen == waitingGeneration else { continue }
                        switch result {
                        case .success(.value(let response, let tag)):
                            waiting = response.items
                            waitingETag = tag
                            waitingError = nil
                        case .success(.notModified): waitingError = nil
                        case .failure(let error) where error.status == 404:
                            waiting = []
                            waitingETag = nil
                            waitingError = nil
                        case .failure(let error): waitingError = error.message
                        }
                        if waitingError == nil { waitingAnswered = true }
                    case .work(let name, let result):
                        // The work page may still contain a wait whose close overlaps this read.
                        guard generation == requestGen, waitMutations[name, default: 0] == 0,
                              currentWaitGenerations[name] == waitGenerations[name] else { continue }
                        switch result {
                        case .success(.value(let page, let tag)):
                            fallbackInstances.remove(name)
                            lastWorkByInstance[name] = page
                            workETags[name] = tag
                            workErrors[name] = nil
                        case .success(.notModified): workErrors[name] = nil
                        case .failure(let error) where error.status == 404:
                            fallbackInstances.insert(name)
                            lastWorkByInstance[name] = nil
                            workETags[name] = nil
                            workErrors[name] = nil
                        case .failure(let error): workErrors[name] = error.message
                        }
                        if workErrors[name] == nil { workAnswered.insert(name) }
                    case .commitments(let name, let result):
                        guard commitmentsGenerations[name] == requestGen else { continue }
                        // A cancelled read never starts the polling interval.
                        commitmentsFetched[name] = now
                        switch result {
                        case .success(.value(let page, let tag)):
                            lastCommitmentsByInstance[name] = page
                            commitmentsETags[name] = tag
                            commitmentsErrors[name] = nil
                        case .success(.notModified): commitmentsErrors[name] = nil
                        case .failure(let error) where error.status == 404:
                            lastCommitmentsByInstance[name] = nil
                            commitmentsETags[name] = nil
                            commitmentsErrors[name] = nil
                        case .failure(let error): commitmentsErrors[name] = error.message
                        }
                        if commitmentsErrors[name] == nil { commitmentsAnswered.insert(name) }
                    }
                    rebuildAggregates(instances: lastInstances)
                }
            }
        } catch {
            return
        }
        await detailRefresh
    }

    private func refreshOpenDetail(_ key: WorkKey?) async {
        if let key, detailKey == key { await loadDetail(key) }
    }

    public func history(instances: [String]) async throws -> [WorkEntry] {
        struct ReadFailure: LocalizedError {
            let errorDescription: String?
        }
        let client = client
        if !instances.isEmpty, instances.allSatisfy({ fallbackInstances.contains($0) }) {
            throw ReadFailure(errorDescription: String(localized: "This needs a newer SHAFT server."))
        }
        return try await withThrowingTaskGroup(of: [WorkEntry].self) { group in
            for name in instances where !fallbackInstances.contains(name) {
                group.addTask {
                    guard case .value(let page, _) = try await client.work(name, all: true) else { return [] }
                    if page.works.isEmpty && !page.error.isEmpty { throw ReadFailure(errorDescription: page.error) }
                    return page.works.map { WorkEntry(instance: name, row: $0) }
                }
            }
            var entries: [WorkEntry] = []
            for try await rows in group { entries += rows }
            return entries.sorted { lhs, rhs in
                let left = lhs.row.at ?? .distantPast
                let right = rhs.row.at ?? .distantPast
                return left == right ? lhs.id < rhs.id : left > right
            }
        }
    }

    private func restoreCached(instances: [String]) async {
        enum CachedPage: Sendable {
            case waiting(WaitingResponse, String?)
            case work(String, InstanceWork, String?)
            case commitments(String, InstanceCommitments, String?)
        }

        let client = client
        let waitingGen = waitingGeneration
        await withTaskGroup(of: CachedPage?.self) { group in
            group.addTask {
                await client.cachedValue("/app/v1/waiting", as: WaitingResponse.self)
                    .map { .waiting($0.value, $0.etag) }
            }
            for name in instances {
                group.addTask {
                    await client.cachedValue("/app/v1/work/\(name)", as: InstanceWork.self)
                        .map { .work(name, $0.value, $0.etag) }
                }
                group.addTask {
                    await client.cachedValue("/app/v1/commitments/\(name)", as: InstanceCommitments.self)
                        .map { .commitments(name, $0.value, $0.etag) }
                }
            }
            for await page in group {
                guard !Task.isCancelled, generation == 0, let page else { continue }
                switch page {
                case .waiting(let value, let tag):
                    guard waitingGen == 0, waitingGen == waitingGeneration else { continue }
                    waiting = value.items
                    waitingETag = tag
                case .work(let name, let value, let tag):
                    guard lastInstances.contains(name), waitGenerations[name] == nil else { continue }
                    lastWorkByInstance[name] = value
                    workETags[name] = tag
                case .commitments(let name, let value, let tag):
                    guard lastInstances.contains(name) else { continue }
                    lastCommitmentsByInstance[name] = value
                    commitmentsETags[name] = tag
                }
                rebuildAggregates(instances: lastInstances)
            }
        }
    }

    private func rebuildAggregates(instances: [String]) {
        var allWorks: [WorkEntry] = []
        var allLive: [WorkLiveItem] = []
        var allLastCycles: [String: Date] = [:]
        var allRoutines: [WorkJobItem] = []
        var allPromises: [WorkPromiseItem] = []
        var allOwnPromises: [WorkPromiseItem] = []
        var allUpkeep: [WorkUpkeepItem] = []
        var totalUpkeep = 0
        var totalUnfiled = 0

        var nextFailures: [String: String] = [:]
        var nextNotices: [String: [String]] = [:]
        for name in instances {
            let page = lastCommitmentsByInstance[name]
            let errors = (workFailureMessages(name) + commitmentsFailureMessages(name))
                .compactMap { $0 }.filter { !$0.isEmpty }
            if !errors.isEmpty { nextFailures[name] = errors.joined(separator: "; ") }
            if let page {
                var lines = page.jobsOff ? ["Scheduled routines are switched off: none of them runs."] : []
                lines += page.notRun
                lines += page.changing.map { "\($0) is being changed: it runs again once the instance commits it." }
                if !lines.isEmpty { nextNotices[name] = lines }
            }
            if let page = lastWorkByInstance[name], !fallbackInstances.contains(name) {
                allLastCycles[name] = page.lastCycle
                let liveWorkID = page.now?.work
                var matchedLive = false
                for row in page.works {
                    let matchesLive = liveWorkID != nil && row.id == liveWorkID
                    let isLive = matchesLive || row.knownState == .working
                    if matchesLive { matchedLive = true }
                    allWorks.append(WorkEntry(
                        instance: name,
                        row: row,
                        isLive: isLive,
                        liveGoal: matchesLive ? page.now?.goal : nil,
                        liveSince: matchesLive ? page.now?.since : nil,
                        paused: isLive && page.now?.paused == true
                    ))
                }
                if let now = page.now, !matchedLive {
                    allLive.append(WorkLiveItem(instance: name, goal: now.goal, since: now.since, paused: now.paused,
                                                work: now.work))
                }
                totalUpkeep += page.upkeep.count
                totalUnfiled += page.unfiled
                allUpkeep += page.upkeep.rows.map { WorkUpkeepItem(instance: name, at: $0.at, goal: $0.goal) }
            }

            if let commitments = lastCommitmentsByInstance[name] {
                let items = CommitmentsPage.items(instance: name, commitments)
                allRoutines += items.compactMap { item in
                    item.job.map { WorkJobItem(instance: name, job: $0) }
                }
                let promises = items.compactMap { item in
                    item.promise.map { WorkPromiseItem(instance: name, promise: $0) }
                }
                if fallbackInstances.contains(name) {
                    allPromises += promises
                } else {
                    allOwnPromises += promises.filter {
                        $0.promise.madeTo != "operator" && ["open", "overdue"].contains($0.promise.status)
                    }
                }
            }
        }

        allUpkeep.sort { lhs, rhs in
            switch (lhs.at, rhs.at) {
            case let (l?, r?) where l != r: return l > r
            case (_?, nil): return true
            case (nil, _?): return false
            default: return lhs.id < rhs.id
            }
        }

        failures = nextFailures
        notices = nextNotices
        works = allWorks
        live = allLive
        lastCycles = allLastCycles
        routines = allRoutines
        fallbackPromises = allPromises
        ownPromises = allOwnPromises
        upkeep = allUpkeep
        upkeepCount = totalUpkeep
        unfiledCount = totalUnfiled
    }

    // MARK: - Detail & Mutations

    public func clearDetail() {
        detailGeneration += 1
        detailKey = nil
        detailETag = nil
        detail = nil
        detailLoading = false
        detailRead.reset()
    }

    /// Fetch `GET /app/v1/work/<instance>/<id>`. Follows a merged id to the target work returned by the server.
    public func loadDetail(_ key: WorkKey) async {
        detailGeneration += 1
        let requestGen = detailGeneration
        let switched = detailKey != key
        detailKey = key
        if switched {
            detail = nil
            detailETag = nil
            detailRead.reset()
        }
        detailLoading = true
        defer { if detailGeneration == requestGen { detailLoading = false } }

        await client.restoreCached("/app/v1/work/\(key.instance)/\(key.id)", as: WorkDetail.self,
                                   if: { detailGeneration == requestGen && detail == nil }) { value, tag in
            guard value.id == key.id else { return }
            detail = value
            detailETag = tag
        }

        guard !Task.isCancelled, detailGeneration == requestGen else { return }
        do {
            let response = try await client.workDetail(key.instance, id: key.id, etag: detailETag)
            guard !Task.isCancelled, detailGeneration == requestGen else { return }
            if case .value(let loadedDetail, let tag) = response {
                detailETag = tag
                detail = loadedDetail
                if !loadedDetail.id.isEmpty, loadedDetail.id != key.id {
                    detailKey = WorkKey(instance: key.instance, id: loadedDetail.id)
                }
            }
            detailRead.succeed()
        } catch {
            guard !Task.isCancelled, detailGeneration == requestGen else { return }
            detailRead.fail(error)
        }
    }

    /// A detail view reports the timestamp it displayed, which can be older than the list.
    @discardableResult
    public func markDetailSeen(_ key: WorkKey, at: Date) async -> Bool {
        guard !Task.isCancelled, detailKey == key else { return false }
        return await markSeen(key, at: at)
    }

    /// Mark a single work seen (`POST /app/v1/work/<instance>/<id>` `{action: "seen", at}`).
    @discardableResult
    public func markSeen(_ key: WorkKey, at: Date? = nil, now: Date = Date()) async -> Bool {
        let matched = works.first { $0.key == key }
        let stamp = at ?? matched?.row.at ?? now
        if matched?.row.at.map({ $0 <= stamp }) ?? true { setChanged(false, for: key) }
        workETags[key.instance] = nil
        generation += 1
        do {
            _ = try await client.workAction(key.instance, id: key.id, .seen(at: stamp))
            await refreshOpenDetail(key)
            return true
        } catch {
            actionError = APIError.from(error)?.message ?? error.localizedDescription
            await refresh(instances: lastInstances)
            return false
        }
    }

    /// Mark every currently changed work seen (`POST /app/v1/work/<instance>` `{action: "seen_all", at}`).
    @discardableResult
    public func markAllSeen(instance: String? = nil, now: Date = Date()) async -> Bool {
        await markAllSeen(instance: instance, query: "", now: now)
    }

    @discardableResult
    public func markAllSeen(instance: String?, query: String, now: Date = Date()) async -> Bool {
        let targets = sections(instance: instance, query: query, now: now).changedWorks
        if !query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            var ok = true
            for entry in targets {
                if !(await markSeen(entry.key, at: entry.row.at, now: now)) { ok = false }
            }
            return ok
        }
        guard !targets.isEmpty else { return true }
        let grouped = Dictionary(grouping: targets, by: \.instance)
        for entry in targets {
            setChanged(false, for: entry.key)
        }
        for name in grouped.keys {
            workETags[name] = nil
        }
        generation += 1
        var failed: [String] = []
        for (name, rows) in grouped.sorted(by: { $0.key < $1.key }) {
            let latest = rows.compactMap(\.row.at).max() ?? now
            do {
                _ = try await client.markAllWorkSeen(name, at: latest)
            } catch {
                failed.append(APIError.from(error)?.message ?? error.localizedDescription)
            }
        }
        if !failed.isEmpty {
            actionError = failed.joined(separator: "; ")
            await refresh(instances: lastInstances)
            return false
        }
        await refreshOpenDetail(detailKey)
        return true
    }

    /// Merge `key` into `targetID` (`POST /app/v1/work/<instance>/<id>` `{action: "merge", into}`).
    /// Returns the target `WorkKey` on success, or nil on refusal (e.g. 409).
    @discardableResult
    public func merge(_ key: WorkKey, into targetID: String) async -> WorkKey? {
        do {
            let reply = try await client.workAction(key.instance, id: key.id, .merge(into: targetID))
            let resolvedID = reply.mergedInto ?? targetID
            let destination = WorkKey(instance: key.instance, id: resolvedID)
            generation += 1
            if var page = lastWorkByInstance[key.instance] {
                page.works.removeAll { $0.id == key.id }
                lastWorkByInstance[key.instance] = page
            }
            workETags[key.instance] = nil
            rebuildAggregates(instances: lastInstances)
            actionError = nil
            if detailKey == key { await loadDetail(destination) }
            await refresh(instances: lastInstances)
            return destination
        } catch {
            actionError = APIError.from(error)?.message ?? error.localizedDescription
            return nil
        }
    }

    /// Stop following `key` (`POST /app/v1/work/<instance>/<id>` `{action: "stop"}`).
    /// Hides the work from the list without stopping the instance.
    @discardableResult
    public func stop(_ key: WorkKey) async -> Bool {
        do {
            _ = try await client.workAction(key.instance, id: key.id, .stop)
            generation += 1
            if var page = lastWorkByInstance[key.instance] {
                page.works.removeAll { $0.id == key.id }
                lastWorkByInstance[key.instance] = page
            }
            workETags[key.instance] = nil
            rebuildAggregates(instances: lastInstances)
            if detailKey == key { clearDetail() }
            actionError = nil
            await refresh(instances: lastInstances)
            return true
        } catch {
            actionError = APIError.from(error)?.message ?? error.localizedDescription
            return false
        }
    }

    /// Follow a previously stopped work again (`POST /app/v1/work/<instance>/<id>` `{action: "follow"}`).
    @discardableResult
    public func follow(_ key: WorkKey) async -> Bool {
        do {
            _ = try await client.workAction(key.instance, id: key.id, .follow)
            workETags[key.instance] = nil
            actionError = nil
            await refresh(instances: lastInstances)
            return true
        } catch {
            actionError = APIError.from(error)?.message ?? error.localizedDescription
            return false
        }
    }

    /// Close `key` (`POST /app/v1/work/<instance>/<id>` `{action: "done"}`).
    @discardableResult
    public func done(_ key: WorkKey) async -> Bool {
        do {
            _ = try await client.workAction(key.instance, id: key.id, .done)
            generation += 1
            if var page = lastWorkByInstance[key.instance] {
                page.works.removeAll { $0.id == key.id }
                lastWorkByInstance[key.instance] = page
            }
            workETags[key.instance] = nil
            rebuildAggregates(instances: lastInstances)
            if detailKey == key { clearDetail() }
            actionError = nil
            await refresh(instances: lastInstances)
            return true
        } catch {
            actionError = APIError.from(error)?.message ?? error.localizedDescription
            return false
        }
    }

    /// Reopen a previously closed work (`POST /app/v1/work/<instance>/<id>` `{action: "reopen"}`).
    @discardableResult
    public func reopen(_ key: WorkKey) async -> Bool {
        do {
            _ = try await client.workAction(key.instance, id: key.id, .reopen)
            generation += 1
            workETags[key.instance] = nil
            if detailKey == key { detailETag = nil }
            actionError = nil
            await refresh(instances: lastInstances)
            return true
        } catch {
            actionError = APIError.from(error)?.message ?? error.localizedDescription
            return false
        }
    }

    // MARK: - Waiting Actions

    @discardableResult
    public func closeWait(_ key: WorkKey) async -> Bool {
        let name = key.instance
        guard let wait = lastWorkByInstance[name]?.waits.first(where: { $0.id == key.id }) else { return false }
        lastWorkByInstance[name]?.waits.removeAll { $0.id == key.id }
        waitMutations[name, default: 0] += 1
        waitGenerations[name, default: 0] += 1
        workETags[name] = nil

        var failure: String?
        do {
            _ = try await client.closeWait(name, id: key.id)
        } catch {
            let api = APIError.from(error)
            if api?.status != 404 && api?.status != 409 {
                failure = api?.message ?? error.localizedDescription
                lastWorkByInstance[name]?.waits.append(wait)
                actionError = failure
            }
        }
        waitMutations[name, default: 0] -= 1
        waitGenerations[name, default: 0] += 1
        workETags[name] = nil
        if failure == nil { await refresh(instances: lastInstances) }
        return failure == nil
    }

    @discardableResult
    public func ignoreWaiting(_ request: WaitingIgnoreRequest) async -> Bool {
        if let keys = request.questions {
            waiting.removeAll { $0.knownKind == .question && keys.contains($0.itemID) }
        }
        if let days = request.olderThanDays {
            let cutoff = Date().addingTimeInterval(-Double(days) * 86_400)
            waiting.removeAll { $0.knownKind == .question && (days == 0 || ($0.at.map { $0 <= cutoff } ?? false)) }
        }
        if let ids = request.items {
            let drop = Set(ids)
            waiting.removeAll { drop.contains($0.id) }
        }
        waitingMutations += 1
        waitingGeneration += 1
        waitingETag = nil
        do {
            _ = try await client.ignoreWaiting(request)
            waitingMutations -= 1
            waitingGeneration += 1
            waitingETag = nil
            await refresh(instances: lastInstances)
            return true
        } catch {
            waitingMutations -= 1
            waitingGeneration += 1
            waitingETag = nil
            actionError = APIError.from(error)?.message ?? error.localizedDescription
            await refresh(instances: lastInstances)
            return false
        }
    }

    private func setChanged(_ value: Bool, for key: WorkKey) {
        if var page = lastWorkByInstance[key.instance],
           let index = page.works.firstIndex(where: { $0.id == key.id }) {
            page.works[index].changed = value
            lastWorkByInstance[key.instance] = page
        }
        if let index = works.firstIndex(where: { $0.key == key }) {
            works[index].row.changed = value
        }
    }
}
