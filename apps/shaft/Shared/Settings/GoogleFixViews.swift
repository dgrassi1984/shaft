import SHAFTKit
import SwiftUI
#if os(macOS)
import AppKit
#else
import UIKit
#endif

/// A Google refusal's way out (GoogleFix, §1.5 `fix`) as buttons where the refusal is shown: Google Cloud's Data Access
/// page for the account's project, Log in again (on the Mac that runs SHAFT: GoogleRelogin, the setup's own sign-in),
/// and the login command to copy. The words are short and the app's own (Fix.xcstrings); the server's long message
/// stays the fallback for a refusal without one.
extension GoogleFix {
    /// What is wrong, in a line.
    var summary: String {
        missingScope
            ? String(localized: "Google account “\(alias)” lacks the \(scope ?? "") permission.", table: "Fix")
            : String(localized: "Google account “\(alias)” needs to log in again.", table: "Fix")
    }

    /// What to do, given what this device can do itself (`canLogIn`).
    func steps(canLogIn: Bool) -> String {
        let login = canLogIn ? String(localized: "Then choose Log in again and tick every box.", table: "Fix")
            : String(localized: "Then log in again from the SHAFT app on the Mac that runs SHAFT, or run the copied command there.",
                     table: "Fix")
        guard missingScope else {
            return canLogIn ? String(localized: "Choose Log in again and tick every box.", table: "Fix") : login
        }
        return String(localized: "Add \(scope ?? "") in Google Cloud → Data Access (client \(client)’s project).",
                      table: "Fix") + " " + login
    }
}

/// The steps as buttons, for an alert's actions or a row. `report` says how a login ended.
struct GoogleFixButtons: View {
    let fix: GoogleFix
    let report: @MainActor (String) -> Void
    @Environment(\.openURL) private var openURL
    #if os(macOS)
    @Environment(\.googleRelogin) private var relogin
    #endif

    var body: some View {
        if let console = fix.consoleURL {
            Button(String(localized: "Open Google Cloud", table: "Fix")) { openURL(console) }
        }
        #if os(macOS)
        if let relogin, fix.loginArguments != nil {
            Button(String(localized: "Log in again", table: "Fix")) {
                relogin.start(fix, openURL: { openURL($0) }, report: report)
            }
            .disabled(relogin.running)
        }
        #endif
        Button(String(localized: "Copy command", table: "Fix")) { Self.copy(fix.command) }
    }

    static func copy(_ text: String) {
        #if os(macOS)
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
        #else
        UIPasteboard.general.string = text
        #endif
    }
}

/// Whether this device can log an account in again itself.
struct GoogleFixCapability {
    static func canLogIn(_ fix: GoogleFix, relogin: AnyObject?) -> Bool {
        relogin != nil && fix.loginArguments != nil
    }
}

/// A fix in a list (Access): what is wrong, what to do, the buttons, and how the last login ended.
struct GoogleFixRow: View {
    let fix: GoogleFix
    @State private var outcome: String?
    #if os(macOS)
    @Environment(\.googleRelogin) private var relogin
    private var canLogIn: Bool { GoogleFixCapability.canLogIn(fix, relogin: relogin) }
    #else
    private var canLogIn: Bool { false }
    #endif

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            Label(fix.summary, systemImage: "exclamationmark.triangle")
                .foregroundStyle(Color.textPrimary)
            Text(fix.steps(canLogIn: canLogIn))
                .font(.footnote).foregroundStyle(Color.textSecondary)
            HStack(spacing: Design.Space.s16) {
                GoogleFixButtons(fix: fix) { outcome = $0 }
            }
            .buttonStyle(.borderless)
            .foregroundStyle(Color.brand)
            if let outcome {
                Text(outcome).font(.footnote).foregroundStyle(Color.textSecondary)
            }
        }
    }
}

#if os(macOS)
extension EnvironmentValues {
    /// Log in again on the server (MacSetup.googleRelogin), from the Mac app: nil on iOS. It works only where the server
    /// runs on this Mac (the consent's loopback answer must reach the server), which it finds out when asked.
    @Entry var googleRelogin: GoogleRelogin? = nil
}

/// Log a Google account in again from where its refusal is shown: the server starts its own `google.login` (loopback
/// only: `POST /app/v1/google/<alias>/login`, reached through LocalServer.loopback), the app opens Google's consent page
/// in this Mac's browser, then asks how it went and says it in a line. Whatever checkout the server runs from, the
/// login is that server's.
@MainActor
@Observable
final class GoogleRelogin {
    /// The session's server at its loopback port, or nil when the server is not this Mac's.
    private let locate: @MainActor () async -> APIClient?
    private(set) var running = false
    @ObservationIgnored private var task: Task<Void, Never>?
    /// How long the app asks after the consent page opened: the server waits 300 s for the browser.
    static let waitSeconds = 320

    init(locate: @escaping @MainActor () async -> APIClient?) {
        self.locate = locate
    }

    func start(_ fix: GoogleFix, openURL: @escaping @MainActor (URL) -> Void, report: @escaping @MainActor (String) -> Void) {
        guard !running, fix.loginArguments != nil else { return }
        running = true
        task = Task {
            defer { self.running = false }
            guard let client = await locate() else {
                report(String(localized: "Log in again works in the SHAFT app on the Mac that runs SHAFT. Copy the command and run it there.",
                              table: "Fix"))
                return
            }
            do {
                let url = try await client.startGoogleLogin(fix.alias)
                guard url.scheme == "https", url.host() == "accounts.google.com" else {
                    report(String(localized: "Log in again failed: the server did not give Google's page.", table: "Fix"))
                    return
                }
                openURL(url)
                for _ in 0..<Self.waitSeconds / 2 {
                    try await Task.sleep(for: .seconds(2))
                    let state = try await client.googleLogin(fix.alias)
                    switch state.state {
                    case "done": report(Self.done(missing: state.missing ?? [], fix: fix)); return
                    case "failed": report(String(localized: "Log in again failed: \(state.error ?? "")", table: "Fix")); return
                    case "waiting": continue
                    default: report(String(localized: "Log in again failed: the server lost the login.", table: "Fix")); return
                    }
                }
                report(String(localized: "Log in again failed: no answer from the browser.", table: "Fix"))
            } catch {
                guard !APIError.isCancellation(error) else { return }
                let said = APIError.from(error)?.message ?? error.localizedDescription
                report(String(localized: "Log in again failed: \(said)", table: "Fix"))
            }
        }
    }

    /// The login's answer in a line: still missing what the fix was for (Data Access not updated yet), or done.
    static func done(missing: [String], fix: GoogleFix) -> String {
        let wanted = (fix.scope ?? "").split(separator: ",").map { $0.trimmingCharacters(in: .whitespaces) }
        let still = wanted.filter(Set(missing).contains)
        if !still.isEmpty {
            return String(localized: "Logged in again, but Google still did not grant \(still.joined(separator: ", ")): add it in Google Cloud → Data Access first, then log in again.",
                          table: "Fix")
        }
        return String(localized: "Logged in again. Try again now.", table: "Fix")
    }
}
#endif
