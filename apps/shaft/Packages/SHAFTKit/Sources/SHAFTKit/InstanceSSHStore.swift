import Foundation
import Observation

@MainActor
@Observable
public final class InstanceSSHStore {
    public struct Review: Sendable {
        public let host: SSHHost
        public let scan: SSHScan
        fileprivate let storeID: UUID
    }

    public let instance: String
    public private(set) var hosts: [SSHHost]?
    public private(set) var unsupported = false
    public private(set) var loadError: String?
    public private(set) var busy = false

    @ObservationIgnored private let client: APIClient
    @ObservationIgnored private let storeID = UUID()
    @ObservationIgnored private var loadGeneration = 0

    public init(client: APIClient, instance: String) {
        self.client = client
        self.instance = instance
    }

    public func matches(client: APIClient, instance: String) -> Bool {
        self.client === client && self.instance == instance
    }

    public func load() async {
        guard !busy else { return }
        loadGeneration += 1
        let generation = loadGeneration
        do {
            let answer = try await client.sshHosts(instance)
            guard generation == loadGeneration, !Task.isCancelled else { return }
            show(answer)
        } catch {
            guard generation == loadGeneration, !Task.isCancelled, let failure = APIError.from(error) else { return }
            unsupported = failure.status == 404
            loadError = unsupported ? nil : failure.message
            if unsupported { hosts = nil }
        }
    }

    public func scan(host: String, port: Int) async throws -> SSHScan {
        try await client.scanSSHHost(instance, host: host, port: port)
    }

    public func add(label: String, user: String, scan: SSHScan) async throws -> SSHHost {
        let answer = try await change {
            try await client.addSSHHost(instance, label: label, host: scan.host, port: scan.port,
                                        user: user, hostKey: scan.hostKey)
        }
        return try host(answer.added, in: answer)
    }

    public func test(id: String) async throws -> SSHHost {
        let answer = try await change { try await client.testSSHHost(instance, id: id) }
        return try host(id, in: answer)
    }

    public func setMode(id: String, mode: SSHHost.Mode) async throws {
        _ = try await change { try await client.setSSHHostMode(instance, id: id, mode: mode) }
    }

    public func scanNewKey(for host: SSHHost) async throws -> Review {
        let scan = try await scan(host: host.host, port: host.port)
        return Review(host: host, scan: scan, storeID: storeID)
    }

    public func trust(_ review: Review) async throws {
        guard review.storeID == storeID,
              hosts?.contains(where: {
                  $0.id == review.host.id && $0.host == review.host.host && $0.port == review.host.port
                      && $0.fingerprint == review.host.fingerprint && $0.state == .hostKeyChanged
              }) == true else {
            throw APIError.decoding(path: "/app/v1/ssh", message: String(localized: "The host changed. Review it again."))
        }
        _ = try await change {
            try await client.trustSSHHost(instance, id: review.host.id, hostKey: review.scan.hostKey)
        }
    }

    public func remove(id: String) async throws {
        _ = try await change { try await client.removeSSHHost(instance, id: id) }
    }

    public func log(id: String) async throws -> [SSHRun] {
        try await client.sshHostLog(instance, id: id)
    }

    private func change(_ request: @MainActor () async throws -> SSHHosts) async throws -> SSHHosts {
        guard !busy else { throw CancellationError() }
        busy = true
        defer { busy = false }
        let answer = try await request()
        show(answer)
        return answer
    }

    private func show(_ answer: SSHHosts) {
        loadGeneration += 1
        hosts = answer.hosts
        unsupported = false
        loadError = nil
    }

    private func host(_ id: String?, in answer: SSHHosts) throws -> SSHHost {
        guard let host = answer.hosts.first(where: { $0.id == id }) else {
            throw APIError.decoding(path: "/app/v1/ssh", message: String(localized: "The answer did not include the host."))
        }
        return host
    }
}
