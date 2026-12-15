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

/// The groups an instance's open threads are shown in, top to bottom (2026-12-15: about thirty threads of three kinds
/// were one list; the operator asked for it to be manageable).
public enum ThreadGroup: String, Codable, Sendable, CaseIterable, Identifiable {
    case pinned, topics, meetings, reminders, older

    public var id: String { rawValue }

    /// Folded until the operator opens it: only Older.
    public var foldedByDefault: Bool { self == .older }
}

/// An instance's open threads sorted into their groups, each in the server's order (pins, upcoming events by start,
/// the rest by last update or the operator's hand order).
public struct ThreadGroups: Equatable, Sendable {
    /// A topic quiet for this long goes to Older (unless it is unread, replying or failed).
    public static let olderAfter: TimeInterval = 14 * 24 * 3600

    public struct Section: Equatable, Sendable, Identifiable {
        public var group: ThreadGroup
        public var threads: [ThreadRow]
        public var id: String { group.rawValue }
        public var unread: Bool { threads.contains { $0.unread } }
    }

    public var sections: [Section]

    public init(_ threads: [ThreadRow], now: Date = Date()) {
        var rows: [ThreadGroup: [ThreadRow]] = [:]
        for thread in threads { rows[Self.group(of: thread, now: now), default: []].append(thread) }
        sections = ThreadGroup.allCases.compactMap { group in
            rows[group].map { Section(group: group, threads: $0) }
        }
    }

    /// Group headers are worth their room only when the threads fall in more than one group.
    public var showsHeaders: Bool { sections.count > 1 }

    public static func group(of thread: ThreadRow, now: Date = Date()) -> ThreadGroup {
        if thread.isPinned { return .pinned }
        switch thread.kind {
        case .meeting: return .meetings
        case .reminder: return .reminders
        case .topic:
            let moved = thread.updated ?? thread.last ?? thread.created
            let busy = thread.unread || thread.replying || thread.failed == true
            return !busy && now.timeIntervalSince(moved) > olderAfter ? .older : .topics
        }
    }

    public func section(of id: String) -> ThreadGroup? {
        sections.first { $0.threads.contains { $0.id == id } }?.group
    }

    /// Move to Top / Up / Down within the thread's own group (only movable rows count): the server places it right
    /// below `after`, a movable thread (nil: on top of all movable ones).
    public func move(_ id: String, by offset: Int?) -> ThreadsResponse.Move? {
        guard let section = sections.first(where: { $0.threads.contains { $0.id == id } }) else { return nil }
        let ids = section.threads.filter { $0.movable == true }.map(\.id)
        guard let index = ids.firstIndex(of: id) else { return nil }
        let target = offset.map { index + $0 } ?? 0
        guard ids.indices.contains(target), target != index else { return nil }
        let remaining = ids.filter { $0 != id }
        return .init(id: id, after: target == 0 ? nil : remaining[target - 1])
    }

    /// A drag within one group's rows (a List's onMove indices over `group`'s threads): the movable row it then sits
    /// right below, or none (on top of the movable ones).
    public func drop(in group: ThreadGroup, from source: Int, to destination: Int) -> ThreadsResponse.Move? {
        guard var rows = sections.first(where: { $0.group == group })?.threads, rows.indices.contains(source),
              rows[source].movable == true else { return nil }
        let row = rows.remove(at: source)
        let target = min(max(0, destination > source ? destination - 1 : destination), rows.count)
        guard target != source else { return nil }
        let above = rows[..<target].last { $0.movable == true }
        return .init(id: row.id, after: above?.id)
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
