import AppIntents
import Foundation
import SHAFTKit

/// An instance as Shortcuts, the widgets and the controls name it. The app and the widget extension build this file.
struct InstanceEntity: AppEntity {
    static let typeDisplayRepresentation: TypeDisplayRepresentation = "SHAFT instance"
    static let defaultQuery = InstanceQuery()

    let id: String
    var displayRepresentation: DisplayRepresentation { DisplayRepresentation(title: "\(id)") }
}

struct InstanceQuery: EntityQuery {
    /// Its name is all an instance needs, so this asks no server: a widget set to one must not lose its choice while
    /// the Mac is off. An action on one that is gone is refused by the server.
    func entities(for identifiers: [String]) async throws -> [InstanceEntity] {
        identifiers.map(InstanceEntity.init(id:))
    }

    func suggestedEntities() async throws -> [InstanceEntity] {
        do {
            let client = try ShortcutServer.client()
            guard case .value(let response, _) = try await client.instances() else {
                throw ShortcutError("SHAFT did not return an instance list.")
            }
            return response.instances.map { InstanceEntity(id: $0.name) }
        } catch let error as APIError {
            throw ShortcutServer.error(error)
        }
    }
}

enum ShortcutServer {
    static func client() throws -> APIClient {
        guard let credential = try KeychainStore.forMainBundle().load() else { throw APIError.notPaired }
        return APIClient(credential: credential)
    }

    static func error(_ error: APIError) -> ShortcutError {
        if error.isUnpaired { return ShortcutError("Open SHAFT and pair it first") }
        return ShortcutError("\(error.message)")
    }
}

struct ShortcutError: LocalizedError, CustomLocalizedStringResourceConvertible {
    let localizedStringResource: LocalizedStringResource
    var errorDescription: String? { String(localized: localizedStringResource) }

    init(_ message: LocalizedStringResource) { localizedStringResource = message }
}
