import Foundation

/// Archive membership for one instance's Documents listing (§10.1).
public struct DocumentArchiveMembership: Codable, Sendable, Equatable {
    public var docs: [String: String]
    public var folders: [String]
    public var readers: [ArchiveReader]?
    public var byItself: Bool?
    public var leftOut: [ArchiveIntake.Rule]?

    public enum Standing: Sendable, Equatable {
        case inArchive, entersByItself, documentLeftOut, folderLeftOut, notKept
    }

    public func standing(of path: String) -> Standing {
        if docs[path] != nil { return .inArchive }
        if leftOut?.contains(where: { $0.kind == .document && $0.path == path }) == true {
            return .documentLeftOut
        }
        if let kept = folderRule(parent(of: path)) {
            return kept ? .entersByItself : .folderLeftOut
        }
        return byItself == true ? .entersByItself : .notKept
    }

    public func folderEnters(_ path: String) -> Bool {
        folderRule(path) ?? (byItself == true)
    }

    private func folderRule(_ path: String) -> Bool? {
        var folder = path
        while true {
            if leftOut?.contains(where: { $0.kind == .folder && $0.path == folder }) == true { return false }
            if folders.contains(folder) { return true }
            if folder.isEmpty { return nil }
            folder = parent(of: folder)
        }
    }

    private func parent(of path: String) -> String {
        path.lastIndex(of: "/").map { String(path[..<$0]) } ?? ""
    }
}

public struct ArchiveIntake: Decodable, Sendable, Equatable {
    public enum Kind: String, Codable, Sendable {
        case folder, document
    }

    public struct Rule: Codable, Sendable, Equatable, Hashable {
        public var kind: Kind
        public var path: String
    }

    public struct Entry: Decodable, Sendable, Equatable, Identifiable {
        public enum Reason: String, Decodable, Sendable {
            case leftOut = "left_out"
            case deleted, trash, big, name, failed, doubt, moved, unknown

            public init(from decoder: Decoder) throws {
                let value = try decoder.singleValueContainer().decode(String.self)
                self = Self(rawValue: value) ?? .unknown
            }
        }

        public var id: String { path }
        public var path: String
        public var title: String
        public var why: Reason
        public var text: String?
        /// Of a doubt: why the document it may be stays out, or that it was moved.
        public var of: Reason?
    }

    public struct Instance: Decodable, Sendable, Equatable, Identifiable {
        public var id: String { instance }
        public var instance: String
        public var documents: Int
        public var archived: Int
        public var waiting: Int
        public var enters: Bool
        public var out: [Entry]
        public var leftOut: [Rule]
    }

    public struct Sorting: Decodable, Sendable, Equatable {
        public struct Held: Decodable, Sendable, Equatable, Identifiable {
            public var id: String { instance }
            public var instance: String
            public var why: String
        }

        public var documents: Int?
        public var waiting: Int
        /// About how long the rest takes, where the server can tell.
        public var minutes: Int?
        public var held: [Held]
    }

    /// The first filling, while there is enough of it left to be worth telling.
    public struct Filling: Sendable, Equatable {
        public enum Step: Sendable { case entering, sorting }

        public let step: Step
        public let done: Int
        public let total: Int
        public let minutes: Int?
    }

    public var filling: Filling? {
        let archived = instances.reduce(0) { $0 + $1.archived }
        let entering = instances.reduce(0) { $0 + $1.waiting }
        if entering > 20 || (archived == 0 && entering > 0) {
            return Filling(step: .entering, done: archived, total: archived + entering, minutes: nil)
        }
        guard let sorting, let total = sorting.documents, sorting.waiting > 20, sorting.waiting <= total else { return nil }
        return Filling(step: .sorting, done: total - sorting.waiting, total: total, minutes: sorting.minutes)
    }

    public var sorting: Sorting?
    public var on: Bool
    public var lowSpace: Bool?
    public var instances: [Instance]
    public var trashed: Int?
}

