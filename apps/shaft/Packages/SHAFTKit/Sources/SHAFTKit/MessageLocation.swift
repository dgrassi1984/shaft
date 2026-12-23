import Foundation

/// A location report may precede a message, but it never determines whether the message is sent.
@MainActor
public final class MessageLocation {
    private let prepare: @MainActor (String) async throws -> Void
    /// Replaceable so a test can hold the deadline.
    private let wait: @MainActor (ContinuousClock.Instant) async throws -> Void
    private let limit: Duration
    private let giveUp: Duration
    private var tail: Task<Void, Never>?

    public init(limit: Duration = .seconds(2), giveUp: Duration = .seconds(15),
                wait: @escaping @MainActor (ContinuousClock.Instant) async throws -> Void = { try await Task.sleep(until: $0, clock: ContinuousClock()) },
                prepare: @escaping @MainActor (String) async throws -> Void) {
        self.limit = limit
        self.giveUp = giveUp
        self.wait = wait
        self.prepare = prepare
    }

    public static func shouldAttach(enabled: Bool, active: Bool, deletionPending: Bool,
                                    instances: [String]?, instance: String) -> Bool {
        enabled && active && !deletionPending && instances?.contains(instance) == true
    }

    public static func shouldRefreshAccess(lastCheck: Date?, lastUpdate: Date?, now: Date,
                                           keptFor: TimeInterval) -> Bool {
        guard let lastCheck else { return true }
        let succeeded = lastUpdate.map { $0 >= lastCheck } == true
        return now.timeIntervalSince(lastCheck) >= (succeeded ? keptFor : 15)
    }

    public static func isFresh(_ report: LocationReport, now: Date) -> Bool {
        (0...60).contains(now.timeIntervalSince(report.at))
            && report.kind == .moved
            && (0...100_000).contains(report.accuracyM)
            && (-90...90).contains(report.latitude) && (-180...180).contains(report.longitude)
    }

    /// Recheck eligibility after obtaining the fix, since the switch, grant or pairing may have changed.
    public static func reportIfEligible(eligible: @MainActor () -> Bool,
                                        fix: @MainActor () async -> LocationReport?,
                                        post: @MainActor (LocationReport) async throws -> Void) async throws {
        guard !Task.isCancelled, eligible(), let report = await fix(),
              !Task.isCancelled, eligible(), isFresh(report, now: Date()) else { return }
        try await post(report)
    }

    /// Messages leave in the order they were sent, whatever each one's location takes; one still on the wire does not
    /// hold the next. The send itself runs once, outside the race.
    public func send<Response: Sendable>(to instance: String,
                                         perform: @escaping @MainActor () async throws -> Response) async throws -> Response {
        let end = ContinuousClock.now.advanced(by: limit)
        let before = tail
        let (left, leaving) = AsyncStream<Void>.makeStream()
        tail = Task { for await _ in left {} }
        let ready = Task {
            await before?.value
            await waitForLocation(instance, until: end)
        }
        await ready.value
        leaving.finish()
        return try await perform()
    }

    /// A fix that misses the deadline is still reported when it comes, until `giveUp`: the message is gone, but the
    /// instance reads the last report while it works on its reply.
    private func waitForLocation(_ instance: String, until end: ContinuousClock.Instant) async {
        let (events, signal) = AsyncStream<Void>.makeStream()
        let work = Task {
            try? await prepare(instance)
            signal.finish()
        }
        let deadline = Task {
            do {
                try await wait(end)
            } catch { return }
            signal.finish()
            try? await Task.sleep(for: giveUp)
            work.cancel()
        }
        for await _ in events {}
        Task {
            await work.value
            deadline.cancel()
        }
    }
}
