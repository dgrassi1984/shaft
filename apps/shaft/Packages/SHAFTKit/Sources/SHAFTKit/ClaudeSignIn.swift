import Foundation
import Observation

/// Sign in to the paired server's Claude plan. The view owns the polling task so it can pause in the background.
@MainActor
@Observable
public final class ClaudeSignIn {
    public enum Phase: Equatable {
        case idle, starting, waiting(URL), checking, cancelling, confirmRestart, failed
    }

    public enum Problem: Equatable {
        case readPlan, start, invalidPage, progress, lost, code, cancel
        case server(String)
    }

    public private(set) var plan: ClaudePlanStatus?
    public private(set) var available = true
    public private(set) var phase: Phase = .idle
    public private(set) var problem: Problem?
    public private(set) var submitting = false
    public private(set) var codeSubmitted = false

    @ObservationIgnored private let client: APIClient
    @ObservationIgnored private var attempt = 0
    @ObservationIgnored private var polling = false

    public init(client: APIClient) {
        self.client = client
    }

    public var showsPanel: Bool { available && (plan != nil || problem != nil) }

    public var isPolling: Bool {
        switch phase {
        case .waiting, .checking: true
        default: false
        }
    }

    public func refresh() async {
        guard phase == .idle else { return }
        let current = attempt
        await readPlan(for: current)
        guard current == attempt, phase == .idle, available, !Task.isCancelled,
              let status = try? await client.claudeLogin() else { return }
        guard current == attempt, phase == .idle, !Task.isCancelled else { return }
        switch status.state {
        case .waiting:
            guard let url = status.url, Self.isAuthorizeURL(url) else { return }
            phase = .waiting(url)
        case .checking:
            phase = .checking
        case .none, .done, .failed:
            return
        }
        attempt += 1
        codeSubmitted = false
    }

    private func readPlan(for current: Int) async {
        do {
            let status = try await client.claudePlan()
            guard current == attempt, !Task.isCancelled else { return }
            plan = status
            available = true
            if problem == .readPlan { problem = nil }
        } catch {
            guard current == attempt, !Task.isCancelled else { return }
            if !hideIfUnsupported(error) { problem = .readPlan }
        }
    }

    /// Returns only a validated authorize URL. The caller opens it in the device's browser.
    public func start(restart: Bool = false) async -> URL? {
        guard available, !submitting,
              (restart ? phase == .confirmRestart : (phase == .idle || phase == .failed)) else { return nil }
        attempt += 1
        phase = .starting
        problem = nil
        codeSubmitted = false
        do {
            let url = try await client.startClaudeLogin(restart: restart)
            guard Self.isAuthorizeURL(url) else {
                fail(.invalidPage)
                return nil
            }
            phase = .waiting(url)
            return url
        } catch {
            if hideIfUnsupported(error) { return nil }
            if !restart, let api = APIError.from(error), api.status == 409 {
                if case .server = api { problem = .server(api.message) }
                phase = .confirmRestart
            } else if let api = error as? APIError, case .server = api {
                fail(.server(api.message))
            } else {
                fail(.start)
            }
            return nil
        }
    }

    public func dismissRestart() {
        guard phase == .confirmRestart else { return }
        // Keep the refusal visible after dismissing the confirmation.
        if problem == nil { problem = .start }
        phase = .failed
    }

    public func follow() async {
        while isPolling, !Task.isCancelled {
            await poll()
            guard isPolling else { return }
            do { try await Task.sleep(for: .seconds(2)) } catch { return }
        }
    }

    func poll() async {
        guard isPolling, !polling, !submitting, !Task.isCancelled else { return }
        polling = true
        defer { polling = false }
        let current = attempt
        do {
            let status = try await client.claudeLogin()
            guard current == attempt, isPolling, !Task.isCancelled else { return }
            if problem == .progress { problem = nil }
            switch status.state {
            case .waiting:
                guard let url = status.url, Self.isAuthorizeURL(url) else {
                    fail(.invalidPage)
                    return
                }
                phase = .waiting(url)
            case .checking:
                problem = nil
                phase = .checking
            case .done:
                problem = nil
                await readPlan(for: current)
                guard current == attempt, !Task.isCancelled else { return }
                phase = .idle
            case .failed:
                fail(status.error.map(Problem.server) ?? .start)
            case .none:
                fail(.lost)
            }
        } catch {
            guard current == attempt, isPolling, !Task.isCancelled, !hideIfUnsupported(error) else { return }
            if APIError.from(error)?.isRetryable == true {
                if problem == nil { problem = .progress }
            } else {
                fail(.progress)
            }
        }
    }

    public func submit(code: String) async {
        guard case .waiting = phase, !submitting, !codeSubmitted else { return }
        let trimmed = code.trimmingCharacters(in: .whitespacesAndNewlines)
        guard (1...1024).contains(trimmed.utf8.count),
              trimmed.utf8.allSatisfy({ (0x21...0x7e).contains($0) }),
              !trimmed.contains("sk-ant-oat") else {
            problem = .code
            return
        }
        submitting = true
        problem = nil
        defer { submitting = false }
        do {
            _ = try await client.submitClaudeLoginCode(trimmed)
            codeSubmitted = true
        } catch {
            // A refused POST can have raced a browser callback. Polling still determines the final result.
            if !hideIfUnsupported(error), case .waiting = phase { problem = .code }
        }
    }

    public func cancel() async {
        guard isPolling, !submitting else { return }
        let previous = phase
        attempt += 1
        phase = .cancelling
        problem = nil
        do {
            _ = try await client.cancelClaudeLogin()
            codeSubmitted = false
            // The token may already have been saved before the server processed DELETE.
            await readPlan(for: attempt)
            phase = .idle
        } catch {
            if !hideIfUnsupported(error) {
                phase = previous
                problem = .cancel
            }
        }
    }

    private func fail(_ problem: Problem) {
        self.problem = problem
        phase = .failed
    }

    private func hideIfUnsupported(_ error: any Error) -> Bool {
        guard APIError.from(error)?.status == 404 else { return false }
        available = false
        plan = nil
        problem = nil
        phase = .idle
        return true
    }

    private static func isAuthorizeURL(_ url: URL) -> Bool {
        url.scheme?.lowercased() == "https" && url.host()?.lowercased() == "claude.ai"
            && url.user == nil && url.password == nil
    }
}
