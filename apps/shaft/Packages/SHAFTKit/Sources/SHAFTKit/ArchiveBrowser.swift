import Foundation

public struct ArchiveBrowser: Sendable {
    public enum Topic: Sendable, Hashable {
        case named(String), other
        /// Not looked at yet: it has no topic because nobody has read it, not because none fits. Until then it is found by
        /// its first folder, "" for none.
        case folder(String)
    }

    public struct TopicCount: Sendable, Identifiable {
        public let id: Topic
        public let name: String?
        public let count: Int
    }

    public struct Group<Key: Hashable & Sendable>: Sendable, Identifiable {
        public let id: Key
        public let documents: [ArchivedDocument]
    }

    public struct Search: Sendable {
        public let documents: [ArchivedDocument]
        public let working: [ArchivedDocument]
        public let passages: [String: [ArchiveFind.Passage]]
    }

    public struct Filters: Sendable, Equatable {
        public enum Period: Sendable, Hashable {
            case week, month, year, chosen(ArchivePeriod)
        }

        public var topic: Topic?
        public var instance: String?
        public var period: Period?
        public var labels = ArchiveFilters()

        public init() {}
    }

    public let documents: [ArchivedDocument]
    public let titles: [String: String]
    public let recent: [ArchivedDocument]
    public let topics: [TopicCount]
    public let topicNames: [String]
    public let other: [ArchivedDocument]
    /// Where the documents still to be sorted are: one leaves as its document gets its topic.
    public let folders: [TopicCount]
    public let working: [Group<String>]
    public let workingCount: Int
    public let waiting: Int
    public let trash: [ArchivedDocument]
    public let sections: [DocumentArchive.Group]
    public let sectionsByID: [String: DocumentArchive.Section]
    public let instances: [String]
    public let labels: [ArchiveLabelKind: [String]]
    private let workingDocuments: [ArchivedDocument]
    private let byTopic: [Topic: [ArchivedDocument]]
    private let tags: [Topic: [String]]

    public init(_ archive: DocumentArchive) {
        let newest = archive.documents.sorted { lhs, rhs in
            lhs.at == rhs.at ? lhs.id < rhs.id : lhs.at > rhs.at
        }
        let live = newest.filter { $0.trashed == nil }
        let documents = live.filter { !$0.working }
        self.documents = documents
        titles = Dictionary(newest.map { ($0.id, $0.shownTitle) }, uniquingKeysWith: { first, _ in first })
        recent = Array(documents.prefix(6))
        let working = live.filter(\.working)
        workingDocuments = working
        workingCount = working.count
        self.working = Dictionary(grouping: working, by: \.instance).map { Group(id: $0.key, documents: $0.value) }
            .sorted { $0.id.localizedStandardCompare($1.id) == .orderedAscending }
        waiting = documents.count { !$0.sorted }
        let grouped = Dictionary(grouping: documents, by: Self.topic)
        byTopic = grouped
        tags = grouped.mapValues { Self.rankedNames(.tag, in: $0).prefix(8).map { $0.name } }
        other = grouped[.other] ?? []
        topics = grouped.compactMap { key, docs in
            guard case .named = key else { return nil }
            return TopicCount(id: key, name: docs.first?.topic, count: docs.count)
        }.sorted {
            if $0.count != $1.count { return $0.count > $1.count }
            return ($0.name ?? "").localizedStandardCompare($1.name ?? "") == .orderedAscending
        }
        folders = grouped.compactMap { key, docs in
            guard case .folder(let folder) = key else { return nil }
            return TopicCount(id: key, name: folder.isEmpty ? nil : docs.first.map { Self.readable(Self.folder($0)) }, count: docs.count)
        }.sorted {
            guard let lhs = $0.name, let rhs = $1.name else { return $0.name != nil }
            return lhs.localizedStandardCompare(rhs) == .orderedAscending
        }
        topicNames = Self.names(.topic, in: live)
        sectionsByID = Dictionary(archive.sections.map { ($0.id, $0) }, uniquingKeysWith: { first, _ in first })
        let partition = archive.grouped(newest)
        trash = partition.trash
        let populated = Set(partition.sections.map(\.id))
        sections = partition.sections + (archive.canShare == true ? archive.sections.compactMap { section in
            guard !populated.contains(section.id) else { return nil }
            return DocumentArchive.Group(section: section.id, title: section.title, documents: [])
        } : [])
        instances = Set(documents.map(\.instance)).sorted { $0.localizedStandardCompare($1) == .orderedAscending }
        labels = Dictionary(uniqueKeysWithValues: [ArchiveLabelKind.collection, .tag, .person].map {
            ($0, Self.names($0, in: documents))
        })
    }

