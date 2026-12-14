#if os(macOS)
import Foundation
import Observation

/// One line of `shaft deploy TAG --json`: `{"step", "ok", "detail"[, "error"]}`, `"waiting": true` on a services step
/// that held back for an open conversation, `"restarted": [str]` on one that restarted services.
public struct DeployRow: Equatable, Sendable, Identifiable {
    public var step: String
    public var ok: Bool
    public var detail: String
    public var error: String?
    public var waiting: Bool
    public var restarted: [String]
    public var id: String { step }

    public init(step: String, ok: Bool, detail: String, error: String? = nil, waiting: Bool = false,
                restarted: [String] = []) {
        self.step = step
        self.ok = ok
        self.detail = detail
        self.error = error
        self.waiting = waiting
        self.restarted = restarted
    }

    static func parse(_ line: String) -> DeployRow? {
        guard let object = (try? JSONSerialization.jsonObject(with: Data(line.utf8))) as? [String: Any],
              let step = object["step"] as? String, let ok = object["ok"] as? Bool else { return nil }
        return DeployRow(step: step, ok: ok, detail: object["detail"] as? String ?? "", error: object["error"] as? String,
                         waiting: object["waiting"] as? Bool ?? false, restarted: object["restarted"] as? [String] ?? [])
    }
}

/// Where the paired server says it runs from (`GET /app/v1/version`'s `project`, loopback only).
public enum ServerLocation: Equatable, Sendable {
    case project(String)
    /// It answered without a `project`: a server before that field, or not reached over loopback.
    case notSaid
    case unreachable(String)

    /// Asked of the paired server: a server older than `/app/v1/version` (404) says nothing either.
    @MainActor
    public static func of(_ client: APIClient?) async -> ServerLocation {
        guard let client else { return .unreachable("This app is not paired.") }
        do {
            return try await client.version().project.map(ServerLocation.project) ?? .notSaid
        } catch {
            guard let error = APIError.from(error) else { return .unreachable("Cancelled.") }
            return error.status == 404 ? .notSaid : .unreachable(error.message)
        }
    }
}

/// The checkout this Mac's paired server was last seen to run from (`/app/v1/version`'s loopback `project`, matching
/// the updater's own): kept in the app's settings (a path, not a secret), so a deploy that left the web service down
/// can still be finished from the app after a relaunch.
public struct VerifiedCheckout {
    public var load: @MainActor () -> String?
    public var save: @MainActor (String?) -> Void

    public init(load: @escaping @MainActor () -> String?, save: @escaping @MainActor (String?) -> Void) {
        self.load = load
        self.save = save
    }

    @MainActor
    public static func userDefaults(key: String = "SHAFT.updateServer.verifiedCheckout") -> VerifiedCheckout {
        VerifiedCheckout(load: { UserDefaults.standard.string(forKey: key) },
                         save: { value in UserDefaults.standard.set(value, forKey: key) })
    }
}

/// Settings → Server → Update server (Mac) offers a newer release first, or an unfinished deploy if there is none.
/// Try again checks for a new offer and uses the earlier offer if the check fails. The check and deploy run in
/// `checkout` with the installed server's Python (`Installer.shaft`). The paired server must confirm that checkout.
/// If the server is down, a local check can offer to finish a deploy in the last confirmed checkout.
/// Each deploy step appears as it arrives. Closing Settings leaves the work running. `stop()` cancels it.
@MainActor
@Observable
public final class ServerUpdater {
    public enum Check: Equatable, Sendable {
        case idle
        case checking
        case upToDate(current: String)
        /// A newer deployable release takes precedence over an unfinished deploy.
        case available(latest: String, current: String)
        /// With no newer release offered, Finish retries `tag`. `step` is the first unfinished step.
        case incomplete(tag: String, step: String, current: String)
        /// The paired server runs from another checkout: it is updated from there, not by this app.
        case elsewhere(project: String)
        /// The paired server does not say which checkout it runs from: nothing is offered.
        case unverified
        /// The check could not complete.
        case failed(String)
    }

    public enum Phase: Equatable, Sendable {
        case idle
        case running
        /// The services step held back: who still has a conversation open. Retry runs `--services-only`.
        case waiting(String)
        case done
        /// The step's own error, or why the command failed.
        case failed(String)
    }

