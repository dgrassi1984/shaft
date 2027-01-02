import Foundation

/// Archive membership for one instance's Documents listing (§10.1).
public struct DocumentArchiveMembership: Codable, Sendable, Equatable {
    public var docs: [String: String]
    public var folders: [String]
    public var readers: [ArchiveReader]?
}

public struct DocumentArchive: Decodable, Sendable, Equatable {
    public struct Section: Decodable, Sendable, Equatable, Identifiable {
        public var id: String
        public var title: String
        public var instance: String?
        public var own: Bool?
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

    public var canShare: Bool?
    public var readers: [ArchiveReader]?

    private enum CodingKeys: String, CodingKey { case documents, sections, folders, backup, canLead, canShare, readers }

    public init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        documents = try fields.decode([ArchivedDocument].self, forKey: .documents)
        sections = try fields.decode([Section].self, forKey: .sections)
        folders = try fields.decode([String: [String]].self, forKey: .folders)
        backup = try fields.decode(Backup.self, forKey: .backup)
        canLead = try fields.decodeIfPresent(Bool.self, forKey: .canLead) ?? false
        canShare = try fields.decodeIfPresent(Bool.self, forKey: .canShare)
        readers = try fields.decodeIfPresent([ArchiveReader].self, forKey: .readers)
    }

    /// A section's place comes from its newest matching document. Trash stays separate.
    public func grouped(matching query: String) -> (sections: [Group], trash: [ArchivedDocument]) {
        let term = query.trimmingCharacters(in: .whitespacesAndNewlines)
        let matching = documents.filter {
            term.isEmpty || $0.title.localizedStandardContains(term) || $0.path.localizedStandardContains(term)
        }.sorted { $0.at > $1.at }

        var groups: [Group] = []
        var indices: [String: Int] = [:]
        var trash: [ArchivedDocument] = []
        for doc in matching {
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
}

public struct ArchiveAccess: Codable, Sendable, Equatable {
    public struct Section: Codable, Sendable, Equatable, Identifiable {
        public var id: String
        public var title: String
        public var level: ArchiveLevel?
        public var keeps: [String]?
    }

    public var all: ArchiveLevel?
    public var sections: [Section]
}

public struct ArchiveMovePreview: Decodable, Sendable, Equatable {
    public var title: String
    public var section: String
    public var to: String
    public var gains: [ArchiveReader]
    public var loses: [ArchiveReader]
    public var changes: [ArchiveReader]
    public var keepsFile: String?
    public var token: String
}

public struct ArchivedDocument: Decodable, Sendable, Equatable, Identifiable {
    public var id: String
    public var section: String
    public var title: String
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

    private enum CodingKeys: String, CodingKey {
        case id, section, title, instance, path, file, movedTo, problem, trashed, added, at, by, sha, bytes,
             versions, openComments, leads, waiting
    }

    public init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        id = try fields.decode(String.self, forKey: .id)
        section = try fields.decode(String.self, forKey: .section)
        title = try fields.decode(String.self, forKey: .title)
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
    }
}

public struct ArchivedDocumentDetail: Decodable, Sendable, Equatable {
    public var document: ArchivedDocument
    public var text: String
    public var threads: [CommentThread]
    public var canLead: Bool

    private enum CodingKeys: String, CodingKey { case text, threads, canLead }

    public init(from decoder: Decoder) throws {
        document = try ArchivedDocument(from: decoder)
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        text = try fields.decode(String.self, forKey: .text)
        threads = try fields.decode([CommentThread].self, forKey: .threads)
        canLead = try fields.decodeIfPresent(Bool.self, forKey: .canLead) ?? false
    }
}

public struct ArchivedWaitingText: Decodable, Sendable, Equatable, Identifiable {
    public var id: String
    public var at: Date
    public var by: String?
    public var why: String
    public var reason: String

    private enum CodingKeys: String, CodingKey { case id, at, by, why, reason }

    public init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        id = try fields.decode(String.self, forKey: .id)
        at = try fields.decode(Date.self, forKey: .at)
        by = try fields.decodeIfPresent(String.self, forKey: .by)
        why = try fields.decode(String.self, forKey: .why)
        reason = try fields.decodeIfPresent(String.self, forKey: .reason) ?? ""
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
