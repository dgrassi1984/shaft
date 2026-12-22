import Foundation
import Observation

/// `GET /app/v1/commitments/<instance>` (docs/app-api.md): what an instance set itself to do — the jobs it scheduled
/// (its plugins with a `schedule`, run by SHAFT's scheduler every N minutes) and the promises it made that are still
/// open.
public struct InstanceCommitments: Codable, Sendable, Equatable {
    /// The operator switched the instance's jobs off (`shaft jobs <name> off`): none of them runs.
    public var jobsOff: Bool
    public var jobs: [Job]
    /// Why each declared schedule is not run (a manifest that does not parse, a key it does not know, …).
    public var notRun: [String]
    /// Scheduled plugins being changed by a cycle: they run again once it commits them.
    public var changing: [String]
    public var jobsError: String
    public var commitments: [Promise]
    public var commitmentsError: String
    public var groups: [WorkGroupRef] = []

    public struct Job: Codable, Sendable, Equatable {
        public var plugin: String
        public var description: String
        public var everyMinutes: Int
        /// The interval in use now: longer than `everyMinutes` while the job backs off after failures.
        public var nowEveryMinutes: Int
        public var canWake: Bool
        public var long: Bool
        public var publishes: [String]
        public var lastRun: Date?
        public var lastOk: Date?
        public var nextRun: Date?
        public var runningSince: Date?
        public var fails: Int
        public var lastError: String?
        /// "off", "running", "resuming" (a long job that saved its place), "failing", "not run yet" or "ok".
        public var state: String
        public var recent: Recent
        /// The latest runs, newest first.
        public var runs: [Run]
        public var group: WorkGroupRef? = nil
        public var groupBy: String? = nil

        public struct Recent: Codable, Sendable, Equatable {
            public var runs: Int
            public var failed: Int
        }

        public struct Run: Codable, Sendable, Equatable {
            public var at: Date?
            /// "ok", "failed", "skipped", "refused" or "stopped".
            public var outcome: String
            public var seconds: Double?
            public var delivered: Bool
            public var woke: Bool
            public var published: [String]
            public var error: String?
        }
    }

    public struct Promise: Codable, Sendable, Equatable {
        public var id: String
        public var promise: String
        /// A stamped time, or a plain date (`2026-12-24`).
        public var due: String?
        /// "open" or "overdue".
        public var status: String
        public var madeTo: String
        public var criterion: String
        /// Made to itself rather than to the operator.
        public var isSelf: Bool
        public var group: WorkGroupRef? = nil
        public var groupBy: String? = nil

        private enum CodingKeys: String, CodingKey {
            case id, promise, due, status, madeTo, criterion, group, groupBy
            case isSelf = "self"
        }
    }
}

extension InstanceCommitments {
    public init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        jobsOff = try fields.decode(Bool.self, forKey: .jobsOff)
        jobs = try fields.decode([Job].self, forKey: .jobs)
        notRun = try fields.decode([String].self, forKey: .notRun)
        changing = try fields.decode([String].self, forKey: .changing)
        jobsError = try fields.decode(String.self, forKey: .jobsError)
        commitments = try fields.decode([Promise].self, forKey: .commitments)
        commitmentsError = try fields.decode(String.self, forKey: .commitmentsError)
        groups = try fields.decodeIfPresent([WorkGroupRef].self, forKey: .groups) ?? []
    }
}

/// One row of the Commitments page.
public struct CommitmentsItem: Identifiable, Equatable, Sendable {
    public enum Kind: String, Sendable { case job, promise }
    public var kind: Kind
    public var instance: String
    public var job: InstanceCommitments.Job?
    public var promise: InstanceCommitments.Promise?
    public var work: String { "\(kind.rawValue):\(job?.plugin ?? promise?.id ?? "")" }
    public var id: String { "\(instance)/\(work)" }
    public var group: WorkGroupRef? { job?.group ?? promise?.group }

    /// What a search looks in.
    var text: [String] {
        if let job { return [instance, job.plugin, job.description] }
        if let promise { return [instance, promise.promise, promise.criterion, promise.madeTo] }
        return [instance]
    }
}

public enum CommitmentsFilter: String, CaseIterable, Sendable { case all, recurring, promises }

public enum CommitmentsPage {
    /// One instance's rows: its jobs (failing first, then the most frequent), then its open promises (overdue first,
    /// then soonest due, as the server orders them).
    public static func items(instance: String, _ page: InstanceCommitments) -> [CommitmentsItem] {
        let jobs = page.jobs.sorted { lhs, rhs in
            let lhsBad = lhs.state == "failing", rhsBad = rhs.state == "failing"
            if lhsBad != rhsBad { return lhsBad }
            if lhs.everyMinutes != rhs.everyMinutes { return lhs.everyMinutes < rhs.everyMinutes }
            return lhs.plugin < rhs.plugin
        }.map { CommitmentsItem(kind: .job, instance: instance, job: $0) }
        let promises = page.commitments.enumerated().sorted { lhs, rhs in
            let lhsLate = lhs.element.status == "overdue", rhsLate = rhs.element.status == "overdue"
            if lhsLate != rhsLate { return lhsLate }
            return lhs.offset < rhs.offset
        }.map { CommitmentsItem(kind: .promise, instance: instance, promise: $0.element) }
        return jobs + promises
    }