public struct DocumentArchive: Decodable, Sendable, Equatable {
    public struct Section: Decodable, Sendable, Equatable, Identifiable {
        public var id: String
        public var title: String
        public var instance: String?
        public var own: Bool?
        public var `private`: Bool?
        public var readers: [ArchiveReader]?
    }

    public struct Backup: Decodable, Sendable, Equatable {
        public var at: Date?
        public var kept: Int
        public var bytes: Int
    }

    public struct Group: Sendable, Equatable, Identifiable {
        public var id: String { section }
        public var section: String
        public var title: String
        public var documents: [ArchivedDocument]
    }

    public var documents: [ArchivedDocument]
    public var sections: [Section]
    public var folders: [String: [String]]
    public var backup: Backup
    public var canLead: Bool
    public var canLabel: Bool

    public var canShare: Bool?
    public var canLeaveOut: Bool?
    public var readers: [ArchiveReader]?

    public var canSort: Bool

    private enum CodingKeys: String, CodingKey {
        case documents, sections, folders, backup, canLead, canLabel, canShare, canLeaveOut, canSort, readers
    }

    public init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        documents = try fields.decode([ArchivedDocument].self, forKey: .documents)
        sections = try fields.decode([Section].self, forKey: .sections)
        folders = try fields.decode([String: [String]].self, forKey: .folders)
        backup = try fields.decode(Backup.self, forKey: .backup)
        canLead = try fields.decodeIfPresent(Bool.self, forKey: .canLead) ?? false
        canLabel = try fields.decodeIfPresent(Bool.self, forKey: .canLabel) ?? false
        canSort = try fields.decodeIfPresent(Bool.self, forKey: .canSort) ?? false
        canShare = try fields.decodeIfPresent(Bool.self, forKey: .canShare)
        canLeaveOut = try fields.decodeIfPresent(Bool.self, forKey: .canLeaveOut)
        readers = try fields.decodeIfPresent([ArchiveReader].self, forKey: .readers)
    }

    /// A section's place comes from its newest matching document. Trash stays separate.
    public func grouped(matching query: String) -> (sections: [Group], trash: [ArchivedDocument]) {
        grouped(documents.filter { $0.matchesArchiveQuery(query) })
    }

    public func grouped(_ matching: [ArchivedDocument]) -> (sections: [Group], trash: [ArchivedDocument]) {

        var groups: [Group] = []
        var indices: [String: Int] = [:]
        var trash: [ArchivedDocument] = []
        for doc in matching.sorted(by: { $0.at > $1.at }) {
            if doc.trashed != nil {
                trash.append(doc)
            } else if let index = indices[doc.section] {
                groups[index].documents.append(doc)
            } else {
                indices[doc.section] = groups.count
                let title = sections.first { $0.id == doc.section }?.title ?? doc.instance
                groups.append(Group(section: doc.section, title: title, documents: [doc]))
            }
        }
        return (groups, trash)
    }
}

public enum ArchiveLevel: String, Codable, Sendable, CaseIterable {
    case read, propose, write
}

public struct ArchiveReader: Codable, Sendable, Equatable, Identifiable {
    public var id: String { instance }
    public var instance: String
    public var level: ArchiveLevel
    public var via: String?
    public var everything: Bool?
}

public struct ArchiveAccess: Codable, Sendable, Equatable {
    public struct Section: Codable, Sendable, Equatable, Identifiable {
        public var id: String
        public var title: String
        public var level: ArchiveLevel?
        public var keeps: [String]?
        public var `private`: Bool?
        public var documents: Int?
    }

    public struct Coverage: Codable, Sendable, Equatable {
        public var instance: String
        public var documents: Int
    }

    public var all: ArchiveLevel?
    public var everything: Bool?
    public var covers: [Coverage]?
    public var sections: [Section]
}

public struct ArchiveMovePreview: Decodable, Sendable, Equatable {
    public var title: String
    public var section: String
    public var to: String
    public var gains: [ArchiveReader]
    public var loses: [ArchiveReader]
    public var changes: [ArchiveReader]
    public var stays: [ArchiveReader]?
    public var keepsFile: String?
    public var token: String
}

