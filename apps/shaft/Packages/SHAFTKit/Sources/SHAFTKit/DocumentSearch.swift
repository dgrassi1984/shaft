import Foundation
import Observation

public struct DocumentSearchResponse: Codable, Equatable, Sendable {
    public let q: String
    public let results: [DocumentSearchHit]
    public let total: Int
    public let skipped: Int
}

extension DocumentSearchResponse {
    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        q = try c.decode(String.self, forKey: .q)
        results = try c.decode([DocumentSearchHit].self, forKey: .results)
        total = try c.decode(Int.self, forKey: .total)
        skipped = try c.decodeIfPresent(Int.self, forKey: .skipped) ?? 0
    }
}

public struct DocumentSearchHit: Codable, Equatable, Sendable, Identifiable {
    public let instance: String
    public let path: String
    public let title: String
    public let mtime: Date
    public let sha: String
    public let matches: Int
    public let passages: [DocumentSearchPassage]
    public let archive: String?

    public var folder: String { (path as NSString).deletingLastPathComponent }
    public var id: String { archive ?? pin.id }
    public var pin: SidebarPin {
        var pin = SidebarPin(instance: instance, document: path)
        pin.title = title
        pin.version = sha
        return pin
    }
}

extension DocumentSearchHit {
    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        instance = try c.decode(String.self, forKey: .instance)
        path = try c.decode(String.self, forKey: .path)
        title = try c.decodeIfPresent(String.self, forKey: .title) ?? (path as NSString).lastPathComponent
        mtime = try c.decode(Date.self, forKey: .mtime)
        sha = try c.decodeIfPresent(String.self, forKey: .sha) ?? ""
        matches = try c.decode(Int.self, forKey: .matches)
        passages = try c.decode([DocumentSearchPassage].self, forKey: .passages)
        archive = try c.decodeIfPresent(String.self, forKey: .archive)
    }
}

public struct DocumentSearchPassage: Codable, Equatable, Sendable {
    public let before: String
    public let match: String
    public let after: String
    public let occurrence: Int
}

extension DocumentSearchPassage {
    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        before = try c.decodeIfPresent(String.self, forKey: .before) ?? ""
        match = try c.decode(String.self, forKey: .match)
        after = try c.decodeIfPresent(String.self, forKey: .after) ?? ""
        occurrence = try c.decode(Int.self, forKey: .occurrence)
    }
}

public struct DocumentSearchLanding: Equatable, Sendable {
    private let id = UUID()
    public let pinID: String
    public let passage: DocumentSearchPassage

    public init(pinID: String, passage: DocumentSearchPassage) {
        self.pinID = pinID
        self.passage = passage
    }
}

/// The search a result was opened from: Artifacts shows it again the next time it opens, once.
public struct DocumentSearchReturn: Equatable, Sendable {
    public let query: String
    public let instance: String?
    public let filter: ArtifactsLibraryFilter

    public init(query: String, instance: String?, filter: ArtifactsLibraryFilter) {
        self.query = query
        self.instance = instance
        self.filter = filter
    }
}

@MainActor
@Observable
public final class DocumentSearchStore {
    public enum State: Equatable {
        case idle, searching, unsupported, failed, tooLong
        case results(DocumentSearchResponse)
    }

    /// The longest text the server takes, in Unicode code points.
    public static let maxLength = 200

    public private(set) var state: State = .idle
    public private(set) var query = ""
    /// The one instance searched, nil for all.
    public private(set) var instance: String?
    /// The last answer, for the screen to hold dimmed while the next one is asked; never an answer to `query`.
    public private(set) var previous: DocumentSearchResponse?
    @ObservationIgnored private var pending: Task<Void, Never>?
    @ObservationIgnored private let delay: @Sendable (Duration) async throws -> Void
    @ObservationIgnored private let search: @Sendable (String, String?) async throws -> DocumentSearchResponse

    public convenience init(client: APIClient) {
        self.init(delay: { try await Task.sleep(for: $0) }, search: { try await client.searchDocs($0, instance: $1) })
        if client.documentSearchUnavailable { state = .unsupported }
    }

    init(delay: @escaping @Sendable (Duration) async throws -> Void,
         search: @escaping @Sendable (String, String?) async throws -> DocumentSearchResponse) {
        self.delay = delay
        self.search = search
    }

    isolated deinit { pending?.cancel() }

    @discardableResult
    public func update(_ text: String, instance: String? = nil) -> Task<Void, Never>? {
        let query = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard query != self.query || instance != self.instance, state != .unsupported else { return nil }
        if case .results(let response) = state { previous = response }
        if instance != self.instance { previous = nil }
        self.query = query
        self.instance = instance
        pending?.cancel()
        guard query.count >= 2 else {
            pending = nil
            previous = nil
            state = .idle
            return nil
        }
        guard query.unicodeScalars.count <= Self.maxLength else {
            pending = nil
            previous = nil
            state = .tooLong
            return nil
        }
        return request(debounce: true)
    }

    /// Ask again what is shown, which stays as it is until the new answer comes: a document deleted or changed since
    /// leaves the results. A refusal changes nothing, as the list's own refresh keeps its rows. It goes on when its caller
    /// is cancelled: a pull on the list is, as soon as the list draws again.
    public func refresh() async {
        switch state {
        case .results, .failed: break
        case .idle, .searching, .unsupported, .tooLong: return
        }
        let (query, instance, shown) = (query, instance, state)
        guard let response = await Task(operation: { [search] in try? await search(query, instance) }).value,
              query == self.query, instance == self.instance, state == shown else { return }
        state = .results(response)
    }

    @discardableResult
    public func retry() -> Task<Void, Never>? {
        guard state == .failed else { return nil }
        return request(debounce: false)
    }

    private func request(debounce: Bool) -> Task<Void, Never> {
        state = .searching
        let (query, instance) = (query, instance)
        let task = Task { [weak self, delay, search] in
            do {
                if debounce { try await delay(.milliseconds(250)) }
                try Task.checkCancellation()
                let response = try await search(query, instance)
                guard !Task.isCancelled else { return }
                self?.previous = nil
                self?.state = .results(response)
            } catch {
                guard !Task.isCancelled else { return }
                self?.previous = nil
                if let error = APIError.from(error) {
                    self?.state = error.status == 404 && error.code != "no_instance" ? .unsupported : .failed
                } else {
                    self?.state = .idle
                }
            }
        }
        pending = task
        return task
    }
}
