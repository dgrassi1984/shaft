import SHAFTKit
import SwiftUI

struct MessengerPermission: View {
    let messenger: AccessResponse.Messenger
    let client: APIClient
    let refresh: () async throws -> Bool

    @Environment(\.openURL) private var openURL
    @State private var request: Request?
    @State private var waitingForKey = false
    @State private var error: String?

    private enum Request: Equatable {
        case check, allowSignal
    }

    #if os(macOS)
    static var settingsURL: URL? {
        URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles")
    }
    #endif

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            if let problem = messenger.problem {
                Text(problem).foregroundStyle(Color.textSecondary)
            } else {
                AccessNote("This app is unavailable on the Mac that runs SHAFT.")
            }
            if waitingForKey {
                AccessNote("On the Mac that runs SHAFT, enter your password and choose Always Allow.")
            }
            if let error {
                Text(error).foregroundStyle(Color.warning)
            }
            HStack(spacing: Design.Space.s8) {
                if messenger.state == "needs-keychain" {
                    Button("Allow Signal…") { request = .allowSignal }
                }
                #if os(macOS)
                if messenger.state == "needs-disk-access" {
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
        .task(id: waitingForKey) {
            guard waitingForKey else { return }
            do {
                try await Task.sleep(for: .seconds(100))
                request = nil
                waitingForKey = false
                error = String(localized: "Still waiting for Signal access. Check again after choosing Always Allow.")
            } catch {
                // Leaving or reaching ready ends the wait.
            }
        }
        .onDisappear {
            request = nil
            waitingForKey = false
        }
    }

    private func run(_ request: Request) async {
        defer {
            if !Task.isCancelled {
                self.request = nil
                waitingForKey = false
            }
        }
        error = nil
        do {
            if request == .check {
                _ = try await refresh()
                return
            }
            _ = try await client.allowSignal()
            try Task.checkCancellation()
            waitingForKey = true
            while !Task.isCancelled {
                try await Task.sleep(for: .seconds(2))
                do {
                    if try await refresh() { return }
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
