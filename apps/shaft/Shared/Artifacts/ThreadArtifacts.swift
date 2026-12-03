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
        slugs[instance] = threads.isEmpty ? nil : threads
        defaults.set(slugs, forKey: Self.storageKey)
    }
}
