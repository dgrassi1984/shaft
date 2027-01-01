import AppIntents
import Foundation
import SHAFTKit

struct ArtifactEntity: AppEntity {
    static let typeDisplayRepresentation: TypeDisplayRepresentation = "Artifact or document"
    static let defaultQuery = ArtifactQuery()

    let id: String
    let title: String
    let subtitle: String

    var displayRepresentation: DisplayRepresentation {
        DisplayRepresentation(title: "\(title)", subtitle: "\(subtitle)")
    }

    init(ref: WidgetPageRef, title: String, duplicate: Bool = false) {
        id = ref.id
        self.title = title
        let kind = ref.pin.kind == .artifact ? "Artifact" : "Document"
        let location = duplicate ? ref.pin.path ?? ref.pin.slug : ref.instance
        subtitle = "\(kind) · \(location)"
    }

    init(unrecognizedID: String) {
        id = unrecognizedID
        title = unrecognizedID
        subtitle = ""
    }
}

struct ArtifactQuery: EntityStringQuery {
    func entities(for identifiers: [String]) async throws -> [ArtifactEntity] {
        let loader = try? WidgetLoader.forExtension()
        return identifiers.map { id in
            guard let ref = WidgetPageRef(id: id) else { return ArtifactEntity(unrecognizedID: id) }
            return ArtifactEntity(ref: ref, title: loader?.keptPage(ref)?.title ?? ref.pin.title)
        }
    }

    func suggestedEntities() async throws -> IntentItemCollection<ArtifactEntity> {
        try await choices(matching: "")
    }

    func entities(matching string: String) async throws -> IntentItemCollection<ArtifactEntity> {
        try await choices(matching: string.trimmingCharacters(in: .whitespacesAndNewlines))
    }

    private func choices(matching query: String) async throws -> IntentItemCollection<ArtifactEntity> {
        do {
            guard let credential = try KeychainStore.forMainBundle().load() else { throw APIError.notPaired }
            let client = APIClient(credential: credential, session: WidgetLoader.session)
            guard case .value(let list, _) = try await client.instances() else {
                throw ShortcutError("SHAFT did not return an instance list.")
            }
            let instances = list.instances.map(\.name) + (list.paused ?? []).map(\.name)
            let pins = list.sidebarPins ?? list.pins ?? []
            return try await withThrowingTaskGroup(of: (String, [ArtifactEntity]).self) { group in
                for instance in instances {
                    group.addTask {
                        (instance, try await Self.pages(instance, client: client, pins: pins, matching: query))
                    }
                }
                var byInstance: [String: [ArtifactEntity]] = [:]
                var failure: (any Error)?
                while let result = await group.nextResult() {
                    switch result {
                    case .success(let (instance, pages)): byInstance[instance] = pages
                    case .failure(let error): failure = error
                    }
                }
                if byInstance.isEmpty, let failure { throw failure }
                return IntentItemCollection(sections: instances.compactMap { instance in
                    guard let pages = byInstance[instance], !pages.isEmpty else { return nil }
                    return IntentItemSection("\(instance)", items: pages)
                })
            }
        } catch let error as APIError {
            throw ShortcutServer.error(error)
        }
    }

    private static func pages(_ instance: String, client: APIClient, pins: [SidebarPin],
                              matching query: String) async throws -> [ArtifactEntity] {
        async let artifacts = client.artifacts(instance)
        async let documents = client.docs(instance)
        var artifactList: ArtifactsList?
        var failure: (any Error)?
        do { artifactList = try await artifacts } catch { failure = error }
        let docList: DocsList?
        do { docList = try await documents } catch {
            if artifactList == nil { throw failure ?? error }
            docList = nil
        }

        let rows = ArtifactsLibrary.items(instance: instance, artifacts: artifactList, docs: docList)
        let pinned = Set(pins.map(\.id)
                         + (artifactList?.artifacts ?? []).filter { $0.pinned == true }.map { "\(instance)/\($0.slug)" }
                         + (docList?.docs ?? []).filter { $0.pinned == true }.map { "\(instance)/doc:\($0.path)" })
        let titles = Dictionary(grouping: rows, by: { $0.title.lowercased() })
        return rows.sorted { a, b in
            if pinned.contains(a.id) != pinned.contains(b.id) { return pinned.contains(a.id) }
            let order = a.title.localizedStandardCompare(b.title)
            return order == .orderedSame ? a.id < b.id : order == .orderedAscending
        }.compactMap { row in
            guard query.isEmpty || row.title.localizedStandardContains(query)
                    || instance.localizedStandardContains(query),
                  let ref = WidgetPageRef(id: row.id) else { return nil }
            return ArtifactEntity(ref: ref, title: row.title, duplicate: titles[row.title.lowercased(), default: []].count > 1)
        }
    }
}