public struct ArchivedDocument: Decodable, Sendable, Equatable, Identifiable {
    public var id: String
    public var section: String
    public var title: String
    public var shownTitle: String
    public var about: String?
    public var working: Bool
    public var sorted: Bool

    public var topic: String? { labels.first { $0.knownKind == .topic }?.name }
    public var instance: String
    public var path: String
    public var file: String
    public var movedTo: String?
    public var problem: String?
    public var trashed: Date?
    public var added: Date
    public var at: Date
    public var by: String
    public var sha: String
    public var bytes: Int
    public var versions: Int
    public var openComments: Int
    public var leads: Bool
    public var waiting: [ArchivedWaitingText]
    public var labels: [ArchiveLabel]

    private enum CodingKeys: String, CodingKey {
        case id, section, title, instance, path, file, movedTo, problem, trashed, added, at, by, sha, bytes,
             versions, openComments, leads, waiting, labels, shownTitle, about, working, sorted
    }

    public init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        id = try fields.decode(String.self, forKey: .id)
        section = try fields.decode(String.self, forKey: .section)
        title = try fields.decode(String.self, forKey: .title)
        shownTitle = try fields.decodeIfPresent(String.self, forKey: .shownTitle) ?? title
        about = try fields.decodeIfPresent(String.self, forKey: .about)
        working = try fields.decodeIfPresent(Bool.self, forKey: .working) ?? false
        sorted = try fields.decodeIfPresent(Bool.self, forKey: .sorted) ?? true
        instance = try fields.decode(String.self, forKey: .instance)
        path = try fields.decode(String.self, forKey: .path)
        file = try fields.decode(String.self, forKey: .file)
        movedTo = try fields.decodeIfPresent(String.self, forKey: .movedTo)
        problem = try fields.decodeIfPresent(String.self, forKey: .problem)
        trashed = try fields.decodeIfPresent(Date.self, forKey: .trashed)
        added = try fields.decode(Date.self, forKey: .added)
        at = try fields.decode(Date.self, forKey: .at)
        by = try fields.decode(String.self, forKey: .by)
        sha = try fields.decode(String.self, forKey: .sha)
        bytes = try fields.decode(Int.self, forKey: .bytes)
        versions = try fields.decode(Int.self, forKey: .versions)
        openComments = try fields.decode(Int.self, forKey: .openComments)
        leads = try fields.decodeIfPresent(Bool.self, forKey: .leads) ?? false
        waiting = try fields.decodeIfPresent([ArchivedWaitingText].self, forKey: .waiting) ?? []
        labels = try fields.decodeIfPresent([ArchiveLabel].self, forKey: .labels) ?? []
    }
}

public struct ArchivedDocumentDetail: Decodable, Sendable, Equatable {
    public var document: ArchivedDocument
    public var text: String
    public var threads: [CommentThread]
    public var canLead: Bool
    public var canLabel: Bool

    public var links: [ArchiveLink]

    private enum CodingKeys: String, CodingKey { case text, threads, canLead, canLabel, links }

    public init(from decoder: Decoder) throws {
        document = try ArchivedDocument(from: decoder)
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        text = try fields.decode(String.self, forKey: .text)
        threads = try fields.decode([CommentThread].self, forKey: .threads)
        links = try fields.decodeIfPresent([ArchiveLink].self, forKey: .links) ?? []
        canLead = try fields.decodeIfPresent(Bool.self, forKey: .canLead) ?? false
        canLabel = try fields.decodeIfPresent(Bool.self, forKey: .canLabel) ?? false
    }
}

public struct ArchivedWaitingText: Decodable, Sendable, Equatable, Identifiable {
    public var id: String
    public var at: Date
    public var by: String?
    public var why: String
    public var reason: String
    /// False once its writer may no longer read the document.
    public var byCanRead: Bool

