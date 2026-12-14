import Foundation
import Observation

/// One restart for the paired session. The task belongs to the store, so closing either view leaves it running.
@MainActor
@Observable
public final class ServerRestarter {
    public enum Phase: Sendable, Equatable {
        case idle
        case running
        case done
        case failed(String)
    }

    /// Returns false when this device cannot restart the paired server locally.
    public typealias LocalFallback = @MainActor () async throws -> Bool

    public private(set) var phase: Phase = .idle
    public private(set) var completions = 0

    @ObservationIgnored private let client: APIClient
    @ObservationIgnored private weak var owner: InstancesStore?
    @ObservationIgnored private let sleep: @Sendable (Duration) async throws -> Void
    @ObservationIgnored private let now: @Sendable () -> Date
    @ObservationIgnored private var task: Task<Void, Never>?

    public init(client: APIClient,
                sleep: @escaping @Sendable (Duration) async throws -> Void = { try await Task.sleep(for: $0) },
                now: @escaping @Sendable () -> Date = { Date() }) {
        self.client = client
        self.sleep = sleep
        self.now = now
    }

    func attach(to owner: InstancesStore) { self.owner = owner }

    /// `force`: Restart Now (§15.2). A server too old for it is not restarted locally instead: that would wait again.
    public func start(localFallback: LocalFallback? = nil, force: Bool = false) {
        guard phase != .running else { return }
        phase = .running
        task = Task { [weak self] in await self?.restart(localFallback: force ? nil : localFallback, force: force) }
    }

    public func finished() async { await task?.value }

    /// Release notes can still be shown when the status route is absent or temporarily unreachable.
    public func status() async -> ServerRestart? {
        do {
            return try await client.serverRestart()
        } catch {
            if let error = APIError.from(error), error.isUnpaired { owner?.report(error) }
            return nil
        }
    }

    /// Restart Now's confirmation: what a forced restart would interrupt, read fresh from the server. nil, with the
    /// phase saying why, when the server did not answer or predates Restart Now.
    public func openWork() async -> OpenWork? {
        guard phase != .running else { return nil }
        let status: ServerRestart
        do {
            status = try await client.serverRestart(timeout: 15, open: true)
        } catch {
            if let error = APIError.from(error), error.isUnpaired { owner?.report(error) }
            phase = .failed("The server did not say what is open: try again.")
            return nil
        }
        guard let open = status.open else {
            phase = .failed("This server cannot restart now: update it first, then Restart Now.")
            return nil
        }
        return open
    }

    private func restart(localFallback: LocalFallback?, force: Bool) async {
        do {
            let initial: ServerRestart
            do {
                initial = try await client.restartServer(force: force)
            } catch let error as APIError where error.status == 404 && error.code == "not_found" {
                if try await localFallback?() == true {
                    complete()
                } else {
                    phase = .failed("This server is too old to restart from here. On its Mac, run shaft web restart, "
                                    + "or update it in Settings → Services.")
                }
                return
            }
            try await poll(oldPID: initial.pid)
        } catch let APIError.server(status, refusal) where status == 409 && refusal.code == "busy" {
            phase = .failed(refusal.message)
        } catch {
            guard let error = APIError.from(error) else {
                phase = .idle
                return
            }
            phase = .failed(error.message)
            if error.isUnpaired { owner?.report(error) }
        }
    }

    private func poll(oldPID: Int) async throws {
        let deadline = now().addingTimeInterval(90)
        while now() < deadline {
            try await sleep(.seconds(min(1, max(0, deadline.timeIntervalSince(now())))))
            let remaining = deadline.timeIntervalSince(now())
            guard remaining > 0 else { break }
            let answer: ServerRestart
            do {
                answer = try await client.serverRestart(timeout: min(15, remaining))
            } catch let error as APIError where error.isRetryable {
                // The old web process can disappear before its replacement starts answering.
                continue
            }
            guard now() < deadline else { break }
            if answer.state == "failed" {
                phase = .failed(answer.error ?? "The server could not restart.")
                return
            }
            if answer.state == "done", answer.pid != oldPID {
                complete()
                return
            }
        }
        phase = .failed("The server restart could not be confirmed within 90 seconds.")
    }

    private func complete() {
        completions += 1
        phase = .done
    }
}
