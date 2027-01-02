import Foundation

/// Archive membership for one instance's Documents listing (§10.1).
public struct DocumentArchiveMembership: Codable, Sendable, Equatable {
    public var docs: [String: String]
    public var folders: [String]
}

public struct DocumentArchive: Decodable, Sendable, Equatable {
    public struct Section: Decodable, Sendable, Equatable {
        public var id: String
        public var title: String
        public var instance: String?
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
}

public struct ArchivedDocumentDetail: Decodable, Sendable, Equatable {
    public var document: ArchivedDocument
    public var text: String
    public var threads: [CommentThread]

    private enum CodingKeys: String, CodingKey { case text, threads }

    public init(from decoder: Decoder) throws {
        document = try ArchivedDocument(from: decoder)
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        text = try fields.decode(String.self, forKey: .text)
        threads = try fields.decode([CommentThread].self, forKey: .threads)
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
}

extension APIClient {
    public func archive() async throws -> DocumentArchive {
        try await get("/app/v1/archive")
    }

    public func downloadArchive(to destination: URL) async throws {
        try await download("/app/v1/archive/export", to: destination, timeout: 600)
    }

    public func archiveDoc(_ id: String) async throws -> ArchivedDocumentDetail {
        try await get("/app/v1/archive/doc", query: [URLQueryItem(name: "id", value: id)])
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
        let body: [String: String]
        switch action {
        case .trash: body = ["id": id, "action": "trash"]
        case .untrash: body = ["id": id, "action": "untrash"]
        case .delete: body = ["id": id, "action": "delete"]
        case .moved(let path): body = ["id": id, "action": "moved", "path": path]
        }
        return try await post("/app/v1/archive/change", json: body)
    }
}