    private enum CodingKeys: String, CodingKey { case id, at, by, why, reason, byCanRead }

    public init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        id = try fields.decode(String.self, forKey: .id)
        at = try fields.decode(Date.self, forKey: .at)
        by = try fields.decodeIfPresent(String.self, forKey: .by)
        why = try fields.decode(String.self, forKey: .why)
        reason = try fields.decodeIfPresent(String.self, forKey: .reason) ?? ""
        byCanRead = try fields.decodeIfPresent(Bool.self, forKey: .byCanRead) ?? true
    }
}

public struct ArchivedWaitingTextDetail: Decodable, Sendable, Equatable {
    public var id: String
    public var at: Date
    public var by: String?
    public var why: String
    public var text: String
    public var now: String
    public var sha: String
    public var reason: String
    public var cut: Bool
    public var canAccept: Bool
    /// The document as it will be once this text is taken. Nil when it can't be.
    public var taken: String?

    private enum CodingKeys: String, CodingKey { case id, at, by, why, text, now, sha, reason, cut, canAccept, taken }

    public init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        id = try fields.decode(String.self, forKey: .id)
        at = try fields.decode(Date.self, forKey: .at)
        by = try fields.decodeIfPresent(String.self, forKey: .by)
        why = try fields.decode(String.self, forKey: .why)
        text = try fields.decode(String.self, forKey: .text)
        now = try fields.decode(String.self, forKey: .now)
        sha = try fields.decode(String.self, forKey: .sha)
        reason = try fields.decodeIfPresent(String.self, forKey: .reason) ?? ""
        cut = try fields.decodeIfPresent(Bool.self, forKey: .cut) ?? false
        canAccept = try fields.decodeIfPresent(Bool.self, forKey: .canAccept) ?? true
        taken = try fields.decodeIfPresent(String.self, forKey: .taken)
    }
}

public struct ArchiveAddResponse: Decodable, Sendable, Equatable {
    public var id: String
}

public struct ArchiveFolderResponse: Decodable, Sendable, Equatable {
    public var added: Int
    public var folders: [String]
}

public enum ArchiveChange: Sendable, Equatable {
    case trash, untrash, delete
    case moved(path: String)
    case lead, release
    case accept(waiting: String), discard(waiting: String)
}

extension APIClient {
    public func archive() async throws -> DocumentArchive {
        try await get("/app/v1/archive")
    }

    public func archiveIntake() async throws -> ArchiveIntake {
        try await get("/app/v1/archive/intake")
    }

    public func leaveOutOfArchive(instance: String, kind: ArchiveIntake.Kind, path: String,
                                  out: Bool, trash: Bool) async throws -> ArchiveIntake {
        struct Body: Encodable {
            let instance: String
            let kind: ArchiveIntake.Kind
            let path: String
            let out: Bool
            let trash: Bool
        }
        return try await post("/app/v1/archive/intake", json: Body(instance: instance, kind: kind, path: path,
                                                                  out: out, trash: trash))
    }

    public func saveArchiveSection(id: String? = nil, title: String) async throws -> ArchiveAddResponse {
        var body = ["title": title]
        body["id"] = id
        return try await post("/app/v1/archive/section", json: body)
    }

    public func deleteArchiveSection(_ id: String) async throws -> SaidResponse {
        struct Body: Encodable {
            let id: String
            let delete = true
        }
        return try await post("/app/v1/archive/section", json: Body(id: id))
    }

    public func archiveMovePreview(_ id: String, section: String) async throws -> ArchiveMovePreview {
        try await get("/app/v1/archive/move",
                      query: [URLQueryItem(name: "id", value: id), URLQueryItem(name: "section", value: section)])
    }

    /// Returns a fresh preview if the operator needs to confirm again.
    public func confirmArchiveMove(_ id: String, preview: ArchiveMovePreview) async throws -> ArchiveMovePreview? {
        do {
            let _: SaidResponse = try await post("/app/v1/archive/move",
                                                 json: ["id": id, "section": preview.section, "token": preview.token])
            return nil
        } catch let error as APIError where error.status == 409 && error.code == "changed" {
            return try await archiveMovePreview(id, section: preview.section)
        }
    }

