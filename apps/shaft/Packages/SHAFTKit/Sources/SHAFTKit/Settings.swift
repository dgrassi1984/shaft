import Foundation
import Observation

@Observable
@MainActor
public final class InstanceSettingsStore {
    public let instance: String
    public private(set) var settings: InstanceSettings?
    public private(set) var loadError: APIError?
    public private(set) var saving: SettingField?
    public private(set) var notice: String?
    public private(set) var saveError: String?
    public private(set) var unsupported = false
    /// The Usage pane; nil until loaded. `usageMissing`: a server older than the usage route.
    public private(set) var usage: InstanceUsage?
    public private(set) var usageError: String?
    public private(set) var usageMissing = false
    public private(set) var usageRead = ReadState()
    /// A text setting's edit not yet saved, and why it was refused: kept by the store, not the row, so moving to
    /// another pane of the settings (which drops the row) keeps both on screen when the pane comes back.
    public var drafts: [SettingField: String] = [:]
    public var inputErrors: [SettingField: String] = [:]

    @ObservationIgnored private let client: APIClient
    @ObservationIgnored private weak var owner: InstancesStore?
    @ObservationIgnored private var pausing = false
    /// Moves on when a change is answered: a read begun before it is older than what is shown.
    @ObservationIgnored private var settingsRevision = 0
    @ObservationIgnored private var usageGeneration = 0
    @ObservationIgnored private var usageModel: [String?] = []

    private var usageModelKey: [String?] { [settings?.model.value, settings?.model.backend] }

    init(instance: String, owner: InstancesStore) {
        self.instance = instance
        self.owner = owner
        self.client = owner.client
    }

    public func load() async {
        let revision = settingsRevision
        do {
            let answer = try await client.settings(instance)
            guard revision == settingsRevision else { return }
            settings = answer
            loadError = nil
            unsupported = false
        } catch {
            guard let error = APIError.from(error), revision == settingsRevision else { return }
            loadError = error
            unsupported = error.status == 404
            if error.isUnpaired { owner?.report(error) }
        }
    }

    public func loadUsage() async {
        let model = settings?.model.value
        let key = usageModelKey
        // The settings arriving is not a change of model: the figures shown from the disk stay.
        if usageGeneration > 0, usageModel != key, usageModel != [nil, nil] {
            usage = nil
            usageError = nil
            usageMissing = false
            usageRead.reset()
        }
        usageModel = key
        usageGeneration += 1
        let request = usageGeneration
        if request == 1 {
            await client.restoreCached("/app/v1/usage/\(instance)", as: InstanceUsage.self,
                                       if: { usage == nil && usageGeneration == request && key == usageModelKey }) { value, _ in
                if model == nil || value.model == model { usage = value }
            }
        }
        guard !Task.isCancelled, request == usageGeneration, key == usageModelKey else { return }
        do {
            let answer = try await client.usage(instance)
            guard request == usageGeneration, !Task.isCancelled, key == usageModelKey else { return }
            usage = answer
            usageError = nil
            usageMissing = false
            usageRead.succeed()
        } catch {
            guard let error = APIError.from(error) else { return }
            guard request == usageGeneration, !Task.isCancelled, key == usageModelKey else { return }
            // A server before the usage route answers "Nothing at /app/v1/usage/…": the section is left out, not failed.
            usageMissing = error.status == 404 && error.message.contains("Nothing at")
            usageError = usageMissing ? nil : error.message
            usageRead.fail(error)
            if error.isUnpaired { owner?.report(error) }
        }
    }

    @discardableResult
    public func save(_ field: SettingField, value: SettingValue) async -> Bool {
        guard saving == nil, !pausing, let settings else { return false }
        saving = field
        saveError = nil
        notice = nil
        defer { saving = nil }
        do {
            let answer = try await client.saveSetting(instance, field: field, value: value,
                                                       expect: settings.value(for: field))
            self.settings = answer.settings
            settingsRevision += 1
            unsupported = false
            loadError = nil
            let applies = answer.applies == "next run" ? "Applies from the next run" : "Applies now"
            notice = ((answer.notes ?? []) + [applies]).joined(separator: " · ")
            return true
        } catch {
            guard let error = APIError.from(error) else { return false }
            if case .server(_, let body) = error, body.code == "stale" {
                if let fresh = body.settings {
                    self.settings = fresh
                    settingsRevision += 1
                }
                saveError = "This setting changed elsewhere. Review the current value before saving again."
            } else {
                saveError = error.message
            }
            unsupported = error.status == 404
            if error.isUnpaired { owner?.report(error) }
            return false
        }
    }

