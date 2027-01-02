#if os(macOS)
import CryptoKit
import Foundation
import IOKit
import LocalAuthentication
import Observation

@MainActor @Observable
public final class MacCommandHost {
    public enum Availability: Equatable, Sendable {
        case unpaired, checking, available, serverIsHere, oldServer
    }

    public struct Run: Codable, Sendable, Equatable, Identifiable {
        public enum State: String, Codable, Sendable {
            case running, done, stopped, timedOut, tooMuchOutput, failed, interrupted
        }

        public let id: String
        public let instance: String
        public let command: String
        public let input: String
        public let mode: MacCommandMode
        public let started: Date
        public var state: State
        public var exit: Int?
        public var seconds: Double?
        /// Its shell, to end it at the next launch when SHAFT itself was killed while it ran.
        var process: ProcessIdentity?
    }

    public struct Configuration {
        let store: any MacCommandRecordStore
        let historyFile: URL
        let runner: any MacCommandRunning
        let isServerHere: @MainActor (APIClient) async -> Bool
        let machineHash: @MainActor () throws -> String
        let macName: @MainActor () -> String
        let confirm: @MainActor (String) async throws -> Void
        let sleep: @MainActor (Duration) async throws -> Void

        @MainActor public static func live() -> Self {
            let folder = URL.applicationSupportDirectory.appending(path: "SHAFT", directoryHint: .isDirectory)
            return Self(
                store: KeychainMacCommandStore(),
                historyFile: folder.appending(path: "mac-commands.json"),
                runner: MacCommandRunner(),
                isServerHere: { await LocalServer.isThisMac($0) },
                machineHash: {
                    let service = IOServiceGetMatchingService(
                        kIOMainPortDefault, IOServiceMatching("IOPlatformExpertDevice"))
                    guard service != 0 else { throw Trouble("This Mac's hardware ID is unavailable.") }
                    defer { IOObjectRelease(service) }
                    guard let uuid = IORegistryEntryCreateCFProperty(service, "IOPlatformUUID" as CFString,
                                                                     kCFAllocatorDefault, 0)?.takeRetainedValue()
                            as? String, !uuid.isEmpty else {
                        throw Trouble("This Mac's hardware ID is unavailable.")
                    }
                    return MacCommandHex.encode(Data(SHA256.hash(data: Data(("shaft-mac:" + uuid).utf8))))
                },
                macName: { Foundation.Host.current().localizedName ?? "Mac" },
                confirm: { reason in
                    let context = LAContext()
                    defer { context.invalidate() }
                    let authenticated = try await withCheckedThrowingContinuation {
                        (continuation: CheckedContinuation<Bool, any Error>) in
                        context.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: reason) { success, error in
                            if let error {
                                continuation.resume(throwing: error)
                            } else {
                                continuation.resume(returning: success)
                            }
                        }
                    }
                    guard authenticated else {
                        throw Trouble("The change was declined.")
                    }
                },
                sleep: { try await Task.sleep(for: $0) }
            )
        }

