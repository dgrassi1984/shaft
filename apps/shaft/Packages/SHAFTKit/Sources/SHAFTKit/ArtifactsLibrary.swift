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
    public var failures: [String: String] {
        failures(instances: Array(Set(listReads.keys.map(\.instance))), filter: .all)
    }
    /// A refresh has finished, even if some lists failed.
    public private(set) var loaded = false
    private var listReads: [ListKey: ReadState] = [:]
    @ObservationIgnored private let client: APIClient
    @ObservationIgnored private var generation = 0
    @ObservationIgnored private var requestedInstances: Set<String> = []

    private struct ListKey: Hashable, Sendable {
        let instance: String
        let isArtifact: Bool

        var kind: String { isArtifact ? "artifacts" : "documents" }
    }

    public init(client: APIClient) {
        self.client = client
    }

    private func keys(instances: [String], filter: ArtifactsLibraryFilter) -> [ListKey] {
        Set(instances).sorted().flatMap { instance in
            [true, false].filter { filter == .all || $0 == (filter == .artifacts) }
                .map { ListKey(instance: instance, isArtifact: $0) }
        }
    }

    public func state(instances: [String], filter: ArtifactsLibraryFilter) -> ReadState {
        ReadState.all(keys(instances: instances, filter: filter).map { listReads[$0] ?? ReadState() })
    }

    public func failures(instances: [String], filter: ArtifactsLibraryFilter) -> [String: String] {
        var messages: [String: [String]] = [:]
        for key in keys(instances: instances, filter: filter) {
            if let failure = listReads[key]?.failure {
                messages[key.instance, default: []].append("\(key.kind): \(failure)")
            }
        }
        return messages.mapValues { $0.joined(separator: "; ") }
    }

    /// Drop removed instances even while the library is hidden.
    public func retainInstances(_ instances: [String]) {
        let names = Set(instances)
        guard !requestedInstances.isSubset(of: names) else { return }
        requestedInstances.formIntersection(names)
        generation += 1
        items.removeAll { !names.contains($0.instance) }
        listReads = listReads.filter { names.contains($0.key.instance) }
    }

    /// Keep each list's last rows while it refreshes.
    public func refresh(instances: [String]) async {
        guard !Task.isCancelled else { return }
        retainInstances(instances)
        requestedInstances = Set(instances)
        generation += 1
        let requestedGeneration = generation
        let keys = keys(instances: instances, filter: .all)
        await restoreCached(keys, generation: requestedGeneration)
        guard !Task.isCancelled, generation == requestedGeneration else { return }

        let client = client
        let finished = await withTaskGroup(of: (ListKey, Result<[ArtifactsLibraryItem], APIError>?).self) { group in
            for key in keys {
                group.addTask {
                    do {
                        let artifacts = key.isArtifact ? try await client.artifacts(key.instance) : nil
                        let docs = key.isArtifact ? nil : try await client.docs(key.instance)
                        let rows = ArtifactsLibrary.items(instance: key.instance, artifacts: artifacts, docs: docs)
                        return (key, .success(rows))
                    } catch {
                        return (key, APIError.from(error).map { .failure($0) })
                    }
                }
            }
            var finished = true
            for await (key, result) in group {
                guard !Task.isCancelled, generation == requestedGeneration else {
                    group.cancelAll()
                    return false
                }
                switch result {
                case .success(let rows):
                    replaceRows(rows, for: key)
                    listReads[key, default: ReadState()].succeed()
                case .failure(let failure):
                    listReads[key, default: ReadState()].fail(failure)
                case nil:
                    finished = false
                }
            }
            return finished
        }
        if finished, !Task.isCancelled, generation == requestedGeneration { loaded = true }
    }

    private func restoreCached(_ keys: [ListKey], generation requestedGeneration: Int) async {
        let client = client
        await withTaskGroup(of: (ListKey, [ArtifactsLibraryItem]).self) { group in
            for key in keys where listReads[key] == nil {
                group.addTask {
                    let artifacts = key.isArtifact
                        ? await client.cachedValue("/app/v1/artifacts/\(key.instance)", as: ArtifactsList.self)?.value : nil
                    let docs = key.isArtifact
                        ? nil : await client.cachedValue("/app/v1/docs/\(key.instance)", as: DocsList.self)?.value
                    return (key, ArtifactsLibrary.items(instance: key.instance, artifacts: artifacts, docs: docs))
                }
            }
            for await (key, rows) in group {
                guard !Task.isCancelled, generation == requestedGeneration else { return }
                if !rows.isEmpty { replaceRows(rows, for: key) }
            }
        }
    }

    private func replaceRows(_ rows: [ArtifactsLibraryItem], for key: ListKey) {
        let otherRows = items.filter { $0.instance != key.instance || $0.isArtifact != key.isArtifact }
        items = ArtifactsLibrary.merged([otherRows, rows])
    }
}