    public func setArchiveWorking(_ id: String, working: Bool) async throws -> SaidResponse {
        struct Body: Encodable {
            let id: String
            let working: Bool
        }
        return try await post("/app/v1/archive/working", json: Body(id: id, working: working))
    }

    public func downloadArchive(to destination: URL) async throws {
        try await download("/app/v1/archive/export", to: destination, timeout: 600)
    }

    public func archiveDoc(_ id: String) async throws -> ArchivedDocumentDetail {
        try await get("/app/v1/archive/doc", query: [URLQueryItem(name: "id", value: id)])
    }

    public func archiveWaiting(_ id: String, waiting: String) async throws -> ArchivedWaitingTextDetail {
        try await get("/app/v1/archive/waiting",
                      query: [URLQueryItem(name: "id", value: id), URLQueryItem(name: "waiting", value: waiting)])
    }

    public func archiveVersions(_ id: String) async throws -> DocumentVersions {
        try await get("/app/v1/archive/versions", query: [URLQueryItem(name: "id", value: id)])
    }

    public func archiveVersion(_ id: String, version: Int) async throws -> DocumentVersionDetail {
        try await get("/app/v1/archive/version",
                      query: [URLQueryItem(name: "id", value: id), URLQueryItem(name: "n", value: String(version))])
    }

    public func addToArchive(_ instance: String, path: String) async throws -> ArchiveAddResponse {
        try await post("/app/v1/archive/add", json: ["instance": instance, "path": path])
    }

    public func setArchiveFolder(_ instance: String, folder: String, keep: Bool) async throws -> ArchiveFolderResponse {
        struct Body: Encodable {
            let instance: String
            let folder: String
            let keep: Bool
        }
        return try await post("/app/v1/archive/folder", json: Body(instance: instance, folder: folder, keep: keep))
    }

    public func changeArchiveDoc(_ id: String, action: ArchiveChange) async throws -> SaidResponse {
        try await changeArchiveDoc(id, action: action, sha: nil)
    }

    public func changeArchiveDoc(_ id: String, action: ArchiveChange, sha: String?) async throws -> SaidResponse {
        var body: [String: String]
        switch action {
        case .trash: body = ["id": id, "action": "trash"]
        case .untrash: body = ["id": id, "action": "untrash"]
        case .delete: body = ["id": id, "action": "delete"]
        case .moved(let path): body = ["id": id, "action": "moved", "path": path]
        case .lead:
            body = ["id": id, "action": "lead"]
            body["sha"] = sha
        case .release: body = ["id": id, "action": "release"]
        case .accept(let waiting):
            body = ["id": id, "action": "accept", "waiting": waiting]
            body["sha"] = sha
        case .discard(let waiting): body = ["id": id, "action": "discard", "waiting": waiting]
        }
        return try await post("/app/v1/archive/change", json: body)
    }
}

public enum ArchiveLabelKind: String, Codable, Sendable, CaseIterable {
    case collection, tag, person, date, topic
}

public struct ArchiveLabel: Decodable, Sendable, Equatable {
    public var kind: String
    public var name: String
    public var by: String
    public var knownKind: ArchiveLabelKind? { ArchiveLabelKind(rawValue: kind) }
}

public struct ArchiveLabelName: Encodable, Sendable, Hashable {
    public var kind: ArchiveLabelKind
    public var name: String

    public init(kind: ArchiveLabelKind, name: String) {
        self.kind = kind
        self.name = name
    }
}

public struct ArchiveLink: Decodable, Sendable, Equatable, Identifiable {
    public var id: String
    public var kind: String
    public var way: String
    public var document: String
    public var title: String?
    public var shownTitle: String?
    public var deleted: Bool
    public var trashed: Bool
    public var by: String
    public var at: Date
    public var words: String?
}

