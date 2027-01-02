#if os(macOS)
import Darwin
import Foundation
import Testing
@testable import SHAFTKit

@MainActor
struct MacCommandRunnerTests {
    private func run(_ runner: MacCommandRunner, _ command: String, input: String = "", timeout: Int = 5)
        async throws -> MacCommandResult {
        let task = try runner.start(.init(id: UUID().uuidString, instance: "example", mode: .ask,
                                          command: command, input: input, timeout: timeout))
        return try await task.value
    }

    @Test func outputExitAndInput() async throws {
        let runner = MacCommandRunner()
        defer { runner.shutDown() }
        let printed = try await run(runner, "printf hello; printf warning >&2")
        #expect(printed.exit == 0)
        #expect(printed.out == Data("hello".utf8))
        #expect(printed.err == Data("warning".utf8))

        let status = try await run(runner, "exit 7")
        #expect(status.exit == 7)

        let input = String(repeating: "string\0", count: 10_000)
        let echoed = try await run(runner, "exec /bin/cat", input: input)
        #expect(echoed.out == Data(input.utf8))
    }

    @Test func stopsAtTimeAndOutputLimits() async throws {
        let runner = MacCommandRunner()
        defer { runner.shutDown() }
        let timed = try await run(runner, "exec /bin/sleep 20", timeout: 1)
        #expect(timed.stopped == .timeout)
        #expect(timed.exit == 137)
        #expect(timed.seconds < 4)

        let noisy = try await run(runner, "exec /usr/bin/yes")
        #expect(noisy.stopped == .output)
        #expect(noisy.out.count + noisy.err.count == 2_000_000)
    }

    @Test func backgroundPipeDoesNotBlockAndStopAllKillsNohup() async throws {
        let runner = MacCommandRunner()
        defer { runner.shutDown() }
        let start = ContinuousClock.now
        let command = #"/usr/bin/nohup /bin/sleep 20 </dev/null & printf '%s' "$!"; /bin/sleep 0.3"#
        let child = try await run(runner, command)
        #expect(ContinuousClock.now - start < .seconds(4))
        let pid = try #require(pid_t(String(decoding: child.out, as: UTF8.self)))
        try #require(pid > 0)
        #expect(kill(pid, 0) == 0)
        runner.shutDown()
        #expect(await eventually(within: .seconds(3)) { kill(pid, 0) == -1 && errno == ESRCH })
    }

    /// Bug: quitting right after turning off forgot the commands that were still ending, and the app was gone first.
    @Test func quittingAfterTurningOffStillWaits() throws {
        let runner = MacCommandRunner()
        _ = try runner.start(.init(id: "one", instance: "example", mode: .ask, command: "/bin/sleep 20; true",
                                   input: "", timeout: 30))
        let shell = try #require(runner.process(of: "one"))
        runner.shutDown()           // turned off
        runner.shutDown()           // and quit
        runner.waitUntilEnded()
        #expect(!shell.isCurrent)
    }

    /// Bug: a command that ran when SHAFT was killed lost its time limit and went on for good.
    @Test func endsWhatRanWhenTheAppWasKilled() async throws {
        let killed = MacCommandRunner()
        defer { killed.shutDown() }
        let task = try killed.start(.init(id: "one", instance: "example", mode: .ask,
                                          command: "/bin/sleep 20; true", input: "", timeout: 30))
        let shell = try #require(killed.process(of: "one"))
        let other = ProcessIdentity(pid: shell.pid, seconds: shell.seconds - 1, microseconds: shell.microseconds)
        let next = MacCommandRunner()
        next.endLeftovers([other])          // the number is another program's now: left alone
        try await Task.sleep(for: .milliseconds(300))
        #expect(shell.isCurrent)
        next.endLeftovers([shell])
        #expect(try await task.value.exit == 137)
        #expect(!shell.isCurrent)
    }

    @Test func doesNotPassTheAppsEnvironment() async throws {
        let runner = MacCommandRunner()
        defer { runner.shutDown() }
        let key = "SHAFT_MAC_COMMAND_TEST_PRIVATE_ENV"
        try #require(setenv(key, "private", 1) == 0)
        defer { unsetenv(key) }
        let result = try await run(runner, #"printf '%s' "${SHAFT_MAC_COMMAND_TEST_PRIVATE_ENV-unset}""#)
        #expect(result.out == Data("unset".utf8))
    }
}
#endif
