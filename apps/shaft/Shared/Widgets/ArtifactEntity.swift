import AppIntents
import Foundation
import SHAFTKit

struct ArtifactEntity: AppEntity {
    static let typeDisplayRepresentation: TypeDisplayRepresentation = TypeDisplayRepresentation(
        name: LocalizedStringResource("Artifact or document", table: "ArtifactWidget"))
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
        let kind = ref.pin.kind == .artifact ? String(localized: "Artifact", table: "ArtifactWidget")
            : String(localized: "Document", table: "ArtifactWidget")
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
            return try await withThrowingTaskGroup(of: PageChoices.self) { group in
                for instance in instances {
                    group.addTask {
                        await Self.pages(instance, client: client, pins: pins, matching: query)
                    }
                }
                var byInstance: [String: PageChoices] = [:]
                for try await pages in group {
                    byInstance[pages.instance] = pages
                }
                let choices = instances.compactMap { byInstance[$0] }
                if choices.allSatisfy({ $0.failure != nil }), let failure = choices.first?.failure {
                    throw failure
                }
                let missing = choices.compactMap(\.missing).joined(separator: ", ")
                let shown = choices.filter { !$0.items.isEmpty }
                if shown.isEmpty, !missing.isEmpty { throw ShortcutError(LocalizedStringResource("Did not load: \(missing).", table: "ArtifactWidget")) }
                // iOS hides a section without rows, so what is missing goes on the first one it shows.
                return IntentItemCollection(sections: shown.enumerated().map { index, choice in
                    let title = index == 0 && !missing.isEmpty
                        ? String(localized: "\(choice.instance) · did not load: \(missing)", table: "ArtifactWidget") : choice.instance
                    return IntentItemSection("\(title)", items: choice.items)
                })
            }
        } catch let error as APIError {
            throw ShortcutServer.error(error)
        }
    }

    private typealias PageChoices = (instance: String, items: [ArtifactEntity], missing: String?, failure: (any Error)?)

    private static func pages(_ instance: String, client: APIClient, pins: [SidebarPin],
                              matching query: String) async -> PageChoices {
        async let artifacts = client.artifacts(instance)
        async let documents = client.docs(instance)
        var artifactList: ArtifactsList?
        var failure: (any Error)?
        do { artifactList = try await artifacts } catch { failure = error }
        let docList: DocsList?
        do { docList = try await documents } catch {
            if artifactList == nil { return (instance, [], instance, failure ?? error) }
            docList = nil
        }

        let rows = ArtifactsLibrary.items(instance: instance, artifacts: artifactList, docs: docList)
        let pinned = Set(pins.map(\.id)
                         + (artifactList?.artifacts ?? []).filter { $0.pinned == true }.map { "\(instance)/\($0.slug)" }
                         + (docList?.docs ?? []).filter { $0.pinned == true }.map { "\(instance)/doc:\($0.path)" })
        let titles = Dictionary(grouping: rows, by: { $0.title.lowercased() })
        let items: [ArtifactEntity] = rows.sorted { a, b in
            if pinned.contains(a.id) != pinned.contains(b.id) { return pinned.contains(a.id) }
            let order = a.title.localizedStandardCompare(b.title)
            return order == .orderedSame ? a.id < b.id : order == .orderedAscending
        }.compactMap { row in
            guard query.isEmpty || row.title.localizedStandardContains(query)
                    || instance.localizedStandardContains(query),
                  let ref = WidgetPageRef(id: row.id) else { return nil }
            return ArtifactEntity(ref: ref, title: row.title, duplicate: titles[row.title.lowercased(), default: []].count > 1)
        }
        let missing: String? = switch (artifactList, docList) {
        case (nil, _): String(localized: "\(instance) artifacts", table: "ArtifactWidget")
        case (_, nil): String(localized: "\(instance) documents", table: "ArtifactWidget")
        default: nil
        }
        return (instance, items, missing, nil)
    }
}
