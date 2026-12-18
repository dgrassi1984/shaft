import Foundation
import Observation

/// Tracks artifacts and documents this device has reported as read so their "changed" dots clear immediately, stay clear
/// across in-flight list refreshes, and retry after network failures. Keyed by `SidebarPin.id`.
@MainActor
@Observable
public final class PageMarks {
    public enum Page: Sendable, Equatable, Hashable {
        case artifact(slug: String)
        case document(path: String)
    }

    private struct Pending {
        let instance: String
        let page: Page
        let version: String
    }

    @ObservationIgnored private let client: APIClient
    /// Observed so views hide the dot at once and ignore stale list responses at the same version.
    private var hidden: [String: String] = [:]
    @ObservationIgnored private var acknowledged: [String: String] = [:]
    @ObservationIgnored private var inFlight: [String: String] = [:]
    @ObservationIgnored private var pending: [String: Pending] = [:]
    @ObservationIgnored private var tasks: [String: Task<Void, Never>] = [:]

    public init(client: APIClient) {
        self.client = client
    }

    /// The `SidebarPin.id` for `page` on `instance`.
    public static func id(instance: String, page: Page) -> String {
        switch page {
        case .artifact(let slug): "\(instance)/\(slug)"
        case .document(let path): "\(instance)/doc:\(path)"
        }
    }

    /// Whether the dot shows for `id` at `version`, given the server's `changed` flag.
    public func isNew(id: String, version: String, changed: Bool) -> Bool {
        guard changed else { return false }
        return hidden[id] != version
    }

    public func isNew(_ pin: SidebarPin) -> Bool {
        isNew(id: pin.id, version: pin.version, changed: pin.changed)
    }

    public func isNew(_ instance: String, artifact: ArtifactEntry) -> Bool {
        isNew(id: Self.id(instance: instance, page: .artifact(slug: artifact.slug)),
              version: artifact.version, changed: artifact.changed)
    }

    public func isNew(_ instance: String, doc: DocEntry) -> Bool {
        isNew(id: Self.id(instance: instance, page: .document(path: doc.path)),
              version: doc.sha, changed: doc.changed)
    }

    /// Report `page` read at `version`. Hides the dot immediately; sends at most one POST per `id`+`version` once
    /// acknowledged; retries network failures on the next successful `InstancesStore.refresh()`; drops `seen: false`
    /// and `404` without surfacing an error.
    @discardableResult
    public func read(instance: String, page: Page, version: String) -> Task<Void, Never>? {
        guard !version.isEmpty else { return nil }
        let id = Self.id(instance: instance, page: page)
        if acknowledged[id] == version {
            if hidden[id] != version { hidden[id] = version }
            return nil
        }
        if inFlight[id] == version { return tasks[id] }

        tasks[id]?.cancel()
        pending.removeValue(forKey: id)
        hidden[id] = version
        inFlight[id] = version

        let task = Task<Void, Never> { [weak self] in
            await self?.send(id: id, instance: instance, page: page, version: version)
        }
        tasks[id] = task
        return task
    }

    @discardableResult
    public func read(instance: String, slug: String, version: String) -> Task<Void, Never>? {
        read(instance: instance, page: .artifact(slug: slug), version: version)
    }

    @discardableResult
    public func read(instance: String, path: String, sha: String) -> Task<Void, Never>? {
        read(instance: instance, page: .document(path: path), version: sha)
    }

    /// Retry every mark whose previous POST failed, once connectivity returns (`InstancesStore.refresh()`).
    public func retryPending() async {
        let items = Array(pending.values)
        guard !items.isEmpty else { return }
        var launched: [Task<Void, Never>] = []
        for item in items {
            let id = Self.id(instance: item.instance, page: item.page)
            guard inFlight[id] == nil, acknowledged[id] != item.version else { continue }
            if let task = read(instance: item.instance, page: item.page, version: item.version) {
                launched.append(task)
            }
        }
        for task in launched { await task.value }
    }

    private func send(id: String, instance: String, page: Page, version: String) async {
        do {
            let answer: PageSeenResponse
            switch page {
            case .artifact(let slug):
                answer = try await client.markArtifactSeen(instance, slug: slug, version: version)
            case .document(let path):
                answer = try await client.markDocSeen(instance, path: path, sha: version)
            }
            guard !Task.isCancelled, inFlight[id] == version else { return }
            inFlight.removeValue(forKey: id)
            tasks.removeValue(forKey: id)
            pending.removeValue(forKey: id)
            if answer.seen {
                acknowledged[id] = version
            } else if hidden[id] == version {
                hidden.removeValue(forKey: id)
            }
        } catch {
            guard !Task.isCancelled, inFlight[id] == version else { return }
            inFlight.removeValue(forKey: id)
            tasks.removeValue(forKey: id)
            if let apiError = APIError.from(error), apiError.status == 404 {
                pending.removeValue(forKey: id)
                if hidden[id] == version { hidden.removeValue(forKey: id) }
            } else {
                pending[id] = Pending(instance: instance, page: page, version: version)
            }
        }
    }
}