    /// Keep the order while narrowing the rows by kind, instance and text.
    public static func filtered(_ items: [CommitmentsItem], filter: CommitmentsFilter, instance: String?,
                                query: String) -> [CommitmentsItem] {
        let query = query.trimmingCharacters(in: .whitespacesAndNewlines)
        return items.filter { item in
            if filter == .recurring && item.kind != .job { return false }
            if filter == .promises && item.kind != .promise { return false }
            if let instance, item.instance != instance { return false }
            return query.isEmpty || item.text.contains {
                $0.range(of: query, options: [.caseInsensitive, .diacriticInsensitive]) != nil
            }
        }
    }

    /// How often, in words: "every 10 min", "every hour", "every 6 h", "daily", "every 3 days", "weekly".
    public static func frequency(minutes: Int) -> String {
        let day = 24 * 60
        if minutes <= 0 { return "continuously" }
        if minutes % (7 * day) == 0 {
            let weeks = minutes / (7 * day)
            return weeks == 1 ? "weekly"
                : "every \(weeks) weeks"
        }
        if minutes % day == 0 {
            let days = minutes / day
            return days == 1 ? "daily"
                : "every \(days) days"
        }
        if minutes % 60 == 0 {
            let hours = minutes / 60
            return hours == 1 ? "every hour"
                : "every \(hours) h"
        }
        return "every \(minutes) min"
    }
}

/// The Commitments page's rows across every instance, keeping the last rows of an instance that could not be read.
@MainActor
@Observable
public final class CommitmentsStore {
    public private(set) var items: [CommitmentsItem] = []
    /// Per instance: what could not be read, from the request or from inside the answer.
    public private(set) var failures: [String: String] = [:]
    /// Per instance: the problems it should know about (jobs switched off, schedules not run, plugins being changed).
    public private(set) var notices: [String: [String]] = [:]
    public private(set) var groups: [String: [WorkGroupRef]] = [:]
    private let groupChanges = WorkGroupChanges()
    public var changingGroup: Set<String> { groupChanges.changingGroup }
    public var groupError: APIError? { groupChanges.groupError }
    public private(set) var loaded = false
    @ObservationIgnored private let client: APIClient
    @ObservationIgnored private var generation = 0

    public init(client: APIClient) {
        self.client = client
    }

    /// Read every named instance concurrently; apply the result only once all have answered.
    public func refresh(instances: [String]) async {
        guard !Task.isCancelled else { return }
        generation += 1
        let requestedGeneration = generation
        let client = client
        let previous = Dictionary(grouping: items, by: \.instance)
        var byInstance: [String: [CommitmentsItem]] = [:]
        var availableGroups: [String: [WorkGroupRef]] = [:]
        var messages: [String: String] = [:]
        var notes: [String: [String]] = [:]
        do {
            try await withThrowingTaskGroup(of: (String, Result<InstanceCommitments, APIError>).self) { group in
                for instance in Set(instances) {
                    group.addTask {
                        do {
                            return (instance, .success(try await client.commitments(instance)))
                        } catch {
                            guard let failure = APIError.from(error) else { throw CancellationError() }
                            return (instance, .failure(failure))
                        }
                    }
                }
                for try await (instance, result) in group {
                    switch result {
                    case .success(let page):
                        byInstance[instance] = CommitmentsPage.items(instance: instance, page)
                        availableGroups[instance] = page.groups
                        let errors = [page.jobsError.isEmpty ? nil : "scheduled jobs: \(page.jobsError)",
                                      page.commitmentsError.isEmpty ? nil : "promises: \(page.commitmentsError)"]
                            .compactMap { $0 }
                        if !errors.isEmpty { messages[instance] = errors.joined(separator: "; ") }
                        var lines: [String] = []
                        if page.jobsOff {
                            lines.append("Scheduled jobs are switched off: none of them runs.")
                        }
                        lines += page.notRun
                        lines += page.changing.map {
                            "\($0) is being changed: it runs again once the instance commits it."
                        }
                        if !lines.isEmpty { notes[instance] = lines }
                    case .failure(let failure):
                        byInstance[instance] = previous[instance] ?? []
                        availableGroups[instance] = groups[instance]
                        messages[instance] = failure.message
                    }
                }
            }
        } catch { return }
        guard !Task.isCancelled, generation == requestedGeneration else { return }
        // Instances in the order they were named, so the page does not reshuffle on each refresh.
        items = instances.reduce(into: [String]()) { if !$0.contains($1) { $0.append($1) } }
            .flatMap { byInstance[$0] ?? [] }
        groups = availableGroups
        failures = messages
        notices = notes
        loaded = true
    }

    public func dismissGroupError() { groupChanges.clearError() }

    public func setGroup(_ item: CommitmentsItem, group: String?, instances: [String]) async {
        await groupChanges.setGroup(client: client, instance: item.instance, work: item.work, group: group) {
            await self.refresh(instances: instances)
        }
    }
}

/// Keeps group changes serialized per row and refreshes the caller's own view after each write.
@MainActor
@Observable
final class WorkGroupChanges {
    private(set) var changingGroup: Set<String> = []
    private(set) var groupError: APIError?

    func clearError() { groupError = nil }

    func setGroup(client: APIClient, instance: String, work: String, group: String?,
                  refresh: @MainActor () async -> Void) async {
        let id = "\(instance)/\(work)"
        guard changingGroup.insert(id).inserted else { return }
        clearError()
        defer { changingGroup.remove(id) }
        do {
            _ = try await client.setWorkGroup(instance, work: work, group: group)
            await refresh()
        } catch {
            let refused = APIError.from(error)
            await refresh()
            if let refused { groupError = refused }
        }
    }
}
