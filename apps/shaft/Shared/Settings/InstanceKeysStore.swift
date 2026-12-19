import Foundation
import Observation
import SHAFTKit

/// An instance's stored keys (`GET|POST /app/v1/keys/<instance>`, `POST /app/v1/keys/<instance>/delete`).
/// Holds metadata only: a typed secret value lives solely in `InstanceKeyForm` and is never stored here,
/// logged, put in an error, or persisted in UserDefaults.
@MainActor
@Observable
final class InstanceKeysStore {
    enum Outcome: Equatable {
        case saved(String)
        case exists(String)
        case failed(String)
    }

    static let newerServerMessage = "This needs a newer SHAFT server."

    let instance: String
    private(set) var keys: [InstanceKey]?
    private(set) var loading = false
    private(set) var loadError: String?
    private(set) var unsupported = false
    private(set) var saving = false
    private(set) var deleting: String?
    private(set) var outcome: Outcome?
    private(set) var deleteError: String?

    @ObservationIgnored private let client: APIClient
    @ObservationIgnored private var loadGeneration = 0

    init(client: APIClient, instance: String) {
        self.client = client
        self.instance = instance
    }

    func load() async {
        loadGeneration += 1
        let generation = loadGeneration
        loading = true
        defer { if generation == loadGeneration { loading = false } }
        do {
            let answer = try await client.instanceKeys(instance)
            guard generation == loadGeneration else { return }
            keys = answer.keys
            loadError = nil
            unsupported = false
        } catch {
            guard generation == loadGeneration, !APIError.isCancellation(error) else { return }
            let failure = APIError.from(error)
            if failure?.status == 404 {
                unsupported = true
                loadError = Self.newerServerMessage
            } else {
                unsupported = false
                loadError = failure?.message ?? error.localizedDescription
            }
        }
    }

    @discardableResult
    func save(name: String, value: String, hosts: [String], header: String? = nil, scheme: String? = nil,
              replace: Bool = false) async -> Outcome {
        guard !saving else { return .failed("Another save is already running.") }
        saving = true
        outcome = nil
        defer { saving = false }
        do {
            let answer = try await client.setInstanceKey(instance, name: name, value: value, hosts: hosts,
                                                         header: header, scheme: scheme, replace: replace)
            show(answer)
            let result = Outcome.saved(name)
            outcome = result
            return result
        } catch {
            guard !APIError.isCancellation(error) else { return .failed("Cancelled.") }
            let failure = APIError.from(error)
            let result: Outcome
            if failure?.code == "exists" {
                result = .exists(failure?.message ?? "A key named \(name) already exists.")
            } else if failure?.status == 404 {
                result = .failed(Self.newerServerMessage)
            } else {
                result = .failed(failure?.message ?? error.localizedDescription)
            }
            outcome = result
            return result
        }
    }

    @discardableResult
    func delete(name: String) async -> Bool {
        guard deleting == nil, !saving else { return false }
        deleting = name
        deleteError = nil
        defer { deleting = nil }
        do {
            let answer = try await client.deleteInstanceKey(instance, name: name)
            show(answer)
            return true
        } catch {
            if !APIError.isCancellation(error) {
                deleteError = APIError.from(error)?.message ?? error.localizedDescription
            }
            return false
        }
    }

    /// The list a change answered with: newer than any load still on its way, which is dropped.
    private func show(_ answer: InstanceKeys) {
        loadGeneration += 1
        loading = false
        keys = answer.keys
        loadError = nil
        unsupported = false
    }

    func clearDeleteError() {
        deleteError = nil
    }
}

/// Form state for the Add / Replace Key sheet. Owns the typed secret value and clears it on success, cancel, and close.
@MainActor
@Observable
final class InstanceKeyForm {
    var name: String
    var value = ""
    var hostsText: String
    var header: String
    var scheme: String
    let isReplacing: Bool
    private(set) var existingConflict: String?
    private(set) var error: String?

    init(replacing key: InstanceKey? = nil) {
        if let key {
            name = key.name
            hostsText = key.hosts.joined(separator: ", ")
            header = key.header
            scheme = key.scheme
            isReplacing = true
        } else {
            name = ""
            hostsText = ""
            header = "Authorization"
            scheme = "Bearer"
            isReplacing = false
        }
    }

    var trimmedName: String {
        name.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    var parsedHosts: [String] {
        Self.parseHosts(hostsText)
    }

    var hasCustomAdvanced: Bool {
        header != "Authorization" || scheme != "Bearer"
    }

    func canSave(saving: Bool) -> Bool {
        !saving
            && !trimmedName.isEmpty
            && !value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            && !parsedHosts.isEmpty
    }

    func nameDidChange() {
        existingConflict = nil
    }

    func clearSecret() {
        value = ""
    }

    func cancel() {
        value = ""
        existingConflict = nil
        error = nil
    }

    @discardableResult
    func submit(to store: InstanceKeysStore, replace: Bool = false) async -> Bool {
        guard canSave(saving: store.saving) else { return false }
        error = nil
        if replace { existingConflict = nil }
        let trimmedHeader = header.trimmingCharacters(in: .whitespacesAndNewlines)
        let trimmedScheme = scheme.trimmingCharacters(in: .whitespacesAndNewlines)
        let trimmedValue = value.trimmingCharacters(in: .whitespacesAndNewlines)
        let result = await store.save(
            name: trimmedName,
            value: trimmedValue,
            hosts: parsedHosts,
            header: trimmedHeader.isEmpty ? nil : trimmedHeader,
            scheme: trimmedScheme,
            replace: isReplacing || replace
        )
        switch result {
        case .saved:
            value = ""
            existingConflict = nil
            error = nil
            return true
        case .exists(let message):
            existingConflict = message
            error = nil
            return false
        case .failed(let message):
            error = message
            existingConflict = nil
            return false
        }
    }

    static func parseHosts(_ text: String) -> [String] {
        var separators = CharacterSet.whitespacesAndNewlines
        separators.insert(charactersIn: ",")
        return text.components(separatedBy: separators).filter { !$0.isEmpty }
    }

    /// Formats the server's `created` string (ISO-8601 with or without offset) for display.
    static func formatCreated(_ raw: String?) -> String? {
        guard let raw, !raw.isEmpty else { return nil }
        if let stamped = SHAFTJSON.parseStamp(raw) {
            return stamped.formatted(date: .abbreviated, time: .shortened)
        }
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.timeZone = .current
        for format in ["yyyy-MM-dd'T'HH:mm:ss.SSSSSS", "yyyy-MM-dd'T'HH:mm:ss", "yyyy-MM-dd HH:mm:ss"] {
            formatter.dateFormat = format
            if let date = formatter.date(from: raw) {
                return date.formatted(date: .abbreviated, time: .shortened)
            }
        }
        return raw
    }
}
