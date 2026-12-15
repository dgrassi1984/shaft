import Foundation
import Observation
import SHAFTKit

/// The artifact open in each chat's side panel on this device.
@MainActor
@Observable
final class ThreadArtifacts {
    static let shared = ThreadArtifacts()
    private static let storageKey = "artifacts.threads"

    private var slugs: [String: [String: String]]
    private let defaults: UserDefaults

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        slugs = defaults.dictionary(forKey: Self.storageKey) as? [String: [String: String]] ?? [:]
    }

    func slug(_ instance: String, _ ref: ChatRef) -> String? {
        guard !ref.isEarlier else { return nil }
        return slugs[instance]?[ref.seenID ?? "current"]
    }

    func remember(_ instance: String, _ ref: ChatRef, slug: String?) {
        guard !ref.isEarlier else { return }
        let key = ref.seenID ?? "current"
        var threads = slugs[instance] ?? [:]
        guard threads[key] != slug else { return }
        threads[key] = slug
        save(threads, for: instance)
    }

    func forget(_ instance: String, slug: String) {
        guard let threads = slugs[instance], threads.values.contains(slug) else { return }
        save(threads.filter { $0.value != slug }, for: instance)
    }

    private func save(_ threads: [String: String], for instance: String) {
        slugs[instance] = threads.isEmpty ? nil : threads
        defaults.set(slugs, forKey: Self.storageKey)
    }
}

extension ServerCredential {
    /// Open in Browser's address (ArtifactBrowserButton): the web UI's Artifacts tab on this artifact. Nil for a Mac
    /// paired at its own loopback, which reaches /app/v1 only: the web pages answer on the tailnet alone.
    func artifactBrowserURL(instance: String, slug: String) -> URL? {
        guard !PairingLoss.isLoopback(baseURL) else { return nil }
        var parts = URLComponents()
        parts.path = "/i/\(instance)/artifacts"
        parts.queryItems = [URLQueryItem(name: "a", value: slug)]
        guard let path = parts.string else { return nil }
        return URL(string: path, relativeTo: baseURL)?.absoluteURL
    }
}
