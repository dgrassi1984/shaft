import Foundation
import Observation
import SHAFTKit

@MainActor
@Observable
final class AddGoogleAccountModel {
    private let aliases: Set<String>
    private var editedAlias = false
    private(set) var clients: [String] = []
    private(set) var loaded = false
    private(set) var saving = false
    var client: String?
    var clientName = ""
    var address = "" {
        didSet {
            if !editedAlias { alias = Self.suggestion(for: address, used: aliases) }
        }
    }
    private(set) var alias = ""
    var error: String?
    var missing: [String]?

    init(aliases: Set<String>) {
        self.aliases = aliases
    }

    var email: String { address.trimmingCharacters(in: .whitespacesAndNewlines) }
    var validAddress: Bool {
        email.utf8.count <= 254 &&
            email.wholeMatch(of: #/[!-?A-~]+@(?:[A-Za-z0-9-]+\.)+[A-Za-z0-9-]+/#) != nil
    }
    var validAlias: Bool { Self.validName(alias) && alias != "clients" && !aliases.contains(alias) }
    var validClientName: Bool {
        Self.validName(clientName) && !clientName.hasSuffix("-web") && !clients.contains(clientName)
    }
    var canSignIn: Bool { client != nil && validAddress && validAlias && !saving }

    func editAlias(_ name: String) {
        editedAlias = true
        alias = name
    }

    func load(_ local: APIClient) async {
        error = nil
        do {
            let names = try await local.googleClients().clients
            guard !Task.isCancelled else { return }
            clients = names
            client = names.first
            clientName = Self.suggestion(for: "google", used: Set(names))
            loaded = true
        } catch {
            self.error = APIError.from(error)?.message
        }
    }

    func save(_ file: URL, local: APIClient) async {
        guard loaded, validClientName, !saving else { return }
        saving = true
        error = nil
        defer { saving = false }
        let name = clientName
        // Read at most the server's 64 KB limit plus one byte, and keep the JSON only for this request.
        let limit = 64 * 1024
        let text: String
        do {
            let handle = try FileHandle(forReadingFrom: file)
            defer { try? handle.close() }
            let data = try handle.read(upToCount: limit + 1) ?? Data()
            guard data.count <= limit, let decoded = String(data: data, encoding: .utf8) else {
                error = "Use the Desktop app client JSON from Google Cloud."
                return
            }
            text = decoded
        } catch {
            self.error = "SHAFT could not read that file."
            return
        }

        do {
            _ = try await local.saveGoogleClient(name, json: text)
            clients = (clients + [name]).sorted()
            client = name
            clientName = Self.suggestion(for: "google", used: Set(clients))
        } catch {
            self.error = APIError.from(error)?.message
        }
    }

    private static func validName(_ name: String) -> Bool {
        name.wholeMatch(of: #/[a-z][a-z0-9-]{0,30}/#) != nil
    }

    static func suggestion(for address: String, used: Set<String>) -> String {
        let local = address.components(separatedBy: "@")[0].lowercased()
        let parts = local.split { character in
            !("a"..."z").contains(character) && !("0"..."9").contains(character)
        }
        let stem = parts.joined(separator: "-")
        let base = stem.first.map { ("a"..."z").contains($0) } == true ? stem : "account"
        var name = String(base.prefix(31))
        var number = 2
        while name == "clients" || used.contains(name) {
            let suffix = "-\(number)"
            name = String(base.prefix(31 - suffix.count)) + suffix
            number += 1
        }
        return name
    }
}
