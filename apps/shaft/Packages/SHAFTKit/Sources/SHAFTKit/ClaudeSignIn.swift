import Foundation
import Observation

/// Read the paired server's Claude plan and sign in through its verified loopback connection.
@MainActor
@Observable
public final class ClaudeSignIn {
    public enum Phase: Equatable {
        case elsewhere, idle, starting, waiting(URL), checking, cancelling, confirmRestart, failed
    }

    public enum Problem: Equatable {
        case readPlan, start, invalidPage, progress, lost, code, cancel
        case server(String)
    }

    public private(set) var plan: ClaudePlanStatus?
    public private(set) var available = true
    public private(set) var phase: Phase
    public private(set) var problem: Problem?
    public private(set) var submitting = false
    public private(set) var codeSubmitted = false

    @ObservationIgnored private let client: APIClient
    @ObservationIgnored private let locate: (@MainActor () async -> APIClient?)?
    private var loginClient: APIClient?
    @ObservationIgnored private var attempt = 0
    @ObservationIgnored private var polling = false

    public convenience init(client: APIClient) {
        #if os(macOS)
        self.init(client: client, locate: {
            if PairingLoss.isLoopback(client.credential.baseURL) { return client }
            return await LocalServer.loopback(credential: client.credential, client: client, transport: client.session)
        })
        #else
        self.init(client: client, locate: nil)
        #endif
    }

    init(client: APIClient, locate: (@MainActor () async -> APIClient?)?) {
        self.client = client
        self.locate = locate
        phase = locate == nil ? .elsewhere : .idle
    }

    public var showsPanel: Bool { available && (plan != nil || visibleProblem != nil) }
    public var canSignIn: Bool { loginClient != nil }

    public var visibleProblem: Problem? {
        if phase == .elsewhere && problem != .readPlan { return nil }
        return problem
    }

    public var isPolling: Bool {
        switch phase {
        case .waiting, .checking: true
        default: false
        }
    }

    public func refresh() async {
        guard phase == .idle || phase == .elsewhere else { return }
        let current = attempt
        await readPlan(for: current)
        // "elsewhere" is asked again: the server on this Mac may only have been restarting.
        guard let locate, current == attempt, phase == .idle || phase == .elsewhere,
              available, plan != nil, !Task.isCancelled else { return }
        let local = await locate()
        guard current == attempt, phase == .idle || phase == .elsewhere, !Task.isCancelled else { return }
        guard let local else {
            moveElsewhere()
            return
        }
        loginClient = local
        phase = .idle
        let status: ClaudeLoginStatus
        do {
            status = try await local.claudeLogin()
        } catch {
            if current == attempt, phase == .idle, !Task.isCancelled { _ = handleLocalOnly(error) }
            return
        }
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
        let local: APIClient?
        if let loginClient { local = loginClient } else { local = await locate?() }
        guard let local else {
            moveElsewhere()
            return nil
        }
        loginClient = local
        do {
            let url = try await local.startClaudeLogin(restart: restart)
            guard Self.isAuthorizeURL(url) else {
                fail(.invalidPage)
                return nil
            }
            phase = .waiting(url)
            return url
        } catch {
            if handleLocalOnly(error) || hideIfUnsupported(error) { return nil }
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
        guard let loginClient, isPolling, !polling, !submitting, !Task.isCancelled else { return }
        polling = true
        defer { polling = false }
        let current = attempt
        do {
            let status = try await loginClient.claudeLogin()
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
            guard current == attempt, isPolling, !Task.isCancelled else { return }
            if handleLocalOnly(error) || hideIfUnsupported(error) { return }
            if APIError.from(error)?.isRetryable == true {
                if problem == nil { problem = .progress }
            } else {
                fail(.progress)
            }
        }
    }

    public func submit(code: String) async {
        guard let loginClient, case .waiting = phase, !submitting, !codeSubmitted else { return }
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
            _ = try await loginClient.submitClaudeLoginCode(trimmed)
            codeSubmitted = true
        } catch {
            // A refused POST can have raced a browser callback. Polling still determines the final result.
            if !handleLocalOnly(error), !hideIfUnsupported(error), case .waiting = phase { problem = .code }
        }
    }

    public func cancel() async {
        guard let loginClient, isPolling, !submitting else { return }
        let previous = phase
        attempt += 1
        phase = .cancelling
        problem = nil
        do {
            _ = try await loginClient.cancelClaudeLogin()
            codeSubmitted = false
            // The token may already have been saved before the server processed DELETE.
            await readPlan(for: attempt)
            phase = .idle
        } catch {
            if !handleLocalOnly(error), !hideIfUnsupported(error) {
                phase = previous
                problem = .cancel
            }
        }
    }

    private func fail(_ problem: Problem) {
        self.problem = problem
        phase = .failed
    }

    private func moveElsewhere() {
        loginClient = nil
        if problem != .readPlan { problem = nil }
        codeSubmitted = false
        phase = .elsewhere
    }

    private func handleLocalOnly(_ error: any Error) -> Bool {
        guard let api = APIError.from(error), api.status == 403, api.code == "local_only" else { return false }
        moveElsewhere()
        return true
    }

    private func hideIfUnsupported(_ error: any Error) -> Bool {
        guard APIError.from(error)?.status == 404 else { return false }
        available = false
        plan = nil
        problem = nil
        if phase != .elsewhere { phase = .idle }
        return true
    }

    private static func isAuthorizeURL(_ url: URL) -> Bool {
        url.scheme?.lowercased() == "https" && url.host()?.lowercased() == "claude.ai"
            && url.user == nil && url.password == nil
    }
}