    public func setPaused(_ paused: Bool) async {
        guard !pausing, saving == nil else { return }
        pausing = true
        saveError = nil
        notice = nil
        defer { pausing = false }
        do {
            settings = try await client.setPaused(instance, paused: paused)
            settingsRevision += 1
            unsupported = false
            loadError = nil
            notice = "Applies now"
        } catch {
            guard let error = APIError.from(error) else { return }
            saveError = error.message
            unsupported = error.status == 404
            if error.isUnpaired { owner?.report(error) }
        }
    }
}

@Observable
@MainActor
public final class ServicesStore {
    public private(set) var services: [ServiceStatus] = []
    public private(set) var servicesRead = ReadState()
    public private(set) var serverVersion: String?
    public private(set) var loadError: APIError?
    public private(set) var unsupported = false
    public private(set) var restarting: Set<String> = []
    public private(set) var outcome: [String: RestartOutcome] = [:]

    @ObservationIgnored private let client: APIClient
    @ObservationIgnored private weak var owner: InstancesStore?
    @ObservationIgnored private let sleep: @Sendable (Duration) async throws -> Void
    @ObservationIgnored private let now: @Sendable () -> Date
    @ObservationIgnored private var watchers: [String: Task<Void, Never>] = [:]
    @ObservationIgnored private var generation = 0
    @ObservationIgnored private var schedulerPID: Int?
    @ObservationIgnored private var schedulerTracked = false
    @ObservationIgnored private var schedulerDrainedAt: Date?

    public init(client: APIClient,
                sleep: @escaping @Sendable (Duration) async throws -> Void = { try await Task.sleep(for: $0) },
                now: @escaping @Sendable () -> Date = { Date() }) {
        self.client = client
        self.sleep = sleep
        self.now = now
    }

    func attach(to owner: InstancesStore) { self.owner = owner }

    public func load() async {
        let generation = self.generation
        do {
            let answer = try await client.services()
            guard generation == self.generation, !Task.isCancelled else { return }
            apply(answer)
            if let scheduler = service("scheduler"), scheduler.drain?.pending == true,
               !restarting.contains("scheduler") {
                if !schedulerTracked {
                    schedulerPID = scheduler.pid; schedulerTracked = true; schedulerDrainedAt = nil
                }
                outcome["scheduler"] = .waiting
                startWatcher("scheduler", oldPID: schedulerPID)
            } else if schedulerTracked, !restarting.contains("scheduler"), let scheduler = service("scheduler") {
                if !finished(scheduler, oldPID: schedulerPID) {
                    startWatcher("scheduler", oldPID: schedulerPID)
                }
            }
        } catch {
            guard !Task.isCancelled, generation == self.generation, let error = APIError.from(error) else { return }
            servicesRead.fail(error)
            report(error)
        }
    }

    /// Active scheduler drains have no local deadline. After drained, allow 90 seconds for replacement.
    public func restart(_ name: String) async {
        guard !restarting.contains(name) else { return }
        restarting.insert(name)
        outcome[name] = .waiting
        let generation = self.generation
        defer {
            if generation == self.generation { restarting.remove(name) }
        }
        do {
            // Without a baseline, a successful poll cannot prove that a process restarted.
            if service(name) == nil {
                let baseline = try await client.services()
                guard generation == self.generation, !Task.isCancelled else { return }
                apply(baseline)
            }
            guard generation == self.generation, !Task.isCancelled else { return }
            let oldPID = service(name)?.pid
            let answer = try await client.restart(service: name)
            guard generation == self.generation, !Task.isCancelled else { return }
            apply(answer)
            if name == "scheduler" {
                schedulerPID = oldPID; schedulerTracked = true; schedulerDrainedAt = nil
            }
            if let status = service(name), finished(status, oldPID: oldPID) {
                restarting.remove(name)
                return
            }
            let task = startWatcher(name, oldPID: oldPID)
            await task.value
        } catch {
            guard generation == self.generation else { return }
            guard let error = APIError.from(error) else {
                restarting.remove(name)
                return
            }
            outcome[name] = .failed(error.message)
            restarting.remove(name)
            if error.status == 404 { unsupported = true }
            if error.isUnpaired { owner?.report(error) }
        }
    }

