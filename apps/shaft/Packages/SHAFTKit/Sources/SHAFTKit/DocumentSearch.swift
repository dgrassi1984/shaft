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

    public var folder: String { (path as NSString).deletingLastPathComponent }
    public var id: String { pin.id }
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

@MainActor
@Observable
public final class DocumentSearchStore {
    public enum State: Equatable {
        case idle, searching, unsupported, failed
        case results(DocumentSearchResponse)
    }

    public private(set) var state: State = .idle
    public private(set) var query = ""
    @ObservationIgnored private var pending: Task<Void, Never>?
    @ObservationIgnored private let delay: @Sendable (Duration) async throws -> Void
    @ObservationIgnored private let search: @Sendable (String) async throws -> DocumentSearchResponse

    public convenience init(client: APIClient) {
        self.init(delay: { try await Task.sleep(for: $0) }, search: { try await client.searchDocs($0) })
        if client.documentSearchUnavailable { state = .unsupported }
    }

    init(delay: @escaping @Sendable (Duration) async throws -> Void,
         search: @escaping @Sendable (String) async throws -> DocumentSearchResponse) {
        self.delay = delay
        self.search = search
    }

    isolated deinit { pending?.cancel() }

    @discardableResult
    public func update(_ text: String) -> Task<Void, Never>? {
        let query = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard query != self.query, state != .unsupported else { return nil }
        self.query = query
        pending?.cancel()
        guard query.count >= 2 else {
            pending = nil
            state = .idle
            return nil
        }
        return request(debounce: true)
    }

    @discardableResult
    public func retry() -> Task<Void, Never>? {
        guard state == .failed else { return nil }
        return request(debounce: false)
    }

    private func request(debounce: Bool) -> Task<Void, Never> {
        state = .searching
        let query = query
        let task = Task { [weak self, delay, search] in
            do {
                if debounce { try await delay(.milliseconds(250)) }
                try Task.checkCancellation()
                let response = try await search(query)
                guard !Task.isCancelled else { return }
                self?.state = .results(response)
            } catch {
                guard !Task.isCancelled else { return }
                if let error = APIError.from(error) {
                    self?.state = error.status == 404 ? .unsupported : .failed
                } else {
                    self?.state = .idle
                }
            }
        }
        pending = task
        return task
    }
}