    public static func topic(_ doc: ArchivedDocument) -> Topic {
        guard let name = doc.topic else {
            return doc.sorted ? .other : .folder(folder(doc).folding(options: .caseInsensitive, locale: nil))
        }
        return .named(name.folding(options: .caseInsensitive, locale: nil))
    }

    private static func folder(_ doc: ArchivedDocument) -> String {
        doc.path.firstIndex(of: "/").map { String(doc.path[..<$0]) } ?? ""
    }

    /// A folder's name as words, as the server makes a file's.
    private static func readable(_ name: String) -> String {
        let words = name.split { $0 == "-" || $0 == "_" || $0.isWhitespace }.joined(separator: " ")
        return words.isEmpty ? name : words.prefix(1).uppercased() + words.dropFirst()
    }

    public func documents(in topic: Topic) -> [ArchivedDocument] { byTopic[topic] ?? [] }

    public func tags(in topic: Topic) -> [String] { tags[topic] ?? [] }

    public func filtered(_ filters: Filters, now: Date, calendar: Calendar) -> [ArchivedDocument] {
        let interval: DateInterval?
        var labels = filters.labels
        switch filters.period {
        case .week: interval = calendar.dateInterval(of: .weekOfYear, for: now)
        case .month: interval = calendar.dateInterval(of: .month, for: now)
        case .year: interval = calendar.dateInterval(of: .year, for: now)
        case .chosen(let period):
            interval = nil
            labels.period = period
        case nil: interval = nil
        }
        return documents.filter { doc in
            (filters.topic == nil || filters.topic == Self.topic(doc))
                && (filters.instance == nil || filters.instance == doc.instance)
                && labels.includes(doc)
                && (interval.map { $0.start <= doc.at && doc.at < $0.end } ?? true)
        }
    }

    public func months(in topic: Topic, tag: String?, calendar: Calendar) -> [Group<Date>] {
        let filters = ArchiveFilters(tag: tag)
        return Self.months(documents(in: topic).filter(filters.includes), calendar: calendar)
    }

    public static func months(_ documents: [ArchivedDocument], calendar: Calendar) -> [Group<Date>] {
        let groups = Dictionary(grouping: documents) { calendar.dateInterval(of: .month, for: $0.at)?.start ?? $0.at }
        return groups.map { Group(id: $0.key, documents: $0.value.sorted {
            $0.at == $1.at ? $0.id < $1.id : $0.at > $1.at
        }) }.sorted { $0.id > $1.id }
    }

    public func search(_ query: String, text: ArchiveFind?) -> Search {
        let term = query.trimmingCharacters(in: .whitespacesAndNewlines)
        let passages = Dictionary(text?.results.map { ($0.id, $0.passages) } ?? [],
                                  uniquingKeysWith: { first, _ in first })
        func matches(_ doc: ArchivedDocument) -> Bool {
            doc.matchesArchiveQuery(term) || doc.title.localizedStandardContains(term)
                || doc.about?.localizedStandardContains(term) == true
                || passages[doc.id] != nil
        }
        guard !term.isEmpty else { return Search(documents: [], working: [], passages: [:]) }
        return Search(documents: documents.filter(matches), working: workingDocuments.filter(matches), passages: passages)
    }

    public static func linkCandidates(_ documents: [ArchivedDocument], excluding source: String) -> [ArchivedDocument] {
        documents.filter { $0.trashed == nil && $0.id != source }
            .sorted { $0.shownTitle.localizedStandardCompare($1.shownTitle) == .orderedAscending }
    }

    public static func matchingLinks(_ documents: [ArchivedDocument], query: String) -> [ArchivedDocument] {
        documents.filter { $0.matchesArchiveQuery(query) || $0.about?.localizedStandardContains(query) == true }
    }

    public static func names(_ kind: ArchiveLabelKind, in documents: [ArchivedDocument]) -> [String] {
        rankedNames(kind, in: documents).map { $0.name }.sorted { $0.localizedStandardCompare($1) == .orderedAscending }
    }

    private static func rankedNames(_ kind: ArchiveLabelKind, in documents: [ArchivedDocument]) -> [(name: String, count: Int)] {
        let names = documents.flatMap(\.labels).filter { $0.knownKind == kind }.map(\.name)
        return Dictionary(grouping: names, by: { $0.folding(options: .caseInsensitive, locale: nil) })
            .values.compactMap { names in names.first.map { ($0, names.count) } }
            .sorted { lhs, rhs in
                lhs.1 == rhs.1 ? lhs.0.localizedStandardCompare(rhs.0) == .orderedAscending : lhs.1 > rhs.1
            }
    }
}
