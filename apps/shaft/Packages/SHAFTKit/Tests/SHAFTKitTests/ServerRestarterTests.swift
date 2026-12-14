import Foundation
import Synchronization
import Testing
@testable import SHAFTKit

@MainActor
struct ServerRestarterTests {
    private nonisolated static let path = "/app/v1/server/restart"
    private nonisolated static let running = #"{"pid":101,"state":"running"}"#
    private nonisolated static let notFound = #"{"error":{"code":"not_found","message":"Unknown route."}}"#

    @Test func restartWaitsForANewPIDAcrossTransportAndServerErrors() async {
        let polls = Mutex(0)
        let server = StubServer { request in
            if request.method == "POST" { return .json(200, Self.running) }
            let poll = polls.withLock { count in
                count += 1
                return count
            }
            switch poll {
            case 1: throw StubServer.NetworkDown()
            case 2: return .json(503, "{}")
            case 3: return .json(200, #"{"pid":101,"state":"done"}"#)
            default: return .json(200, #"{"pid":102,"state":"done","stale":["scheduler"]}"#)
            }
        }
        let restarter = ServerRestarter(client: server.client, sleep: { _ in })
        restarter.start()
        #expect(restarter.phase == .running)
        restarter.start()
        await restarter.finished()
        #expect(restarter.phase == .done)
        #expect(restarter.completions == 1)
        #expect(server.requests.map(\.method) == ["POST", "GET", "GET", "GET", "GET"])
        #expect(server.requests.map(\.path) == Array(repeating: Self.path, count: 5))
    }

    @Test func failedStatusShowsItsErrorEvenWithTheOldPID() async {
        let server = StubServer { request in
            request.method == "POST" ? .json(200, Self.running)
                : .json(200, #"{"pid":101,"state":"failed","error":"The web service did not start."}"#)
        }
        let restarter = ServerRestarter(client: server.client, sleep: { _ in })
        restarter.start()
        await restarter.finished()
        #expect(restarter.phase == .failed("The web service did not start."))
        #expect(restarter.completions == 0)
    }

    @Test func busyMessageIsVerbatim() async {
        let server = StubServer { _ in
            .json(409, #"{"error":{"code":"busy","message":"refused: example is replying"}}"#)
        }
        let restarter = ServerRestarter(client: server.client)
        restarter.start()
        await restarter.finished()
        #expect(restarter.phase == .failed("refused: example is replying"))
        #expect(server.requests.map(\.method) == ["POST"])
    }

    @Test func unpairedPollNotifiesTheSessionOwner() async throws {
        let folder = try temporaryFolder("server-restart")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { request in
            request.method == "POST" ? .json(200, Self.running)
                : .json(401, #"{"error":{"code":"unpaired","message":"The pairing was revoked."}}"#)
        }
        let outbox = try Outbox(directory: folder.appending(path: "outbox"))
        let drafts = DraftStore(directory: folder.appending(path: "drafts"))
        let owner = InstancesStore(client: server.client, outbox: outbox, drafts: drafts, sleep: { _ in })
        var lostPairing = false
        owner.onUnpaired = { lostPairing = true }
        owner.serverRestarter.start()
        await owner.serverRestarter.finished()
        #expect(lostPairing)
        #expect(owner.serverRestarter.phase == .failed("The pairing was revoked."))
    }

    @Test func oldRouteCanRestartLocallyWithoutPollingIt() async {
        let server = StubServer { _ in .json(404, Self.notFound) }
        let restarter = ServerRestarter(client: server.client)
        var calls = 0
        restarter.start(localFallback: {
            calls += 1
            return true
        })
        await restarter.finished()
        #expect(calls == 1)
        #expect(restarter.phase == .done)
        #expect(restarter.completions == 1)
        #expect(server.requests.map(\.method) == ["POST"])
    }

    @Test(arguments: [false, true])
    func oldRouteExplainsTheAlternativeWhenLocalRestartIsUnavailable(fallbackOffered: Bool) async {
        let server = StubServer { _ in .json(404, Self.notFound) }
        let restarter = ServerRestarter(client: server.client)
        let fallback: ServerRestarter.LocalFallback = { false }
        restarter.start(localFallback: fallbackOffered ? fallback : nil)
        await restarter.finished()
        let message = "This server is too old to restart from here. On its Mac, run shaft web restart, "
            + "or update it in Settings → Services."
        #expect(restarter.phase == .failed(message))
        #expect(await restarter.status() == nil)
    }

    @Test func timesOutWhileTheSameWebProcessKeepsAnswering() async {
        let time = Mutex(0.0)
        let server = StubServer { request in
            request.method == "POST" ? .json(200, Self.running) : .json(200, #"{"pid":101,"state":"done"}"#)
        }
        let restarter = ServerRestarter(client: server.client, sleep: { duration in
            time.withLock { $0 += Double(duration.components.seconds) }
        }, now: { time.withLock { Date(timeIntervalSince1970: $0) } })
        restarter.start()
        await restarter.finished()
        #expect(restarter.phase == .failed("The server restart could not be confirmed within 90 seconds."))
        #expect(time.withLock { $0 } == 90)
        #expect(server.requests.filter { $0.method == "GET" }.count == 89)
    }

    @Test func restartStatusDecodesNullableFieldsAndFutureStates() throws {
        let decoder = SHAFTJSON.decoder()
        let text = """
        {"pid":102,"state":"done","at":"2026-12-10T12:00:00+01:00","error":null,"stale":["scheduler"],"extra":1}
        """
        let answer = try decoder.decode(ServerRestart.self, from: Data(text.utf8))
        #expect(answer.pid == 102)
        #expect(answer.state == "done")
        #expect(answer.at == SHAFTJSON.parseStamp("2026-12-10T12:00:00+01:00"))
        #expect(answer.error == nil)
        #expect(answer.stale == ["scheduler"])

        let future = #"{"pid":103,"state":"queued","at":null,"stale":null}"#
        let pending = try decoder.decode(ServerRestart.self, from: Data(future.utf8))
        #expect(pending.state == "queued")
        #expect(pending.at == nil && pending.error == nil && pending.stale.isEmpty)
    }

    // MARK: Restart Now (force)

    @Test func restartNowSendsForceAndNeverFallsBackToALocalQueuedRestart() async {
        let server = StubServer { request in
            request.method == "POST" ? .json(200, Self.running) : .json(200, #"{"pid":102,"state":"done"}"#)
        }
        let restarter = ServerRestarter(client: server.client, sleep: { _ in })
        var fallbackCalls = 0
        restarter.start(localFallback: {
            fallbackCalls += 1
            return true
        }, force: true)
        await restarter.finished()
        #expect(restarter.phase == .done)
        #expect(server.requests.first?.json?["force"] as? Bool == true)
        #expect(fallbackCalls == 0)
    }

    @Test func theQueuedRestartSendsNoForce() async {
        let server = StubServer { request in
            request.method == "POST" ? .json(200, Self.running) : .json(200, #"{"pid":102,"state":"done"}"#)
        }
        let restarter = ServerRestarter(client: server.client, sleep: { _ in })
        restarter.start()
        await restarter.finished()
        #expect(server.requests.first?.json?["force"] == nil)
    }

    @Test func restartNowOnAnOldServerFailsInsteadOfWaiting() async {
        let server = StubServer { _ in .json(404, Self.notFound) }
        let restarter = ServerRestarter(client: server.client)
        restarter.start(localFallback: { true }, force: true)
        await restarter.finished()
        #expect(restarter.phase == .failed("This server is too old to restart from here. On its Mac, run shaft web restart, "
                                           + "or update it in Settings → Services."))
    }

    @Test func openWorkReadsTheCountsOrSaysWhyNot() async {
        let current = StubServer { _ in
            .json(200, #"{"pid":101,"state":"idle","open":{"conversations":2,"replying":["wisp"],"cycles":["kite (live since 13:50)"]}}"#)
        }
        let restarter = ServerRestarter(client: current.client)
        let open = await restarter.openWork()
        #expect(current.requests.first?.query("open") == "1")
        #expect(open == OpenWork(conversations: 2, replying: ["wisp"], cycles: ["kite (live since 13:50)"]))
        #expect(restarter.phase == .idle)

        let old = StubServer { _ in .json(200, #"{"pid":101,"state":"idle","stale":[]}"#) }
        let oldRestarter = ServerRestarter(client: old.client)
        #expect(await oldRestarter.openWork() == nil)
        #expect(oldRestarter.phase == .failed("This server cannot restart now: update it first, then Restart Now."))
        #expect(old.requests.map(\.method) == ["GET"])
    }

    @Test func openWorkSummaryCountsWhatItInterrupts() {
        #expect(OpenWork(conversations: 0, replying: [], cycles: []).summary
                == "No conversation or reply is open now. Every service restarts at once.")
        #expect(OpenWork(conversations: 1, replying: [], cycles: []).summary
                == "This interrupts 1 open conversation. They end unfinished.")
        #expect(OpenWork(conversations: 3, replying: ["wisp"], cycles: ["kite (live since 13:50)"]).summary
                == "This interrupts 3 open conversations, wisp's reply and 1 scheduler run (kite (live since 13:50)). "
                + "They end unfinished.")
        #expect(OpenWork(conversations: 2, replying: ["wisp", "ada"], cycles: []).summary
                == "This interrupts 2 open conversations and the replies of wisp, ada. They end unfinished.")
    }
}