    public private(set) var check: Check = .idle
    public private(set) var phase: Phase = .idle
    public private(set) var rows: [DeployRow] = []
    private var updateProgress: String?
    /// The release being deployed, or the last one.
    public private(set) var tag: String?
    /// The web service is restarting under the app: its calls fail until it answers again.
    public private(set) var reconnecting = false
    /// After a deploy that ended well: the session reads the server again (its version, its services).
    @ObservationIgnored public var onFinished: (@MainActor () async -> Void)?

    public typealias Run = @MainActor (_ args: [String], _ onLine: (@Sendable (String) -> Void)?) async throws
        -> ProcessResult

    public let repository: URL
    /// The checkout `shaft` runs in (`~/SHAFT`).
    public let checkout: URL
    @ObservationIgnored private let run: Run
    @ObservationIgnored private let locate: @MainActor () async -> ServerLocation
    @ObservationIgnored private let verified: VerifiedCheckout
    @ObservationIgnored private let reachable: @MainActor () async -> Bool
    @ObservationIgnored private let sleep: @Sendable (Duration) async throws -> Void
    @ObservationIgnored private var generation = 0
    @ObservationIgnored private var task: Task<Void, Never>?
    /// How long (in 1 s tries) the app waits for the restarted web service to answer.
    public static let reconnectTries = 90

    public init(repository: URL, checkout: URL, run: @escaping Run,
                locate: @escaping @MainActor () async -> ServerLocation, verified: VerifiedCheckout,
                reachable: @escaping @MainActor () async -> Bool,
                sleep: @escaping @Sendable (Duration) async throws -> Void = { try await Task.sleep(for: $0) }) {
        self.repository = repository
        self.checkout = checkout
        self.run = run
        self.locate = locate
        self.verified = verified
        self.reachable = reachable
        self.sleep = sleep
    }

    /// The installed server's `shaft`, through the Installer (its Python, its environment).
    public convenience init(installer: Installer, locate: @escaping @MainActor () async -> ServerLocation,
                            verified: VerifiedCheckout = .userDefaults(),
                            reachable: @escaping @MainActor () async -> Bool) {
        self.init(repository: installer.configuration.repository, checkout: installer.configuration.server,
                  run: { [weak installer] args, onLine in
                      guard let installer else { throw CancellationError() }
                      return try await installer.shaft(args, onLine: onLine)
                  },
                  locate: locate, verified: verified, reachable: reachable)
    }

    public var isBusy: Bool { check == .checking || phase == .running }
    public var runningDetail: String { updateProgress ?? "Updating \(tag ?? "the server")…" }

    /// The release's page on GitHub: what it changes.
    public func releasePage(_ tag: String) -> URL {
        repository.appending(path: "releases/tag/\(tag)")
    }

    /// The work started last, for a caller (a test) that waits for it.
    public func finished() async { await task?.value }

    /// Stop what runs (the session went away): its command is ended and its answer dropped.
    public func stop() {
        generation &+= 1
        task?.cancel()
        task = nil
        if check == .checking { check = .idle }
        if phase == .running { phase = .idle }
        updateProgress = nil
        reconnecting = false
    }

    /// `shaft deploy --check --json`, once the paired server said it runs from `checkout`. Not while a deploy runs.
    public func checkForUpdate() {
        guard !isBusy else { return }
        let generation = self.generation
        check = .checking
        task = Task { [weak self] in
            guard let self, let answer = await self.lookForUpdate(run: generation),
                  generation == self.generation else { return }
            self.check = answer
        }
    }

    /// Deploy the offered release. After a failure, check again before deploying.
    public func update() {
        guard !isBusy else { return }
        switch check {
        case .available(let tag, _), .incomplete(let tag, _, _): start(tag, servicesOnly: false)
        default: return
        }
    }

    /// The same folder once every symlink is resolved (`/var` and `/private/var` are one).
    static func same(_ a: String, _ b: String) -> Bool {
        guard let a = Installer.canonical(a), let b = Installer.canonical(b) else { return false }
        return a == b
    }

