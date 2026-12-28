import Foundation

/// What a thread is about, as the server says (`kind`): a calendar event's thread, a reminder's thread, or a topic the
/// operator or the instance opened. A server before `kind` is read from the row itself: an event makes a meeting, a
/// "⏰" title a reminder.
public enum ThreadKind: String, Codable, Sendable, CaseIterable {
    case topic, meeting, reminder

    public static func of(kind: String?, event: Bool, title: String) -> ThreadKind {
        if let kind, let known = ThreadKind(rawValue: kind) { return known }
        if event { return .meeting }
        return title.hasPrefix("⏰") ? .reminder : .topic
    }
}

/// A group the operator named. One thread is in at most one; the id is the server's, and a group made again with the
/// same name is a new id (nothing is restored).
public struct CustomThreadGroup: Codable, Sendable, Hashable, Identifiable {
    public var id: String
    public var name: String
    public var context: GroupContextSummary?
    /// Whether this server supports group context, even when the group has none yet.
    public var takesContext: Bool

    public init(id: String, name: String) {
        self.id = id
        self.name = name
        context = nil
        takesContext = false
    }

    private enum CodingKeys: String, CodingKey { case id, name, context }

    public init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        id = try container.decode(String.self, forKey: .id)
        name = try container.decode(String.self, forKey: .name)
        context = try container.decodeIfPresent(GroupContextSummary.self, forKey: .context)
        takesContext = container.contains(.context)
    }

    public func encode(to encoder: any Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(id, forKey: .id)
        try container.encode(name, forKey: .name)
        if takesContext { try container.encode(context, forKey: .context) }
    }
}

/// The groups an instance's open threads are shown in, top to bottom (2026-12-15: about thirty threads of three kinds
/// were one list; the operator asked for it to be manageable). A custom group sits after Pinned and before Topics.
/// Its `id` is the key folding is stored under, on this device only: the automatic groups keep the ids they had
/// before custom groups (`pinned`, `topics`, …), and a custom group uses its own id.
public enum ThreadGroup: Sendable, Hashable, Identifiable {
    case pinned
    case custom(CustomThreadGroup)
    /// `other`: the threads of the sections this device does without (`ThreadGroups.init`'s `hidden`), in one list.
    case topics, meetings, reminders, other, older, latest

    public var id: String {
        switch self {
        case .pinned: "pinned"
        case .custom(let group): group.id
        case .topics: "topics"
        case .meetings: "meetings"
        case .reminders: "reminders"
        case .other: "other"
        case .older: "older"
        case .latest: "latest"
        }
    }

    /// Folded until the operator opens it: only Older. A custom group starts open, like every automatic one but Older.
    public var foldedByDefault: Bool { self == .older }

    /// The operator's group, when this is one of theirs.
    public var custom: CustomThreadGroup? {
        if case .custom(let group) = self { return group }
        return nil
    }
}

/// An instance's open threads sorted into their groups, each in the server's order (pins, upcoming events by start,
/// the rest by last update or the operator's hand order). A thread the server lists is never dropped: a `groupID`
/// that names no group here counts as none.
public struct ThreadGroups: Equatable, Sendable {
    /// A topic quiet for this long goes to Older (unless it is unread, replying or failed).
    public static let olderAfter: TimeInterval = 14 * 24 * 3600

    public struct Section: Equatable, Sendable, Identifiable {
        public var group: ThreadGroup
        public var threads: [ThreadRow]
        /// The folding key: an automatic group's fixed id, or the custom group's own.
        public var id: String { group.id }
        public var unread: Bool { threads.contains { $0.unread } }
        /// Threads here with unread messages (the number beside a group; hidden at 0), not the messages themselves.
        public var unreadCount: Int { threads.filter(\.unread).count }
    }

    public var sections: [Section]
    /// Every movable thread in the server's one order, which a move is a place in.
    private let movable: [String]