public enum ArchiveLinkKind: String, Encodable, Sendable {
    case related, revises
}

public struct ArchiveFind: Decodable, Sendable, Equatable {
    public struct Result: Decodable, Sendable, Equatable {
        public var id: String
        public var passages: [Passage]
    }

    public struct Passage: Decodable, Sendable, Equatable {
        public var before: String
        public var match: String
        public var after: String
    }

    public var q: String
    public var results: [Result]
}

public struct ArchiveCitation: Decodable, Sendable, Equatable {
    public struct Source: Decodable, Sendable, Equatable {
        public var id: String
        public var title: String
        public var shownTitle: String?
    }

    public struct Document: Decodable, Sendable, Equatable {
        public var id: String
        public var title: String
        public var shownTitle: String?
        public var trashed: Bool
    }

    public struct Version: Decodable, Sendable, Equatable {
        public var id: Int
        public var at: Date
        public var by: String
    }

    public struct Location: Decodable, Sendable, Equatable {
        public var how: String
        public var exact: String?
    }

    public var link: String
    public var from: Source
    public var document: Document
    public var version: Version
    public var text: String
    public var anchor: CommentAnchor
    public var changed: Bool
    public var now: Location
}

/// A calendar label spans a half-open interval, including its first day in UTC.
public struct ArchivePeriod: Sendable, Hashable {
    public let name: String
    public let start: Date
    public let end: Date
    fileprivate let yearOnly: Bool

    fileprivate static var calendar: Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(secondsFromGMT: 0)!
        return calendar
    }

    public init?(_ name: String) {
        let parts = name.split(separator: "-", omittingEmptySubsequences: false)
        guard (1...3).contains(parts.count), parts[0].count == 4,
              parts.dropFirst().allSatisfy({ $0.count == 2 }),
              parts.allSatisfy({ $0.utf8.allSatisfy { (48...57).contains($0) } }),
              let year = Int(parts[0]), year > 0 else { return nil }
        let month = parts.count > 1 ? Int(parts[1]) ?? 0 : 1
        let day = parts.count == 3 ? Int(parts[2]) ?? 0 : 1
        let calendar = Self.calendar
        let components = DateComponents(year: year, month: month, day: day)
        let unit: Calendar.Component = parts.count == 1 ? .year : parts.count == 2 ? .month : .day
        guard let start = calendar.date(from: components),
              let end = calendar.date(byAdding: unit, value: 1, to: start) else { return nil }
        let resolved = calendar.dateComponents([.year, .month, .day], from: start)
        guard resolved.year == year, resolved.month == month, resolved.day == day else { return nil }
        self.name = name
        self.start = start
        self.end = end
        yearOnly = parts.count == 1
    }
}

public struct ArchiveFilters: Sendable, Equatable {
    public var collection: String?
    public var tag: String?
    public var person: String?
    public var period: ArchivePeriod?

    public init(collection: String? = nil, tag: String? = nil, person: String? = nil,
                period: ArchivePeriod? = nil) {
        self.collection = collection
        self.tag = tag
        self.person = person
        self.period = period
    }

    public func includes(_ document: ArchivedDocument) -> Bool {
        func matches(_ name: String?, _ kind: ArchiveLabelKind) -> Bool {
            guard let name else { return true }
            return document.labels.contains {
                $0.knownKind == kind && $0.name.caseInsensitiveCompare(name) == .orderedSame
            }
        }
        guard matches(collection, .collection), matches(tag, .tag), matches(person, .person) else { return false }
        guard let period else { return true }
        let dates = document.archiveDates
        if dates.isEmpty { return period.start <= document.at && document.at < period.end }
        return dates.contains { $0.start < period.end && period.start < $0.end }
    }
}

extension ArchivedDocument {
    fileprivate var archiveDates: [ArchivePeriod] {
        labels.filter { $0.knownKind == .date }.compactMap { ArchivePeriod($0.name) }
    }