    /// The services step again, after it waited for a conversation (`--services-only`).
    public func retryServices() {
        guard !isBusy, case .waiting = phase, let tag else { return }
        start(tag, servicesOnly: true)
    }

    /// Restart Now, for an update whose services step waited for a conversation: `shaft restart --json --force` from
    /// the updated checkout (the web service still running may predate `--force`), which cuts what is open, then the
    /// services step again, which finds every service current and verifies the release.
    public func restartNow() {
        guard !isBusy, case .waiting = phase, let tag else { return }
        generation &+= 1
        let run = generation
        phase = .running
        updateProgress = "Restarting every service now…"
        reconnecting = false
        task = Task { [weak self] in
            guard let self else { return }
            let failure: String?
            do {
                let result = try await self.run(["restart", "--json", "--force"], nil)
                let said = String(decoding: result.stdout, as: UTF8.self)
                let answer = (try? JSONSerialization.jsonObject(with: Data(said.utf8))) as? [String: Any]
                failure = result.status == 0 ? nil : (answer?["error"] as? String)
                    ?? String(decoding: result.stderr, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
            } catch {
                failure = Self.isCancellation(error) ? nil : Self.message(error)
                if Self.isCancellation(error), self.generation == run { self.phase = .idle; return }
            }
            guard self.generation == run else { return }
            self.updateProgress = nil
            if let failure {
                self.phase = .failed(failure.isEmpty ? "The restart failed." : failure)
                return
            }
            self.start(tag, servicesOnly: true)
        }
    }

    // MARK: -

    private func lookForUpdate(run: Int) async -> Check? {
        guard generation == run else { return nil }
        let located = await locate()
        guard generation == run else { return nil }
        var local = false
        switch located {
        case .unreachable(let why):
            // A deploy may have left the web service down. Use the last verified checkout for local recovery.
            guard let seen = verified.load(), Self.same(seen, checkout.path) else {
                return .failed(why + " This app has not seen the server run from \(checkout.path), so it "
                               + "offers no update until the server answers.")
            }
            local = true
        case .notSaid:
            return .unverified
        case .project(let project):
            guard Self.same(project, checkout.path) else {
                verified.save(nil)
                return .elsewhere(project: project)
            }
            verified.save(Installer.canonical(project) ?? project)
        }
        let answer: Check
        do {
            let result = try await self.run(["deploy", "--check"] + (local ? ["--local"] : []) + ["--json"], nil)
            answer = Self.checked(result)
        } catch {
            return Self.isCancellation(error) ? .idle : .failed(Self.message(error))
        }
        guard local else { return answer }
        switch answer {
        case .incomplete, .failed:
            return answer
        default:
            return .failed("The server does not answer, and no unfinished update is left to finish here: "
                           + "it must answer before anything else is offered.")
        }
    }

    private func start(_ tag: String, servicesOnly: Bool) {
        let recheck = if case .failed = phase { true } else { false }
        generation &+= 1
        let run = generation
        self.tag = tag
        rows = servicesOnly ? rows.filter { $0.step != "services" && $0.step != "verify" } : []
        phase = .running
        reconnecting = false
        task = Task { [weak self] in
            guard let self else { return }
            var target = tag
            if recheck {
                guard let answer = await self.lookForUpdate(run: run), self.generation == run else { return }
                switch answer {
                case .available(let offered, _), .incomplete(let offered, _, _):
                    self.check = answer
                    self.tag = offered
                    target = offered
                case .failed:
                    // Keep the earlier offer. Resuming a deploy can work without origin.
                    break
                case .upToDate(let current):
                    // Updated meanwhile: the screens that wait for the deploy to end read the server again.
                    self.check = answer
                    self.tag = current
                    self.phase = .done
                    await self.onFinished?()
                    return
                default:
                    self.check = answer
                    self.phase = .idle
                    return
                }
            }
            await self.deploy(target, servicesOnly: servicesOnly, run: run)
        }
    }

    private func deploy(_ tag: String, servicesOnly: Bool, run: Int) async {
        guard generation == run else { return }
        let (lines, sink) = AsyncStream.makeStream(of: String.self)
        let reader = Task { @MainActor [weak self] in
            var stray: [String] = []
            for await line in lines {
                // A stopped run's lines (still buffered, or handed over late by a reader thread) change nothing.
                guard let self, self.generation == run else { continue }
                if let row = DeployRow.parse(line) {
                    self.apply(row)
                } else if let object = (try? JSONSerialization.jsonObject(with: Data(line.utf8))) as? [String: Any],
                          object["progress"] as? String == "update", let detail = object["detail"] as? String {
                    self.updateProgress = detail
                } else if !line.isEmpty {
                    stray.append(line)
                }
            }
            return stray
        }
        let result: ProcessResult
        do {
            result = try await self.run(["deploy", tag, "--json"] + (servicesOnly ? ["--services-only"] : []),
                                        { sink.yield($0) })
        } catch {
            sink.finish()
            _ = await reader.value
            guard generation == run else { return }
            updateProgress = nil
            reconnecting = false
            phase = Self.isCancellation(error) ? .idle : .failed(Self.message(error))
            return
        }
        sink.finish()
        let stray = await reader.value
        guard generation == run else { return }
        updateProgress = nil
        if let refused = rows.first(where: { !$0.ok }) {
            reconnecting = false
            let said = refused.detail.isEmpty ? "shaft deploy: \(refused.step) failed" : refused.detail
            phase = .failed(refused.error ?? said)
            return
        }
        guard result.succeeded else {
            reconnecting = false
            let said = ([result.said] + stray).filter { !$0.isEmpty }.joined(separator: "\n")
            phase = .failed("shaft deploy failed (exit \(result.status))" + (said.isEmpty ? "." : ": \(said)"))
            return
        }
        if let services = rows.last, services.step == "services", services.waiting {
            phase = .waiting(services.detail)
            return
        }
        guard rows.last?.step == "verify" else {
            reconnecting = false
            phase = .failed("shaft deploy ended without its verify step"
                            + (stray.isEmpty ? "." : ": " + stray.joined(separator: "\n")))
            return
        }
        if reconnecting {
            guard await reconnect(run: run) else { return }
        }
        phase = .done
        check = .upToDate(current: tag)
        await onFinished?()
    }

    private func apply(_ row: DeployRow) {
        if let at = rows.firstIndex(where: { $0.step == row.step }) { rows[at] = row } else { rows.append(row) }
        if row.step == "update" { updateProgress = nil }
        if !row.restarted.isEmpty { reconnecting = true }
    }

    /// Until the restarted web service answers again. False: it did not (said), or the run was stopped.
    private func reconnect(run: Int) async -> Bool {
        for _ in 0..<Self.reconnectTries {
            if await reachable() {
                guard generation == run else { return false }
                reconnecting = false
                return true
            }
            guard generation == run else { return false }
            do { try await sleep(.seconds(1)) } catch { return false }
            guard generation == run else { return false }
        }
        reconnecting = false
        phase = .failed("The server was updated, but it has not answered since its restart (\(Self.reconnectTries) s). "
                        + "Its log (~/SHAFT/.supervisor/com.shaft.web.log) says why.")
        return false
    }

    static func checked(_ r: ProcessResult) -> Check {
        let line = String(decoding: r.stdout, as: UTF8.self).split(separator: "\n").last.map(String.init) ?? ""
        let object = (try? JSONSerialization.jsonObject(with: Data(line.utf8))) as? [String: Any]
        if let object, object["ok"] as? Bool == false {
            return .failed(object["error"] as? String ?? "shaft deploy --check refused without saying why.")
        }
        guard r.succeeded, let object, object["ok"] as? Bool == true, let current = object["current"] as? String else {
            let said = r.said
            return .failed("shaft deploy --check failed (exit \(r.status))" + (said.isEmpty ? "." : ": \(said)"))
        }
        if let latest = object["latest"] as? String { return .available(latest: latest, current: current) }
        if let tag = object["incomplete"] as? String {
            return .incomplete(tag: tag, step: object["incomplete_step"] as? String ?? "", current: current)
        }
        return .upToDate(current: current)
    }

    private static func isCancellation(_ error: any Error) -> Bool {
        error is CancellationError || Task.isCancelled
    }

    private static func message(_ error: any Error) -> String {
        (error as? InstallError)?.message ?? error.localizedDescription
    }
}
#endif
