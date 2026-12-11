import Foundation
import Observation
import SHAFTKit

/// Which version of each artifact this device last showed, per instance: an artifact whose version moved since (or a
/// new one) is "changed" — a dot on the side panel's Artifacts segment and on its row. Per device, as read marks on the
/// web are per browser; nothing of it is on the server. The first list an instance shows here is taken as seen, so a
/// first launch marks nothing.
@MainActor
@Observable
final class ArtifactsSeen {
    static let shared = ArtifactsSeen()
    static let storageKey = "artifacts.seen"

    private var seen: [String: [String: String]]
    private let defaults: UserDefaults

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        seen = defaults.dictionary(forKey: Self.storageKey) as? [String: [String: String]] ?? [:]
    }

    func changed(_ instance: String, _ entry: ArtifactEntry) -> Bool {
        changed(instance, slug: entry.slug, version: entry.version)
    }

    func changed(_ instance: String, slug: String, version: String) -> Bool {
        guard let versions = seen[instance] else { return false }
        return versions[slug] != version
    }

    func anyChanged(_ instance: String, _ entries: [ArtifactEntry]) -> Bool {
        entries.contains { changed(instance, $0) }
    }

    /// The artifact was on screen at this version.
    func mark(_ instance: String, slug: String, version: String) {
        guard seen[instance]?[slug] != version else { return }
        seen[instance, default: [:]][slug] = version
        save()
    }

    /// The first list this device has for the instance: all of it counts as seen.
    func baseline(_ instance: String, _ entries: [ArtifactEntry]) {
        guard seen[instance] == nil, !entries.isEmpty else { return }
        seen[instance] = Dictionary(entries.map { ($0.slug, $0.version) }, uniquingKeysWith: { a, _ in a })
        save()
    }

    func forget(_ instance: String, slug: String) {
        if seen[instance]?.removeValue(forKey: slug) != nil { save() }
    }

    private func save() { defaults.set(seen, forKey: Self.storageKey) }
}
