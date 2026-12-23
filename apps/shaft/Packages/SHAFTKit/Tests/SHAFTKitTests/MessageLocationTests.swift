import Foundation
import Testing
@testable import SHAFTKit

@MainActor
struct MessageLocationTests {
    @Test func eligibilityAndFreshness() {
        for (enabled, active, deleting, instances, expected) in [
            (true, true, false, ["example"], true),
            (false, true, false, ["example"], false),
            (true, false, false, ["example"], false),
            (true, true, true, ["example"], false),
            (true, true, false, ["other"], false),
            (true, true, false, [], false),
            (true, true, false, nil, false),
        ] as [(Bool, Bool, Bool, [String]?, Bool)] {
            #expect(MessageLocation.shouldAttach(enabled: enabled, active: active, deletionPending: deleting,
                                                 instances: instances, instance: "example") == expected)
        }
        let now = Date()
        for (age, accuracy, expected) in [(0.0, 20.0, true), (60, 20, true), (61, 20, false),
                                          (-1, 20, false), (1, -1, false)] {
            let report = LocationReport(latitude: 45, longitude: 9, accuracyM: accuracy,
                                        at: now.addingTimeInterval(-age), kind: .moved)
            #expect(MessageLocation.isFresh(report, now: now) == expected)
        }
    }

    private func freshFix() -> LocationReport {
        LocationReport(latitude: 45, longitude: 9, accuracyM: 20, at: Date(), kind: .moved)
    }

    @Test func failedAccessRefreshRetriesAfterFifteenSecondsInsteadOfTenMinutes() {
        let checked = Date()
        for (elapsed, expected) in [(0.0, false), (14, false), (15, true), (600, true)] {
            let now = checked.addingTimeInterval(elapsed)
            #expect(MessageLocation.shouldRefreshAccess(lastCheck: checked, lastUpdate: nil,
                                                         now: now, keptFor: 600) == expected)
            #expect(MessageLocation.shouldRefreshAccess(lastCheck: checked, lastUpdate: checked.addingTimeInterval(-1),
                                                         now: now, keptFor: 600) == expected)
            #expect(MessageLocation.shouldRefreshAccess(lastCheck: checked, lastUpdate: checked,
                                                         now: now, keptFor: 600) == (elapsed >= 600))
        }
        #expect(MessageLocation.shouldRefreshAccess(lastCheck: nil, lastUpdate: nil, now: checked, keptFor: 600))
    }

    @Test func fixRequestedBeforeCompletedDeletionCannotRecreateHistory() async throws {
        var generation = 0
        let started = generation
        var posted = false
        try await MessageLocation.reportIfEligible(eligible: {
            started == generation
        }, fix: {
            generation += 1
            return freshFix()
        }, post: { _ in posted = true })
        #expect(!posted)
    }

    @Test func queuedMessagesDoNotAccumulateLocationDeadlines() async throws {
        let (entered, entry) = AsyncStream<String>.makeStream()
        let (gate, open) = AsyncStream<Void>.makeStream()
        var sent: [String] = []
        var deadlines: [ContinuousClock.Instant] = []
        let location = MessageLocation(limit: .seconds(60), giveUp: .milliseconds(20), wait: {
            deadlines.append($0)
            if deadlines.count == 1 {
                for await _ in gate {}
            }
        }) { _ in
            try await Task.sleep(for: .seconds(10))
        }
        var reader = entered.makeAsyncIterator()
        var messages: [Task<Bool, any Error>] = []
        for name in ["first", "second", "third"] {
            messages.append(Task {
                entry.yield(name)
                return try await location.send(to: name) {
                    sent.append(name)
                    return true
                }
            })
            _ = await reader.next()
        }
        let allEntered = ContinuousClock.now
        open.finish()
        for message in messages {
            _ = try await message.value
        }
        entry.finish()
        #expect(sent == ["first", "second", "third"])
        #expect(deadlines.count == 3)
        // A limit counted from the previous message's end would start after allEntered.
        #expect(deadlines.allSatisfy { $0 <= allEntered + .seconds(60) })
    }

    @Test func missingFixDoesNotHoldMessage() async throws {
        // The fix provider ignores cancellation until its callback finally arrives.
        let (completed, done) = AsyncStream<Void>.makeStream()
        let (held, holding) = AsyncStream<Void>.makeStream()
        var callback: CheckedContinuation<LocationReport?, Never>?
        defer {
            holding.finish()
            callback?.resume(returning: nil)
        }
        var posted = 0
        var sent = 0
        let location = MessageLocation(giveUp: .seconds(60), wait: { _ in
            for await _ in held {}
        }) { _ in
            defer { done.finish() }
            try await MessageLocation.reportIfEligible(eligible: { true }, fix: {
                await withCheckedContinuation {
                    callback = $0
                    holding.finish()
                }
            }, post: { _ in posted += 1 })
        }
        let send = Task {
            try await location.send(to: "example") {
                sent += 1
                return sent
            }
        }
        try #require(await eventually { sent != 0 })
        let answer = try await send.value
        let arrival = try #require(callback)
        callback = nil
        arrival.resume(returning: freshFix())
        var reader = completed.makeAsyncIterator()
        _ = await reader.next()
        #expect(answer == 1)
        #expect(sent == 1)
        #expect(posted == 1)   // late, and still useful to the reply being written
    }

    @Test func fixAfterGivingUpIsNotPosted() async throws {
        let (completed, done) = AsyncStream<Void>.makeStream()
        var posted = 0
        let location = MessageLocation(limit: .milliseconds(20), giveUp: .milliseconds(20)) { _ in
            defer { done.finish() }
            try await MessageLocation.reportIfEligible(eligible: { true }, fix: {
                try? await Task.sleep(for: .seconds(60))   // returns when cancelled
                return freshFix()
            }, post: { _ in posted += 1 })
        }
        _ = try await location.send(to: "example") { true }
        var reader = completed.makeAsyncIterator()
        _ = await reader.next()
        #expect(posted == 0)
    }

    @Test(.timeLimit(.minutes(1))) func slowSendDoesNotHoldTheNextMessage() async throws {
        let (wire, answered) = AsyncStream<Void>.makeStream()
        let (left, leaving) = AsyncStream<Void>.makeStream()
        let location = MessageLocation { _ in }
        let first = Task {
            try await location.send(to: "first") {
                leaving.finish()
                for await _ in wire {}
                return true
            }
        }
        for await _ in left {}
        let second = try await location.send(to: "second") { true }   // hangs if the first holds it
        #expect(second)
        answered.finish()
        _ = try await first.value
    }

    @Test func successfulPostPrecedesMessageAndKeepsFixTime() async throws {
        let report = freshFix()
        var posted: [LocationReport] = []
        let location = MessageLocation { _ in
            try await MessageLocation.reportIfEligible(eligible: { true }, fix: {
                report
            }, post: { posted.append($0) })
        }
        let countAtSend = try await location.send(to: "example") { posted.count }
        #expect(countAtSend == 1)
        #expect(posted == [report])
    }

    @Test func failedPostStillSendsOnce() async throws {
        enum PostFailure: Error { case offline }
        var events: [String] = []
        let location = MessageLocation { _ in
            try await MessageLocation.reportIfEligible(eligible: { true }, fix: {
                events.append("fix")
                return freshFix()
            }, post: { _ in
                events.append("post")
                throw PostFailure.offline
            })
        }
        _ = try await location.send(to: "example") {
            events.append("send")
            return true
        }
        #expect(events == ["fix", "post", "send"])
    }

    @Test func slowPostStillSendsOnce() async throws {
        let (posts, callback) = AsyncStream<Void>.makeStream()
        let (held, holding) = AsyncStream<Void>.makeStream()
        defer { callback.finish(); holding.finish() }
        var events: [String] = []
        // Keep the post held beyond the test's wait for the send.
        let location = MessageLocation(giveUp: .seconds(120), wait: { _ in
            for await _ in held {}
        }) { _ in
            try await MessageLocation.reportIfEligible(eligible: { true }, fix: {
                freshFix()
            }, post: { _ in
                events.append("post")
                holding.finish()
                for await _ in posts {}
            })
        }
        let send = Task {
            try await location.send(to: "example") {
                events.append("send")
                return true
            }
        }
        try #require(await eventually { events.contains("send") })
        _ = try await send.value
        callback.finish()
        #expect(events == ["post", "send"])
    }

    @Test func ungrantedAndDisabledSkipFix() async throws {
        for (enabled, instances) in [(false, ["example"]), (true, ["other"])] {
            var events: [String] = []
            let location = MessageLocation { instance in
                try await MessageLocation.reportIfEligible(eligible: {
                    MessageLocation.shouldAttach(enabled: enabled, active: true, deletionPending: false,
                                                 instances: instances, instance: instance)
                }, fix: {
                    events.append("fix")
                    return freshFix()
                }, post: { _ in events.append("post") })
            }
            _ = try await location.send(to: "example") {
                events.append("send")
                return true
            }
            #expect(events == ["send"])
        }
    }

    @Test func messagesStayInOrder() async throws {
        let (entered, start) = AsyncStream<Void>.makeStream()
        let (fixes, fix) = AsyncStream<Void>.makeStream()
        defer { start.finish(); fix.finish() }
        var events: [String] = []
        let location = MessageLocation { instance in
            events.append("fix " + instance)
            if instance == "first" {
                start.yield(())
                for await _ in fixes {}
            }
        }
        let first = Task {
            try await location.send(to: "first") { events.append("send first"); return true }
        }
        var reader = entered.makeAsyncIterator()
        _ = await reader.next()
        let second = Task {
            try await location.send(to: "second") { events.append("send second"); return true }
        }
        fix.finish()
        _ = try await first.value
        _ = try await second.value
        #expect(events == ["fix first", "send first", "fix second", "send second"])
    }
}