    /// `hidden`: the kinds whose section is off: their threads are in Other, or only in their custom group.
    public init(_ threads: [ThreadRow], groups: [CustomThreadGroup] = [], hidden: Set<ThreadKind> = [],
                now: Date = Date()) {
        movable = threads.filter { $0.movable == true }.map(\.id)
        let known = Dictionary(groups.map { ($0.id, $0) }, uniquingKeysWith: { first, _ in first })
        var pinned: [ThreadRow] = []
        var meetings: [ThreadRow] = []
        var reminders: [ThreadRow] = []
        var topics: [ThreadRow] = []
        var other: [ThreadRow] = []
        var older: [ThreadRow] = []
        var byGroup: [String: [ThreadRow]] = [:]
        for thread in threads {
            // A group id the list does not have is none: the thread stays in its automatic section.
            let group = thread.groupID.flatMap { known[$0] }
            if let group { byGroup[group.id, default: []].append(thread) }
            if thread.isPinned {
                pinned.append(thread)                 // and, when grouped, in that group too; not in Topics or Meetings
                continue
            }
            let off = hidden.contains(thread.kind)
            // A topic in a group is listed there only; a meeting or a reminder also in its own section, while that shows.
            if group != nil, off || thread.kind == .topic { continue }
            switch thread.kind {
            case .meeting where !off: meetings.append(thread)
            case .reminder where !off: reminders.append(thread)
            case .meeting, .reminder: other.append(thread)
            case .topic:
                let moved = thread.updated ?? thread.last ?? thread.created
                let busy = thread.unread || thread.replying || thread.failed == true
                if !busy && now.timeIntervalSince(moved) > Self.olderAfter { older.append(thread) }
                else if off { other.append(thread) } else { topics.append(thread) }
            }
        }
        var built: [Section] = []
        if !pinned.isEmpty { built.append(Section(group: .pinned, threads: pinned)) }
        for group in groups {                          // empty ones too, in the server's order
            built.append(Section(group: .custom(group), threads: byGroup[group.id] ?? []))
        }
        if !topics.isEmpty { built.append(Section(group: .topics, threads: topics)) }
        if !meetings.isEmpty { built.append(Section(group: .meetings, threads: meetings)) }
        if !reminders.isEmpty { built.append(Section(group: .reminders, threads: reminders)) }
        if !other.isEmpty { built.append(Section(group: .other, threads: other)) }
        if !older.isEmpty { built.append(Section(group: .older, threads: older)) }
        sections = built
    }

    /// `groups` nil (a server before them) is no custom group: the list is as it was.
    public init(_ answer: ThreadsResponse, hidden: Set<ThreadKind> = [], now: Date = Date()) {
        self.init(answer.threads, groups: answer.groups ?? [], hidden: hidden, now: now)
    }

    /// One list: pins in the server's order, then every other thread by last update. Swift's sort preserves ties.
    public static func latest(_ answer: ThreadsResponse) -> ThreadGroups {
        let pinned = answer.threads.filter(\.isPinned)
        let others = answer.threads.filter { !$0.isPinned }.sorted {
            ($0.updated ?? $0.last ?? $0.created) > ($1.updated ?? $1.last ?? $1.created)
        }
        let rows = pinned + others
        return ThreadGroups(sections: rows.isEmpty ? [] : [Section(group: .latest, threads: rows)], movable: [])
    }

    private init(sections: [Section], movable: [String]) {
        self.sections = sections
        self.movable = movable
    }

    /// Leave a thread out of the sections while it has a row of its own above them.
    public func excluding(_ id: String?) -> ThreadGroups {
        guard let id else { return self }
        return excluding([id])
    }

    public func excluding(_ ids: Set<String>) -> ThreadGroups {
        guard !ids.isEmpty else { return self }
        let visible = sections.compactMap { section -> Section? in
            let rows = section.threads.filter { !ids.contains($0.id) }
            guard !rows.isEmpty || section.group.custom != nil else { return nil }
            return Section(group: section.group, threads: rows)
        }
        // A hidden movable row can still anchor a move in the server's order.
        return ThreadGroups(sections: visible, movable: movable)
    }

    /// Hide empty Co-work threads and any thread that has today's dedicated row.
    public func excludingCowork(in list: ThreadsResponse, today: CoworkToday?) -> ThreadGroups {
        var ids = Set(list.threads.filter(\.isEmptyCowork).map(\.id))
        if let thread = today?.thread(in: list) { ids.insert(thread.id) }
        return excluding(ids)
    }

    /// Group headers are worth their room when the threads fall in more than one section, or when the operator has a
    /// group of their own (its name is the header, even while it is the only section).
    public var showsHeaders: Bool { sections.count > 1 || sections.contains { $0.group.custom != nil } }

    /// The one section whose row carries the selection: the thread's custom group, else Pinned, else its automatic
    /// section. The same thread can be listed twice (a pinned topic in a group, a meeting in a group); a list has one
    /// selectable row per id, and that row is this one.
    public func home(of id: String) -> ThreadGroup? {
        if let custom = sections.first(where: { $0.group.custom != nil && $0.threads.contains { $0.id == id } }) {
            return custom.group
        }
        return sections.first { $0.threads.contains { $0.id == id } }?.group
    }

