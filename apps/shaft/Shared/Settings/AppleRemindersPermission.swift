import SHAFTKit
import SwiftUI

struct AppleRemindersPermission: View {
    let reminders: AppleRemindersAccess
    let client: APIClient
    let refresh: @MainActor () async throws -> String?

    @Environment(\.openURL) private var openURL
    @State private var request: Request?
    @State private var waitingForPermission = false
    @State private var error: String?

    private enum Request: Equatable {
        case check, allow
    }

    #if os(macOS)
    static var settingsURL: URL? {
        URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Reminders")
    }
    #endif

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            if let problem = reminders.problem {
                Text(problem).foregroundStyle(Color.textSecondary)
            } else {
                AccessNote("Apple Reminders is unavailable on the Mac that runs SHAFT.")
            }
            if waitingForPermission {
                AccessNote("On the Mac that runs SHAFT, allow SHAFT to access Reminders.")
            }
            if let error {
                Text(error).foregroundStyle(Color.warning)
            }
            HStack(spacing: Design.Space.s8) {
                if reminders.state == "needs-reminders" {
                    Button("Allow…") { request = .allow }
                }
                #if os(macOS)
                if reminders.state == "reminders-denied" {
                    Button("Open System Settings…") {
                        if let url = Self.settingsURL { openURL(url) }
                    }
                }
                #endif
                Button("Check again") { request = .check }
                if request != nil { ProgressView().controlSize(.small) }
            }
            .buttonStyle(.bordered)
            .disabled(request != nil)
        }
        .task(id: request) {
            if let request { await run(request) }
        }
        .task(id: waitingForPermission) {
            guard waitingForPermission else { return }
            do {
                try await Task.sleep(for: .seconds(100))
                request = nil
                waitingForPermission = false
                error = String(localized: "Still waiting for Reminders access. Check again after allowing it on the server Mac.")
            } catch {
                // Leaving or reaching ready ends the wait.
            }
        }
        .onDisappear {
            request = nil
            waitingForPermission = false
        }
    }

    private func run(_ request: Request) async {
        defer {
            if !Task.isCancelled {
                self.request = nil
                waitingForPermission = false
            }
        }
        error = nil
        do {
            if request == .check {
                _ = try await refresh()
                return
            }
            _ = try await client.allowAppleReminders()
            try Task.checkCancellation()
            waitingForPermission = true
            while !Task.isCancelled {
                try await Task.sleep(for: .seconds(2))
                do {
                    if let state = try await refresh(), state != "needs-reminders" { return }
                    error = nil
                } catch {
                    if !Task.isCancelled { self.error = APIError.from(error)?.message ?? error.localizedDescription }
                }
            }
        } catch {
            if !Task.isCancelled { self.error = APIError.from(error)?.message ?? error.localizedDescription }
        }
    }
}

enum AppleRemindersListFormat {
    static func detail(_ list: AppleRemindersAccess.List, multipleAccounts: Bool, ready: Bool = true) -> String? {
        var parts: [String] = []
        if multipleAccounts, !list.account.isEmpty { parts.append(list.account) }
        if ready {
            if !list.present {
                parts.append(String(localized: "no longer in Reminders"))
            } else if !list.writable {
                parts.append(String(localized: "read-only"))
            }
        }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }
}