    public func matchesArchiveQuery(_ query: String) -> Bool {
        let term = query.trimmingCharacters(in: .whitespacesAndNewlines)
        return term.isEmpty || shownTitle.localizedStandardContains(term) || path.localizedStandardContains(term)
    }
}

extension DocumentArchive {
    public struct Month: Sendable, Hashable, Identifiable {
        public var id: Self { self }
        public var start: Date
        public var yearOnly: Bool
    }

    public struct TimelineGroup: Sendable, Equatable, Identifiable {
        public var id: Month { month }
        public var month: Month
        public var documents: [ArchivedDocument]
    }

    public static func timeline(_ documents: [ArchivedDocument]) -> [TimelineGroup] {
        let calendar = ArchivePeriod.calendar
        let entries = documents.filter { $0.trashed == nil }.map { doc in
            let newest = doc.archiveDates.max {
                if $0.start == $1.start { return $0.end > $1.end }
                return $0.start < $1.start
            }
            return (doc: doc, date: newest?.start ?? doc.at, yearOnly: newest?.yearOnly ?? false)
        }.sorted {
            if $0.date == $1.date { return $0.doc.id < $1.doc.id }
            return $0.date > $1.date
        }
        var groups: [Month: [ArchivedDocument]] = [:]
        for entry in entries {
            guard let start = calendar.dateInterval(of: entry.yearOnly ? .year : .month, for: entry.date)?.start else { continue }
            groups[Month(start: start, yearOnly: entry.yearOnly), default: []].append(entry.doc)
        }
        return groups.map { TimelineGroup(month: $0.key, documents: $0.value) }.sorted {
            if $0.month.start == $1.month.start { return !$0.month.yearOnly && $1.month.yearOnly }
            return $0.month.start > $1.month.start
        }
    }
}

extension APIClient {
    public func findArchive(_ query: String) async throws -> ArchiveFind {
        try await get("/app/v1/archive/find", query: [URLQueryItem(name: "q", value: query)])
    }

    public func labelArchiveDoc(_ id: String, add: [ArchiveLabelName], remove: [ArchiveLabelName]) async throws -> [ArchiveLabel] {
        struct Body: Encodable {
            let id: String
            let add: [ArchiveLabelName]
            let remove: [ArchiveLabelName]
        }
        struct Response: Decodable { let labels: [ArchiveLabel] }
        let response: Response = try await post("/app/v1/archive/label", json: Body(id: id, add: add, remove: remove))
        return response.labels
    }

    public func renameArchiveLabel(_ label: ArchiveLabelName, to name: String?) async throws -> Int {
        struct Response: Decodable { let changed: Int }
        let body: [String: String?] = ["kind": label.kind.rawValue, "name": label.name, "to": name]
        let response: Response = try await post("/app/v1/archive/label/rename", json: body)
        return response.changed
    }

    public func linkArchiveDoc(_ id: String, to: String, kind: ArchiveLinkKind) async throws -> ArchiveAddResponse {
        return try await post("/app/v1/archive/link", json: ["id": id, "to": to, "kind": kind.rawValue])
    }

    public func citeArchiveDoc(_ id: String, to: String, sha: String, anchor: CommentAnchor) async throws -> ArchiveAddResponse {
        struct Body: Encodable {
            let id: String
            let to: String
            let kind = "cites"
            let sha: String
            let anchor: CommentAnchor
        }
        let words = CommentAnchor(exact: anchor.exact, prefix: anchor.prefix, suffix: anchor.suffix, start: anchor.start)
        return try await post("/app/v1/archive/link", json: Body(id: id, to: to, sha: sha, anchor: words))
    }

    public func removeArchiveLink(_ id: String) async throws -> SaidResponse {
        try await post("/app/v1/archive/link/remove", json: ["link": id])
    }

    public func archiveCitation(_ id: String) async throws -> ArchiveCitation {
        try await get("/app/v1/archive/citation", query: [URLQueryItem(name: "link", value: id)])
    }
}