    /// The same as `home(of:)`, kept for callers that already ask for the section.
    public func section(of id: String) -> ThreadGroup? { home(of: id) }

    /// Move to Top / Up / Down within one group (only movable rows count): the server places it right below `after`
    /// (nil: on top of that group's movable threads). `group` nil is the thread's home.
    public func move(_ id: String, by offset: Int?, in group: ThreadGroup? = nil) -> ThreadsResponse.Move? {
        let group = group ?? home(of: id)
        guard let group, group != .latest, let section = sections.first(where: { $0.group == group }) else { return nil }
        let ids = section.threads.filter { $0.movable == true }.map(\.id)
        guard let index = ids.firstIndex(of: id) else { return nil }
        let target = offset.map { index + $0 } ?? 0
        guard ids.indices.contains(target), target != index else { return nil }
        let remaining = ids.filter { $0 != id }
        return .init(id: id, after: target == 0 ? above(remaining[0], moving: id) : remaining[target - 1])
    }

    /// A drag within one group's rows (a List's onMove indices over `group`'s threads): the movable row it then sits
    /// right below, or none (on top of the movable ones).
    public func drop(in group: ThreadGroup, from source: Int, to destination: Int) -> ThreadsResponse.Move? {
        guard group != .latest, var rows = sections.first(where: { $0.group == group })?.threads, rows.indices.contains(source),
              rows[source].movable == true else { return nil }
        let row = rows.remove(at: source)
        let target = min(max(0, destination > source ? destination - 1 : destination), rows.count)
        guard target != source else { return nil }
        if let last = rows[..<target].last(where: { $0.movable == true }) { return .init(id: row.id, after: last.id) }
        guard let first = rows.first(where: { $0.movable == true }) else { return nil }
        return .init(id: row.id, after: above(first.id, moving: row.id))
    }

    /// What a thread taken to the top of its section sits right below in the one order: what is above the section's
    /// first thread, so the threads of the other sections keep their places.
    private func above(_ first: String, moving id: String) -> String? {
        let others = movable.filter { $0 != id }
        return others.firstIndex(of: first).flatMap { $0 > 0 ? others[$0 - 1] : nil }
    }
}

/// Today's Co-work thread per instance, using the device's Gregorian day.
public struct CoworkToday {
    private let day: String?

    public init(enabled: Bool, now: Date = Date(), calendar: Calendar? = nil) {
        guard enabled else {
            day = nil
            return
        }
        var local = Calendar(identifier: .gregorian)
        local.timeZone = calendar?.timeZone ?? .autoupdatingCurrent
        let date = local.dateComponents([.year, .month, .day], from: now)
        if let year = date.year, let month = date.month, let day = date.day {
            self.day = String(format: "%04d-%02d-%02d", year, month, day)
        } else {
            day = nil
        }
    }

    public func thread(in list: ThreadsResponse) -> ThreadRow? {
        guard let day else { return nil }
        return list.threads.first { $0.cowork == day }
    }

    public func rows(in instances: [String], threads: (String) -> ThreadsResponse?) -> [(instance: String, thread: ThreadRow)] {
        guard day != nil else { return [] }
        return instances.compactMap { name in
            threads(name).flatMap { thread(in: $0) }.map { (name, $0) }
        }
    }

    public func starter(in instances: [String], preferred: String? = nil,
                        threads: (String) -> ThreadsResponse?) -> String? {
        guard day != nil, rows(in: instances, threads: threads).isEmpty else { return nil }
        var starter: String?
        var latest = ""
        for name in instances {
            guard let list = threads(name) else { continue }
            if name == preferred { return name }
            let day = list.threads.compactMap(\.cowork).max() ?? ""
            if starter == nil || day > latest {
                starter = name
                latest = day
            }
        }
        return starter
    }
}

/// Search over thread titles and last lines: every word must appear, case and accents ignored.
public enum ThreadSearch {
    public static func words(_ query: String) -> [String] {
        query.split(whereSeparator: \.isWhitespace).map { fold(String($0)) }
    }

    public static func matches(_ query: String, _ fields: String...) -> Bool {
        let words = words(query)
        guard !words.isEmpty else { return true }
        let text = fold(fields.joined(separator: " "))
        return words.allSatisfy { text.contains($0) }
    }

    static func fold(_ text: String) -> String {
        text.folding(options: [.caseInsensitive, .diacriticInsensitive, .widthInsensitive], locale: nil)
    }
}
