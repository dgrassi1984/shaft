#if os(macOS)
import Foundation
import Testing
@testable import SHAFTKit

// Final review C2: after the Model step saved the provider, the running API (and web) kept the models they read at
// their start, so the welcome failed with 403. The services `not_live` names are restarted as local `shaft` processes,
// web last, then the app waits for the web service. Scripted answers: nothing here runs a real `shaft`.

@MainActor
struct ServiceRestartTests {
    static let ok = ScriptedShaft.lines(0, #"{"ok": true}"#)

    @Test(arguments: [true, false])
    func oldServerRestartsLocallyOnlyWhenTheCheckoutMatches(matches: Bool) async throws {
        let home = try temporaryFolder("old-server-restart")
        defer { try? FileManager.default.removeItem(at: home) }
        let configuration = Installer.Configuration(home: home, environment: [:])
        let python = configuration.runtimePython.appending(path: "bin/python3.12")
        for file in [configuration.uvBinary, python] {
            let directory = file.deletingLastPathComponent()
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
            try Data().write(to: file)
        }
        let otherCheckout = home.appending(path: "other-checkout")
        try FileManager.default.createDirectory(at: otherCheckout, withIntermediateDirectories: true)
        let project = matches ? configuration.server.path : otherCheckout.path
        let version = ServerVersion(server: "v0.114.0", api: 1, project: project)
        let versionJSON = String(decoding: try SHAFTJSON.encoder().encode(version), as: UTF8.self)
        let server = StubServer { request in
            switch (request.method, request.path) {
            case ("POST", "/app/v1/server/restart"):
                return .json(404, #"{"error":{"code":"not_found","message":"Unknown route."}}"#)
            case ("GET", "/app/v1/version"):
                return .json(200, versionJSON)
            default:
                return .json(500, "{}")
            }
        }
        let runner = FakeRunner { call in
            let output: String
            switch call.exe {
            case configuration.uvBinary: output = python.path + "\n"
            case configuration.shaft: output = #"{"ok":true}"#
            default: throw InstallerTestError("unexpected command: \(call.line)")
            }
            return ProcessResult(status: 0, stdout: Data(output.utf8), stderr: Data())
        }
        let installer = Installer(runner: runner, store: MemoryCredentialStore(), configuration: configuration)
        let client = server.client
        let restarter = ServerRestarter(client: client)
        restarter.start(localFallback: {
            try await ServiceRestart.restartLocal(installer: installer, client: client, reachable: {
                (try? await client.version()) != nil
            })
        })
        await restarter.finished()

        let requests = server.requests.map { "\($0.method) \($0.path)" }
        let initialRequests = ["POST /app/v1/server/restart", "GET /app/v1/version"]
        if matches {
            #expect(restarter.phase == .done)
            #expect(runner.calls.filter { $0.exe == configuration.shaft }.map(\.args) == [
                ["api", "restart", "--json"], ["autonomy", "restart"], ["web", "restart", "--json"],
            ])
            #expect(requests == initialRequests + ["GET /app/v1/version"])
        } else {
            let message = "This server is too old to restart from here. On its Mac, run shaft web restart, "
                + "or update it in Settings → Services."
            #expect(restarter.phase == .failed(message))
            #expect(runner.calls.isEmpty)
            #expect(requests == initialRequests)
        }
    }

    @Test func eachNamedServiceIsRestartedWebLastThenTheAppWaitsForIt() async throws {
        let shaft = ScriptedShaft([Self.ok, Self.ok])
        var said: [String] = []
        var probes = 0
        try await ServiceRestart.restart(["web", "api"], run: { try await shaft.run($0, nil) },
                                         reachable: { probes += 1; return probes >= 3 }, sleep: { _ in },
                                         progress: { said.append($0) })
        #expect(shaft.calls == [["api", "restart", "--json"], ["web", "restart", "--json"]])
        #expect(said == ["Restarting SHAFT's api service…", "Restarting SHAFT's web service…", "Reconnecting…"])
        #expect(probes == 3)
    }

    @Test func theSchedulerDrainsAndTelegramRestartsWithoutAWaitForTheWeb() async throws {
        let shaft = ScriptedShaft([ScriptedShaft.lines(0, "scheduler restart requested"), ScriptedShaft.lines(0, "done")])
        var probes = 0
        try await ServiceRestart.restart(["scheduler", "telegram"], run: { try await shaft.run($0, nil) },
                                         reachable: { probes += 1; return true }, sleep: { _ in })
        #expect(shaft.calls == [["telegram", "restart"], ["autonomy", "restart"]])
        #expect(probes == 0)
    }

    @Test func aRefusalStopsWithTheServersWords() async {
        let said = "wisp is replying in a conversation right now: try again when that reply finishes."
        let shaft = ScriptedShaft([ScriptedShaft.lines(1, #"{"ok": false, "error": "\#(said)"}"#)])
        await #expect(throws: InstallError(said)) {
            try await ServiceRestart.restart(["api", "web"], run: { try await shaft.run($0, nil) },
                                             reachable: { true }, sleep: { _ in })
        }
        #expect(shaft.calls == [["api", "restart", "--json"]])            // web is not restarted after a refusal
    }

    @Test func aWebThatNeverAnswersAgainFailsAfterItsTries() async {
        let shaft = ScriptedShaft([Self.ok])
        let slept = Sleeps()
        await #expect(throws: InstallError.self) {
            try await ServiceRestart.restart(["web"], run: { try await shaft.run($0, nil) }, reachable: { false },
                                             sleep: { _ in slept.add() })
        }
        #expect(slept.count == ServiceRestart.reconnectTries)
    }

    @Test func aServiceTheAppCannotRestartIsSaidNotSkipped() async {
        let shaft = ScriptedShaft([])
        await #expect(throws: InstallError.self) {
            try await ServiceRestart.restart(["model"], run: { try await shaft.run($0, nil) }, reachable: { true })
        }
        #expect(shaft.calls.isEmpty)
    }
}
/// How many times a restart slept.
final class Sleeps: @unchecked Sendable {
    private let lock = NSLock()
    private var n = 0
    var count: Int { lock.withLock { n } }
    func add() { lock.withLock { n += 1 } }
}
#endif