    public func cancel() async {
        let oldPID = schedulerTracked ? schedulerPID : service("scheduler")?.pid
        do {
            let answer = try await client.cancelSchedulerRestart()
            watchers.removeValue(forKey: "scheduler")?.cancel()
            restarting.remove("scheduler")
            apply(answer)
            if let status = service("scheduler") {
                _ = finished(status, oldPID: oldPID)
            }
        } catch {
            guard let error = APIError.from(error) else { return }
            outcome["scheduler"] = .failed(error.message)
            if error.status == 404 { unsupported = true }
            if error.isUnpaired { owner?.report(error) }
        }
    }

    public func stop() {
        generation += 1
        for task in watchers.values { task.cancel() }
        watchers.removeAll()
        restarting.removeAll()
    }

    private func service(_ name: String) -> ServiceStatus? { services.first { $0.name == name } }

    private func apply(_ answer: ServicesResponse) {
        services = answer.services
        serverVersion = answer.version
        servicesRead.succeed()
        loadError = nil
        unsupported = false
    }

    private func report(_ error: APIError) {
        loadError = error
        unsupported = error.status == 404
        if error.isUnpaired { owner?.report(error) }
    }

    /// Only a running process with a new, non-null PID confirms a restart.
    private func finished(_ status: ServiceStatus, oldPID: Int?) -> Bool {
        if status.running, let pid = status.pid, pid != oldPID {
            outcome[status.name] = .restarted
            if status.name == "scheduler" { schedulerTracked = false; schedulerDrainedAt = nil }
            return true
        }
        if let drain = status.drain, ["abandoned", "cancelled"].contains(drain.state) {
            let waiting = drain.waiting.isEmpty ? "" : "; waiting for " + drain.waiting.joined(separator: ", ")
            outcome[status.name] = .failed("Scheduler restart \(drain.state)\(waiting).")
            schedulerTracked = false
            return true
        }
        if status.name == "scheduler", schedulerTracked {
            if status.drain?.state == "drained", schedulerDrainedAt == nil { schedulerDrainedAt = now() }
            if let drainedAt = schedulerDrainedAt, now().timeIntervalSince(drainedAt) >= 90 {
                outcome[status.name] = .unconfirmed
                return true
            }
        }
        return false
    }

    @discardableResult
    private func startWatcher(_ name: String, oldPID: Int?) -> Task<Void, Never> {
        restarting.insert(name)
        let generation = self.generation
        let deadline = now().addingTimeInterval(60)
        let task = Task { [weak self, sleep, now] in
            while !Task.isCancelled {
                let delay = name == "api" ? max(0, min(2, deadline.timeIntervalSince(now()))) : 5
                do { try await sleep(.seconds(delay)) } catch { break }
                guard let self, !Task.isCancelled, generation == self.generation else { return }
                if name == "api", now() >= deadline {
                    self.outcome[name] = .unconfirmed
                    break
                }
                do {
                    let answer: ServicesResponse
                    if name == "api" {
                        answer = try await self.client.services(timeout: max(0.001, min(15, deadline.timeIntervalSince(now()))))
                    } else {
                        answer = try await self.client.services()
                    }
                    guard !Task.isCancelled, generation == self.generation else { return }
                    if name == "api", now() >= deadline {
                        self.outcome[name] = .unconfirmed
                        break
                    }
                    self.apply(answer)
                    if let status = self.service(name), self.finished(status, oldPID: oldPID) { break }
                } catch {
                    // A temporarily unreachable service does not disprove a restart.
                    guard let error = APIError.from(error) else { break }
                    if error.isUnpaired { self.report(error); break }
                }
                if name == "scheduler", let drainedAt = self.schedulerDrainedAt,
                   now().timeIntervalSince(drainedAt) >= 90 {
                    self.outcome[name] = .unconfirmed
                    break
                }
                if name == "api", now() >= deadline {
                    self.outcome[name] = .unconfirmed
                    break
                }
            }
            guard let self, generation == self.generation, !Task.isCancelled else { return }
            self.restarting.remove(name)
            self.watchers.removeValue(forKey: name)
        }
        watchers[name] = task
        return task
    }
}
