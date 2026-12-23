#if os(macOS)
import Foundation
import Synchronization
import Testing
@testable import SHAFTKit

struct ProcessRunnerTests {
    @Test func streamsStdoutBeforeThePipeCloses() async throws {
        let folder = try temporaryFolder("process-line")
        defer { try? FileManager.default.removeItem(at: folder) }
        let receivedFirst = folder.appending(path: "received-first")
        let arrivals = Mutex<[String]>([])
        let result = try await ProcessRunner().run(
            URL(fileURLWithPath: "/bin/sh"), ["-c", """
                echo first
                remaining=60
                while [ "$remaining" -gt 0 ]; do
                    if [ -f "$1" ]; then echo second; exit 0; fi
                    sleep 1
                    remaining=$((remaining - 1))
                done
                exit 1
                """, "sh", receivedFirst.path],
            env: ["PATH": "/bin"], stdin: nil,
            onLine: { line in
                arrivals.withLock { $0.append(line) }
                if line == "first" { _ = FileManager.default.createFile(atPath: receivedFirst.path, contents: nil) }
            }
        )

        #expect(arrivals.withLock { $0 } == ["first", "second"])
        #expect(result.status == 0)
        #expect(result.stdout == Data("first\nsecond\n".utf8))
    }

    @Test func deliversFinalLineWithoutNewline() async throws {
        let lines = Mutex<[String]>([])
        let result = try await ProcessRunner().run(
            URL(fileURLWithPath: "/bin/sh"), ["-c", "printf 'first\nlast'"],
            env: [:], stdin: nil,
            onLine: { line in lines.withLock { $0.append(line) } }
        )

        #expect(lines.withLock { $0 } == ["first", "last"])
        #expect(result.stdout == Data("first\nlast".utf8))
    }
}
#endif
