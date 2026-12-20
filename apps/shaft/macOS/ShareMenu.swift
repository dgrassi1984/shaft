import Foundation
import Observation
import SHAFTKit

enum ShareMenuState: Equatable {
    case on, off, notRegistered

    static func parse(_ output: String) -> Self {
        let lines = output.split(whereSeparator: \.isNewline)
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .filter { !$0.isEmpty }
        // Pluginkit lists each registered copy. Any enabled copy makes SHAFT available.
        if lines.contains(where: { $0.hasPrefix("+") }) { return .on }
        return lines.isEmpty ? .notRegistered : .off
    }
}

@MainActor @Observable
final class ShareMenu {
    static let shared = ShareMenu()

    private(set) var state: ShareMenuState?
    /// While the switch is being turned. A refresh never disables it, so a click that also brings the window forward
    /// is not lost.
    private(set) var changing = false
    private(set) var problem: String?
    var canChange: Bool { MacDevSession.directory == nil }

    /// What macOS says now. A change under way answers for itself, and a change that failed keeps its message until the
    /// state moves or the switch is tried again.
    func refresh() async {
        guard !changing else { return }
        do {
            let now = try await read()
            guard !changing else { return }
            if now != state { problem = nil }
            state = now
        } catch {
            guard !changing else { return }
            problem = error.localizedDescription
        }
    }

    func setEnabled(_ enabled: Bool) async {
        guard !changing, canChange, let state, state != .notRegistered else { return }
        changing = true
        defer { changing = false }
        problem = nil
        do {
            _ = try await run(["-e", enabled ? "use" : "ignore"])
            let now = try await read()
            self.state = now
            if now != (enabled ? .on : .off) {
                problem = String(localized: "The Share menu setting did not change as requested.", table: "ShareMenu")
            }
        } catch {
            problem = error.localizedDescription
        }
    }

    private func read() async throws -> ShareMenuState {
        let result = try await run(["-m", "-A"])
        return ShareMenuState.parse(String(decoding: result.stdout, as: UTF8.self))
    }

    private func run(_ arguments: [String]) async throws -> ProcessResult {
        guard let id = Bundle.main.bundleIdentifier else {
            throw Failure(errorDescription: String(localized: "SHAFT’s bundle identifier is missing.", table: "ShareMenu"))
        }
        let args = arguments + ["-i", id + ".ShareExtension"]
        let result = try await Task.detached {
            try await ProcessRunner().run(URL(fileURLWithPath: "/usr/bin/pluginkit"), args,
                                          env: ProcessInfo.processInfo.environment, stdin: nil)
        }.value
        guard result.succeeded else {
            throw Failure(errorDescription: String(localized: "pluginkit exited with status \(String(result.status)). \(result.said)",
                                                   table: "ShareMenu"))
        }
        return result
    }

    private struct Failure: LocalizedError {
        let errorDescription: String?
    }
}