        #if DEBUG
        /// A dev run against a fixture server on this same Mac: its record and history stay in `folder`, it counts as
        /// another Mac, and it asks for no Touch ID.
        @MainActor public static func dev(_ folder: URL) -> Self {
            Self(store: FileMacCommandStore(url: folder.appending(path: "mac-commands-record.json")),
                 historyFile: folder.appending(path: "mac-commands.json"), runner: MacCommandRunner(),
                 isServerHere: { _ in false },
                 machineHash: { MacCommandHex.encode(Data(SHA256.hash(data: Data("dev".utf8)))) },
                 macName: { "Example Mac" }, confirm: { _ in }, sleep: { try await Task.sleep(for: $0) })
        }
        #endif
    }

    public private(set) var availability: Availability = .unpaired
    public private(set) var isOn = false
    public private(set) var macName: String
    public private(set) var grants: [String: MacCommandMode] = [:]
    public private(set) var isConnected = false
    public private(set) var problem: String?
    public private(set) var runs: [Run] = []
    public var running: [Run] { activeRuns }

    @ObservationIgnored private let configuration: Configuration
    @ObservationIgnored private let history: MacCommandHistory
    @ObservationIgnored private var client: APIClient?
    @ObservationIgnored private var record: MacCommandRecord?
    @ObservationIgnored private var relay: Task<Void, Never>?
    @ObservationIgnored private var pairing = UUID()
    @ObservationIgnored private var revision = UUID()
    private var activeRuns: [Run] = []
    @ObservationIgnored private var registration: (id: UUID, task: Task<MacCommandRegistrationReply, any Error>)?
    /// A choice is being made: the operator confirms it, or the server is told.
    public private(set) var isChanging = false
    @ObservationIgnored private var pollProblem: String?
    @ObservationIgnored private var offDelivery: Task<Void, Never>?
    @ObservationIgnored private var closed = false
    @ObservationIgnored private var jobs: [String: UUID] = [:]

    public init(configuration: Configuration) {
        self.configuration = configuration
        macName = configuration.macName()
        history = MacCommandHistory(file: configuration.historyFile)
        do {
            runs = try Self.recent(history.load())
            let interrupted = runs.contains { $0.state == .running }
            configuration.runner.endLeftovers(runs.filter { $0.state == .running }.compactMap(\.process))
            for index in runs.indices where runs[index].state == .running {
                runs[index].state = .interrupted
            }
            if interrupted { try history.save(runs) }
        } catch {
            problem = error.localizedDescription
        }
    }

    public func observe(_ client: APIClient?) {
        guard !closed, self.client !== client else { return }
        relay?.cancel()
        relay = nil
        offDelivery?.cancel()
        offDelivery = nil
        pairing = UUID()
        revision = UUID()
        terminateJobs()
        self.client = client
        publish(nil)
        isConnected = false
        problem = nil
        availability = client == nil ? .unpaired : .checking
        guard let client else { return }
        let pairing = pairing
        relay = Task { [weak self] in await self?.check(client, pairing: pairing) }
    }

    /// One instance's choice, on top of what this Mac has at this moment; `nil` takes it away.
    public func choose(_ mode: MacCommandMode?, for instance: String) async throws {
        var next = grants
        next[instance] = mode
        try await set(next)
    }

    func set(_ grants: [String: MacCommandMode]) async throws {
        if grants.isEmpty {
            await turnOff()
            return
        }
        guard !closed, availability == .available, let client else { throw Trouble("Mac commands are unavailable.") }
        guard !isChanging, record?.pendingOff == nil else { throw Trouble("Wait for the previous change to finish.") }
        guard grants.keys.allSatisfy({ !$0.isEmpty }) else { throw Trouble("An instance name is empty.") }
        guard grants != self.grants else { return }

        let old = record
        let name = old?.name ?? Self.sendable(configuration.macName())
        let revision = revision
        let pairing = pairing
        isChanging = true
        defer {
            isChanging = false
            restartRelay()
        }
        let widens = old == nil || grants.contains { instance, mode in
            self.grants[instance] == nil || (self.grants[instance] == .ask && mode == .free)
        }
        let machine = try registrationMachine()
        if widens {
            // macOS writes it after "SHAFT is trying to".
            try await configuration.confirm("let instances run commands on this Mac")
            guard self.revision == revision, self.pairing == pairing, record == old, !closed else {
                throw CancellationError()
            }
        }

        relay?.cancel()
        relay = nil
        let secret = try old?.secret ?? MacCommandRecord.randomBytes()
        if var narrowed = old {
            narrowed.grants = Self.intersect(narrowed.grants, with: grants.mapValues(\.rawValue))
            if narrowed.grants != old?.grants {
                narrowed.pendingGrants = true
                try keepNarrower(narrowed)
            }
        }
        let reply: MacCommandRegistrationReply
        do {
            if widens {
                let body = MacCommandRegistration(name: name, machine: machine, secret: MacCommandHex.encode(secret),
                                                  grants: grants, id: old?.id ?? "",
                                                  held: old?.grants ?? [:])
                reply = try await register(client: client, revision: revision) {
                    try await client.registerMacCommands(body)
                }
            } else {
                reply = try await register(client: client, revision: revision) {
                    try await client.narrowMacCommands(grants)
                }
            }
        } catch {
            if self.revision == revision, self.pairing == pairing {
                changeFailed(error)
                if record?.grants.isEmpty == true { turnOffHere(tellServer: true) }
            }
            throw error
        }
        guard self.revision == revision, self.pairing == pairing, !closed else {
            // An off or a pairing change won while the server was registering this Mac.
            if self.pairing != pairing || record?.pendingOff == nil {
                try? await client.turnOffRemoteMac(id: reply.id)
            }
            throw CancellationError()
        }

        if !widens, reply.id == old?.id, reply.grants.isEmpty {     // what was kept is gone on the server
            turnOffHere(tellServer: false)
            return
        }
        let saved = MacCommandRecord(device: client.credential.device,
                                     origin: LocalFiles.serverOrigin(client.credential.baseURL),
                                     id: reply.id, name: reply.name, secret: secret,
                                     grants: Self.intersect(grants, with: reply.grants))
        guard Self.validID(reply.id), old == nil || old?.id == reply.id, !saved.grants.isEmpty else {
            publish(saved)
            turnOffHere(tellServer: Self.validID(reply.id))
            throw Trouble("The server returned an invalid Mac registration.")
        }
        do {
            try configuration.store.save(saved)
            publish(saved)
            problem = nil
        } catch {
            publish(saved)
            turnOffHere(tellServer: true)
            problem = error.localizedDescription
            throw error
        }
    }

    public func turnOff() async {
        turnOffHere(tellServer: true)
        restartRelay()
        if !isChanging, let client { await deliverOff(client, pairing: pairing) }
    }

    public func stop(_ id: Run.ID) {
        configuration.runner.stop(id)
    }

    public func stopEverything() async { await turnOff() }

    public func clearHistory() {
        let kept = running
        do {
            try history.save(kept)
            runs = kept
        } catch {
            problem = error.localizedDescription
        }
    }

    public func shutDown() {
        closed = true
        revision = UUID()
        relay?.cancel()
        offDelivery?.cancel()
        terminateJobs()
        configuration.runner.waitUntilEnded()
        isConnected = false
    }

    private func check(_ client: APIClient, pairing: UUID) async {
        let here = await configuration.isServerHere(client)
        guard self.pairing == pairing, !Task.isCancelled, !closed else { return }
        if here {
            availability = .serverIsHere
            deleteRecord()
            return
        }
        // A server that does not know of this answers 404. One that cannot be reached now is taken to know: a choice made
        // before goes on, and a new one says what went wrong.
        while await isOld(client) {
            guard self.pairing == pairing, !Task.isCancelled, !closed else { return }
            availability = .oldServer
            do { try await configuration.sleep(.seconds(600)) } catch { return }
        }
        guard self.pairing == pairing, !Task.isCancelled, !closed else { return }
        availability = .available
        do {
            if let stored = try configuration.store.load() {
                if stored.matches(client), Self.validID(stored.id), stored.secret.count == 32,
                   stored.pendingOff == nil || stored.pendingOff == stored.id {
                    publish(stored)
                    if stored.grants.isEmpty && stored.pendingOff == nil { turnOffHere(tellServer: true) }
                } else {
                    deleteRecord()
                }
            }
        } catch {
            problem = error.localizedDescription
        }
        restartRelay()
    }

    /// Off here, and asked again until the server is updated.
    private func serverIsOld(_ client: APIClient) {
        turnOffHere(tellServer: false)
        availability = .oldServer
        let pairing = pairing
        relay = Task { [weak self] in await self?.check(client, pairing: pairing) }
    }

    private func isOld(_ client: APIClient) async -> Bool {
        do {
            _ = try await client.remoteMacs()
            return false
        } catch {
            return APIError.from(error)?.status == 404
        }
    }

    private func restartRelay() {
        guard !closed, !isChanging, availability == .available, let client else { return }
        relay?.cancel()
        relay = nil
        guard isOn || record?.pendingOff != nil else { return }
        let pairing = pairing
        relay = Task { [weak self] in await self?.poll(client, pairing: pairing) }
    }

    private func poll(_ client: APIClient, pairing: UUID) async {
        var delay = 1
        while self.pairing == pairing, !Task.isCancelled, !closed, let snapshot = record {
            do {
                if snapshot.pendingOff != nil {
                    await deliverOff(client, pairing: pairing)
                    if record?.pendingOff == nil { return }
                    throw Trouble("The server has not acknowledged turning off Mac commands.")
                }
                guard !snapshot.grants.isEmpty else { return }
                if snapshot.pendingGrants {
                    try await deliverNarrowing(snapshot, client: client)
                    try Task.checkCancellation()
                    continue
                }
                let nonce = try MacCommandHex.encode(MacCommandRecord.randomBytes())
                let work = try await client.macCommandWork(nonce: nonce)
                try Task.checkCancellation()
                guard self.pairing == pairing, self.record == snapshot else { return }
                isConnected = true
                guard work.id == snapshot.id else { throw Trouble("The server returned work for a different Mac.") }
                if let envelope = work.request {
                    let request = MacCommandGate.verify(envelope, nonce: nonce, record: snapshot)
                    try reconcile(snapshot, with: work.grants)
                    switch request {
                    case .failure(.signature): throw Trouble("A command had an invalid signature.")
                    case .failure(.nonce): throw Trouble("A command did not belong to this poll.")
                    default: receive(request, client: client, pairing: pairing)
                    }
                } else {
                    try reconcile(snapshot, with: work.grants)
                }
                delay = 1
                if problem == pollProblem { problem = nil }
                pollProblem = nil
            } catch {
                guard self.pairing == pairing, !Task.isCancelled, !closed else { return }
                let failure = APIError.from(error)
                if failure?.status == 401 || failure?.status == 409 && record?.pendingOff == nil {
                    turnOffHere(tellServer: false)
                    return
                }
                if failure?.status == 404 {
                    serverIsOld(client)
                    return
                }
                if let failure, case .transport = failure, !(error is Trouble) { isConnected = false }
                problem = error.localizedDescription
                pollProblem = problem
                do { try await configuration.sleep(.seconds(delay)) } catch { return }
                delay = min(delay * 2, 30)
            }
        }
    }

    private func receive(_ request: Result<MacCommandGate.Run, MacCommandGate.Refusal>,
                         client: APIClient, pairing: UUID) {
        switch request {
        case .success(let request):
            start(request, client: client, pairing: pairing)
        case .failure(.notAllowed(let id)):
            send(.init(id: id, error: .notAllowed, message: "This instance is not allowed to run this command."),
                 client: client, pairing: pairing)
        case .failure(.invalid(let id)):
            let message = "The server sent an invalid command request."
            problem = message
            if let id { send(.init(id: id, error: .invalid, message: message), client: client, pairing: pairing) }
        case .failure(.signature), .failure(.nonce):
            break
        }
    }

    private func start(_ request: MacCommandGate.Run, client: APIClient, pairing: UUID) {
        func refuse(_ code: MacCommandAnswer.Code, _ message: String) {
            send(.init(id: request.id, error: code, message: message), client: client, pairing: pairing)
        }
        guard isOn else { refuse(.off, "Mac commands are off."); return }
        guard jobs.count < 4 else { refuse(.busy, "Four commands are already running."); return }
        guard !runs.contains(where: { $0.id == request.id }), jobs[request.id] == nil else {
            refuse(.invalid, "This command was already received.")
            return
        }
        // The current grant, durable history and synchronous spawn share one main actor turn.
        guard request.allowed(by: grants) else { refuse(.notAllowed, "This grant was removed."); return }
        var run = Run(id: request.id, instance: request.instance, command: request.command,
                      input: Self.listed(request.input), mode: request.mode, started: Date(), state: .running)
        let next = Self.recent([run] + runs)
        do {
            try history.save(next)
            runs = next
        } catch {
            problem = error.localizedDescription
            refuse(.failed, "Could not write Mac command history.")
            return
        }
        do {
            let task = try configuration.runner.start(request)
            let job = UUID()
            jobs[request.id] = job
            run.process = configuration.runner.process(of: request.id)
            activeRuns.insert(run, at: 0)
            runs[0] = run
            do { try history.save(runs) } catch { problem = error.localizedDescription }
            Task { [weak self] in
                let result = await task.result
                guard let self, self.jobs[request.id] == job else { return }
                self.jobs.removeValue(forKey: request.id)
                let answer = self.finish(request.id, result: result, started: true)
                self.send(answer, client: client, pairing: pairing)
            }
        } catch {
            send(finish(request.id, result: .failure(error), started: false), client: client, pairing: pairing)
        }
    }

    private func finish(_ id: String, result: Result<MacCommandResult, any Error>,
                        started: Bool) -> MacCommandAnswer {
        activeRuns.removeAll { $0.id == id }
        let answer: MacCommandAnswer
        if let index = runs.firstIndex(where: { $0.id == id }) {
            switch result {
            case .success(let result):
                runs[index].state = switch result.stopped {
                case .none: .done
                case .timeout: .timedOut
                case .output: .tooMuchOutput
                case .operatorStop: .stopped
                }
                runs[index].exit = result.exit
                runs[index].seconds = result.seconds
            case .failure: runs[index].state = started ? .interrupted : .failed
            }
            do { try history.save(runs) } catch { problem = error.localizedDescription }
        }
        switch result {
        case .success(let result): answer = .init(id: id, result: result)
        case .failure(let error):
            problem = error.localizedDescription
            // `failed` tells the instance that nothing ran, and it may run it again.
            answer = .init(id: id, error: started ? .unknown : .failed, message: error.localizedDescription)
        }
        return answer
    }

    private func send(_ answer: MacCommandAnswer, client: APIClient, pairing: UUID) {
        Task { [weak self] in
            let deadline = ContinuousClock.now + .seconds(60)
            while let self, self.pairing == pairing, !self.closed {
                let remaining = (deadline - .now).components
                let seconds = Double(remaining.seconds) + Double(remaining.attoseconds) / 1e18
                guard seconds > 0 else { return }
                do {
                    try await client.answerMacCommand(answer, timeout: min(15, seconds))
                    return
                } catch {
                    guard self.pairing == pairing, !self.closed, let failure = APIError.from(error),
                          failure.status != 409 else { return }
                    self.problem = failure.message
                    guard failure.isRetryable else { return }
                    let delay = deadline - .now
                    guard delay > .zero else { return }
                    do { try await self.configuration.sleep(min(.seconds(1), delay)) } catch { return }
                }
            }
        }
    }

    private func deliverNarrowing(_ snapshot: MacCommandRecord, client: APIClient) async throws {
        let reply = try await register(client: client, revision: revision) {
            try await client.narrowMacCommands(snapshot.grants)
        }
        try Task.checkCancellation()
        guard record == snapshot else { return }
        guard reply.id == snapshot.id else { throw Trouble("The server returned a different Mac ID.") }
        var narrowed = snapshot
        narrowed.name = reply.name
        narrowed.grants = Self.intersect(snapshot.grants, with: reply.grants)
        narrowed.pendingGrants = false
        try keepNarrower(narrowed)
        if narrowed.grants.isEmpty { turnOffHere(tellServer: true) }
    }

    // Finish a change already sent before sending another for the same device.
    private func register(client: APIClient, revision: UUID,
                          _ send: @escaping @Sendable () async throws -> MacCommandRegistrationReply)
        async throws -> MacCommandRegistrationReply {
        while let previous = registration {
            _ = await previous.task.result
            if registration?.id == previous.id { registration = nil }
        }
        try Task.checkCancellation()
        guard self.revision == revision, self.client === client, !closed else { throw CancellationError() }
        let id = UUID()
        let task = Task { try await send() }
        registration = (id, task)
        defer { if registration?.id == id { registration = nil } }
        return try await task.value
    }

    private func reconcile(_ snapshot: MacCommandRecord, with server: [String: String]) throws {
        var narrowed = snapshot
        narrowed.grants = Self.intersect(snapshot.grants, with: server)
        // The server has more than this Mac allows, as when its answer to a change was lost: it is told.
        narrowed.pendingGrants = snapshot.pendingGrants || server != narrowed.grants.mapValues(\.rawValue)
        if narrowed.grants.isEmpty {
            turnOffHere(tellServer: true)
        } else if narrowed != snapshot {
            try keepNarrower(narrowed)
        }
    }

    private static func intersect(_ local: [String: MacCommandMode],
                                  with server: [String: String]) -> [String: MacCommandMode] {
        local.reduce(into: [:]) { kept, grant in
            guard let remote = server[grant.key].flatMap(MacCommandMode.init(rawValue:)) else { return }
            kept[grant.key] = remote == .ask ? .ask : grant.value
        }
    }

    private func keepNarrower(_ next: MacCommandRecord) throws {
        for instance in grants.keys where next.grants[instance] == nil {
            configuration.runner.stop(instance: instance)
        }
        publish(next)
        do {
            try configuration.store.save(next)
        } catch {
            turnOffHere(tellServer: true)
            problem = error.localizedDescription
            throw error
        }
    }

    private func turnOffHere(tellServer: Bool) {
        revision = UUID()
        isConnected = false
        let previous = record
        publish(nil)
        configuration.runner.shutDown()
        if tellServer, var previous {
            previous.grants = [:]
            previous.pendingGrants = false
            previous.pendingOff = previous.id
            publish(previous)
            do {
                try configuration.store.save(previous)
            } catch {
                let saveError = error.localizedDescription
                do {
                    try configuration.store.delete()
                    problem = saveError
                } catch {
                    problem = "Could not persist turning off Mac commands. " + error.localizedDescription
                }
            }
        } else if previous != nil {
            deleteRecord()
        }
    }

    private func deliverOff(_ client: APIClient, pairing: UUID) async {
        guard !isChanging, self.pairing == pairing, let id = record?.pendingOff else { return }
        if let offDelivery {
            await offDelivery.value
            return
        }
        let delivery = Task { [weak self] in
            guard let self else { return }
            defer { if self.pairing == pairing { self.offDelivery = nil } }
            if let registration = self.registration { _ = await registration.task.result }
            guard self.pairing == pairing, !Task.isCancelled, self.record?.pendingOff == id else { return }
            do {
                try await client.turnOffRemoteMac(id: id)
                guard self.pairing == pairing, !Task.isCancelled, self.record?.pendingOff == id else { return }
                self.deleteRecord()
            } catch {
                guard self.pairing == pairing, !Task.isCancelled else { return }
                if APIError.from(error)?.status == 401 {    // unpaired: nothing is kept for this Mac there
                    self.deleteRecord()
                } else {
                    self.problem = error.localizedDescription
                }
            }
        }
        offDelivery = delivery
        await delivery.value
    }

    private func terminateJobs() {
        configuration.runner.shutDown()
        jobs.removeAll()
        guard !activeRuns.isEmpty else { return }
        activeRuns.removeAll()
        for index in runs.indices where runs[index].state == .running { runs[index].state = .stopped }
        do { try history.save(runs) } catch { problem = error.localizedDescription }
    }

    private func deleteRecord() {
        publish(nil)
        do { try configuration.store.delete() } catch { problem = error.localizedDescription }
    }

    private func publish(_ record: MacCommandRecord?) {
        self.record = record
        grants = record?.pendingOff == nil ? record?.grants ?? [:] : [:]
        macName = record?.name ?? configuration.macName()
        isOn = !grants.isEmpty
    }

    private func changeFailed(_ error: any Error) {
        problem = error.localizedDescription
        let failure = APIError.from(error)
        switch failure?.status {
        case 404:
            if let client { serverIsOld(client) }
        case 401:       // unpaired
            turnOffHere(tellServer: false)
        case 409:       // `off`: turned off from another device meanwhile
            if failure?.code == "this_mac" { availability = .serverIsHere }
            turnOffHere(tellServer: false)
        default:
            break
        }
    }

    private func registrationMachine() throws -> String {
        let machine = try configuration.machineHash()
        guard MacCommandHex.decode(machine, count: 32) != nil else {
            throw Trouble("The Mac's hardware ID is invalid.")
        }
        return machine
    }

    /// The computer's name as the server takes it.
    private static func sendable(_ name: String) -> String {
        let kept = String(String.UnicodeScalarView(name.unicodeScalars.filter(isPrintable).prefix(60)))
            .trimmingCharacters(in: .whitespaces)
        return kept.isEmpty ? "Mac" : kept
    }

    /// The list's latest 200, and any older one that still runs: its process is found again through it.
    static func recent(_ runs: [Run]) -> [Run] {
        runs.enumerated().filter { $0.offset < 200 || $0.element.state == .running }.map(\.element)
    }

    /// The input as the list keeps it: its start, and how much is left out.
    private static func listed(_ input: String) -> String {
        let limit = 4000
        return input.count <= limit ? input : input.prefix(limit) + "\n… (\(input.count - limit) more characters)"
    }

    private static func isPrintable(_ scalar: Unicode.Scalar) -> Bool {
        if scalar == " " { return true }
        switch scalar.properties.generalCategory {
        case .control, .format, .surrogate, .privateUse, .unassigned, .spaceSeparator, .lineSeparator,
             .paragraphSeparator: return false
        default: return true
        }
    }

    private static func validID(_ id: String) -> Bool {
        id.hasPrefix("m-") && MacCommandHex.decode(String(id.dropFirst(2)), count: 4) != nil
    }

    private struct Trouble: LocalizedError {
        let errorDescription: String?
        init(_ message: String) { errorDescription = message }
    }
}
#endif
