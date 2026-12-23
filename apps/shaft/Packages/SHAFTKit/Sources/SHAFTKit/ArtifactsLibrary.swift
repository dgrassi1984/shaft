import Foundation
import Observation

/// One row of the Artifacts page: an artifact (page or deck) or a document of one instance.
public struct ArtifactsLibraryItem: Identifiable, Equatable, Sendable {
    public enum Kind: String, Sendable { case page, deck, document }
    public var kind: Kind
    public var instance: String
    public var title: String
    /// The document's folder inside notes/docs/, empty at its top and for artifacts.
    public var folder: String
    public var mtime: Date
    /// The current version has not yet been seen by the operator.
    public var changed: Bool
    public var openComments: Int
    /// The artifact's problems, empty for documents.
    public var problems: [String]
    /// What opening the row shows, also used to pin it to the sidebar.
    public var pin: SidebarPin
    public var word: String? = nil
    public var stateRev: String = ""
    /// The thumbnail also depends on saved page state, which does not change the pin or the seen mark.
    public var thumbnailVersion: String {
        let version = pin.version.isEmpty ? String(mtime.timeIntervalSince1970) : pin.version
        return stateRev.isEmpty ? version : "\(version)\n\(stateRev)"
    }
    public var id: String { pin.id }
    public var isArtifact: Bool { kind != .document }
}

public enum ArtifactsLibraryFilter: String, CaseIterable, Sendable { case all, artifacts, documents }

public enum ArtifactsLibrary {
    /// One instance's rows from its two lists; nil for a list that was not read.
    public static func items(instance: String, artifacts: ArtifactsList?, docs: DocsList?) -> [ArtifactsLibraryItem] {
        let pages = (artifacts?.artifacts ?? []).map { entry in
            ArtifactsLibraryItem(kind: entry.kind == "deck" ? .deck : .page, instance: instance, title: entry.title,
                        folder: "", mtime: entry.mtime, changed: entry.changed, openComments: entry.openComments,
                        problems: entry.problems, pin: SidebarPin(instance: instance, slug: entry.slug,
                                                                  title: entry.title, version: entry.version), word: entry.word, stateRev: entry.stateRev)
        }
        let documents = (docs?.docs ?? []).map { entry in
            var pin = SidebarPin(instance: instance, document: entry.path)
            pin.title = entry.title
            pin.version = entry.sha
            return ArtifactsLibraryItem(kind: .document, instance: instance, title: entry.title,
                               folder: (entry.path as NSString).deletingLastPathComponent, mtime: entry.mtime,
                               changed: entry.changed, openComments: entry.openComments, problems: [], pin: pin)
        }
        return pages + documents
    }

    /// Every instance's rows, newest first, with ties by title and then ID.
    public static func merged(_ lists: [[ArtifactsLibraryItem]]) -> [ArtifactsLibraryItem] {
        lists.flatMap { $0 }.sorted { lhs, rhs in
            if lhs.mtime != rhs.mtime { return lhs.mtime > rhs.mtime }
            let order = lhs.title.localizedStandardCompare(rhs.title)
            if order != .orderedSame { return order == .orderedAscending }
            return lhs.id < rhs.id
        }
    }

    /// Keep the order while narrowing the rows by kind, instance and text in the title, folder or instance name.
    public static func filtered(_ items: [ArtifactsLibraryItem], filter: ArtifactsLibraryFilter, instance: String?, query: String) -> [ArtifactsLibraryItem] {
        let query = query.trimmingCharacters(in: .whitespacesAndNewlines)
        return items.filter { item in
            if filter == .artifacts && !item.isArtifact { return false }
            if filter == .documents && item.isArtifact { return false }
            if let instance, item.instance != instance { return false }
            return query.isEmpty || [item.title, item.folder, item.instance].contains {
                $0.range(of: query, options: [.caseInsensitive, .diacriticInsensitive]) != nil
            }
        }
    }
}

/// The Artifacts page's list across every instance, keeping the last rows of a list that could not be refreshed.
@MainActor
@Observable
public final class ArtifactsLibraryStore {
    public private(set) var items: [ArtifactsLibraryItem] = []
    /// What failed for each instance on the last refresh.
    public private(set) var failures: [String: String] = [:]
    /// A refresh has finished, even if some lists failed.
    public private(set) var loaded = false
    @ObservationIgnored private let client: APIClient
    @ObservationIgnored private var generation = 0

    public init(client: APIClient) {
        self.client = client
    }

    /// Read all the named instances' lists concurrently. Keep the previous rows of each failed list and drop the
    /// instances no longer named. Apply the result only once every list has answered, so cancellation changes nothing.
    public func refresh(instances: [String]) async {
        guard !Task.isCancelled else { return }
        generation += 1
        let requestedGeneration = generation
        let client = client
        let previous = Dictionary(grouping: items, by: \.instance)
        var lists: [[ArtifactsLibraryItem]] = []
        var messages: [String: [String]] = [:]
        do {
            try await withThrowingTaskGroup(of: (String, Bool, Result<[ArtifactsLibraryItem], APIError>).self) { group in
                for instance in Set(instances) {
                    for isArtifact in [true, false] {
                        group.addTask {
                            do {
                                let rows: [ArtifactsLibraryItem]
                                if isArtifact {
                                    rows = ArtifactsLibrary.items(instance: instance, artifacts: try await client.artifacts(instance), docs: nil)
                                } else {
                                    rows = ArtifactsLibrary.items(instance: instance, artifacts: nil, docs: try await client.docs(instance))
                                }
                                return (instance, isArtifact, .success(rows))
                            } catch {
                                guard let failure = APIError.from(error) else { throw CancellationError() }
                                return (instance, isArtifact, .failure(failure))
                            }
                        }
                    }
                }
                for try await (instance, isArtifact, result) in group {
                    switch result {
                    case .success(let rows):
                        lists.append(rows)
                    case .failure(let failure):
                        lists.append((previous[instance] ?? []).filter { $0.isArtifact == isArtifact })
                        let kind = isArtifact ? "artifacts" : "documents"
                        messages[instance, default: []].append("\(kind): \(failure.message)")
                    }
                }
            }
        } catch { return }  // a cancelled list cancels the entire refresh
        guard !Task.isCancelled, generation == requestedGeneration else { return }
        items = ArtifactsLibrary.merged(lists)
        failures = messages.mapValues { $0.sorted().joined(separator: "; ") }
        loaded = true
    }
}
