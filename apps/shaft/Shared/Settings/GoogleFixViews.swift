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

enum GoogleDocumentsAccessCopy {
    static var title: LocalizedStringKey { "Google Docs it may propose changes to" }
    static var explanation: LocalizedStringKey { "The instance can propose changes to the documents you choose. A change is made only when you press Apply on its card." }
    static var chooseOnServer: LocalizedStringKey { "Choose new documents in SHAFT on the Mac that runs it or on the web Access page." }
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
    var refresh: (() async -> Void)?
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
                GoogleFixButtons(fix: fix) {
                    outcome = $0
                    if let refresh { Task { await refresh() } }
                }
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

    func localClient() async -> APIClient? { await locate() }

    private enum BrowserFailure {
        case notLocal, invalidPage, lost, timedOut
        case request(APIError)
    }

    func start(_ fix: GoogleFix, openURL: @escaping @MainActor (URL) -> Void, report: @escaping @MainActor (String) -> Void) {
        guard fix.loginArguments != nil else { return }
        follow(
            start: { try await $0.startGoogleLogin(fix.alias) },
            status: { client in
                let state = try await client.googleLogin(fix.alias)
                return (state.state, state)
            },
            openURL: openURL,
            finish: { state in
                if state.state == "done" {
                    report(Self.done(missing: state.missing ?? [], fix: fix))
                } else {
                    report(String(localized: "Log in again failed: \(state.error ?? "")", table: "Fix"))
                }
            },
            failed: { failure in
                let message = switch failure {
                case .notLocal:
                    String(localized: "Log in again works in the SHAFT app on the Mac that runs SHAFT. Copy the command and run it there.",
                           table: "Fix")
                case .invalidPage:
                    String(localized: "Log in again failed: the server did not give Google's page.", table: "Fix")
                case .lost:
                    String(localized: "Log in again failed: the server lost the login.", table: "Fix")
                case .timedOut:
                    String(localized: "Log in again failed: no answer from the browser.", table: "Fix")
                case .request(let error):
                    String(localized: "Log in again failed: \(error.message)", table: "Fix")
                }
                report(message)
            }
        )
    }

    func chooseDocuments(alias: String, instance: String, openURL: @escaping @MainActor (URL) -> Void,
                         finish: @escaping @MainActor (GoogleDocumentsState) async -> Void,
                         failed: @escaping @MainActor (String?, GoogleFix?) -> Void) {
        follow(
            start: { try await $0.startGoogleDocuments(alias, instance: instance) },
            status: { client in
                let state = try await client.googleDocuments(alias)
                return (state.state, state)
            },
            openURL: openURL, finish: finish,
            failed: { failure in
                switch failure {
                case .notLocal: failed(nil, nil)
                case .invalidPage: failed(String(localized: "The server did not give Google's page."), nil)
                case .lost: failed(String(localized: "The server lost the document picker."), nil)
                case .timedOut: failed(String(localized: "No answer from the browser."), nil)
                case .request(let error):
                    let fix: GoogleFix?
                    if case .server(_, let refusal) = error { fix = refusal.fix } else { fix = nil }
                    failed(error.message, fix)
                }
            }
        )
    }

    #if os(macOS)
    func addAccount(alias: String, address: String, client: String,
                    openURL: @escaping @MainActor (URL) -> Void,
                    finish: @escaping @MainActor (GoogleLoginState) -> Void,
                    failed: @escaping @MainActor (String) -> Void) -> Task<Void, Never>? {
        follow(
            start: { local in
                // Let the POST finish so a cancellation cannot reach the server before it.
                try await Task { try await local.startGoogleLogin(alias, address: address, client: client) }.value
            },
            status: { client in
                let state = try await client.googleLogin(alias)
                return (state.state, state)
            },
            openURL: openURL,
            finish: finish,
            failed: { failure in
                let message = switch failure {
                case .notLocal: "Add an account in the SHAFT app on the Mac that runs SHAFT."
                case .invalidPage: "The server did not give Google's sign-in page."
                case .lost: "The server lost the sign-in."
                case .timedOut: "No answer from the browser."
                case .request(let error): error.message
                }
                failed(message)
            },
            cancel: { local in
                // This request has its own task because the task polling the sign-in was cancelled.
                do {
                    let state = try await Task { try await local.cancelGoogleLogin(alias) }.value
                    if state.state == "done" { finish(state) }
                } catch {
                    failed(APIError.from(error)?.message ?? "SHAFT could not cancel Google sign-in.")
                }
            }
        )
    }
    #endif

    @discardableResult
    private func follow<Result>(
        start: @escaping @MainActor (APIClient) async throws -> URL,
        status: @escaping @MainActor (APIClient) async throws -> (String, Result),
        openURL: @escaping @MainActor (URL) -> Void,
        finish: @escaping @MainActor (Result) async -> Void,
        failed: @escaping @MainActor (BrowserFailure) -> Void,
        cancel: (@MainActor (APIClient) async -> Void)? = nil
    ) -> Task<Void, Never>? {
        guard !running else { return nil }
        running = true
        task = Task {
            defer { self.running = false }
            guard let client = await locate() else {
                if !Task.isCancelled { failed(.notLocal) }
                return
            }
            guard !Task.isCancelled else { return }
            do {
                let url = try await start(client)
                try Task.checkCancellation()
                guard url.scheme == "https", url.host() == "accounts.google.com" else {
                    failed(.invalidPage)
                    return
                }
                openURL(url)
                for _ in 0..<Self.waitSeconds / 2 {
                    try await Task.sleep(for: .seconds(2))
                    let (state, result) = try await status(client)
                    try Task.checkCancellation()
                    switch state {
                    case "done", "failed": await finish(result); return
                    case "waiting": continue
                    default:
                        failed(.lost)
                        return
                    }
                }
                failed(.timedOut)
            } catch {
                if Task.isCancelled {
                    await cancel?(client)
                } else if let error = APIError.from(error) {
                    failed(.request(error))
                }
            }
        }
        return task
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

/// The browser picker is available only through the paired server's loopback connection.
struct GoogleDocumentsPicker: View {
    let alias: String
    let instance: String
    let hasScope: Bool
    var refresh: (() async -> Void)?
    @Environment(\.googleRelogin) private var relogin
    @Environment(\.openURL) private var openURL
    @State private var local: Bool?
    @State private var choosing = false
    @State private var result: GoogleDocumentsState?
    @State private var error: String?
    @State private var fix: GoogleFix?

    var body: some View {
        Group {
            switch local {
            case true?:
                Button("Choose Documents…", action: choose)
                    .disabled(!hasScope || relogin?.running != false)
            case false?:
                Text(GoogleDocumentsAccessCopy.chooseOnServer)
                    .font(.footnote).foregroundStyle(Color.textSecondary)
            case nil:
                ProgressView().controlSize(.small)
            }
        }
        .task {
            local = (await relogin?.localClient()) != nil
        }
        .onChange(of: relogin?.running) { _, running in
            if running != true { choosing = false }
        }
        if choosing {
            ProgressView("Waiting for Google…").controlSize(.small)
        }
        if let result {
            if let granted = result.granted, !granted.isEmpty {
                Text("Documents granted: \(granted.map(\.name).joined(separator: ", "))")
                    .font(.footnote).foregroundStyle(Color.textSecondary)
            }
            ForEach(Array((result.refused ?? []).enumerated()), id: \.offset) { _, refusal in
                Text(verbatim: refusal).font(.footnote).foregroundStyle(Color.warning)
            }
        }
        if let error {
            Text(verbatim: error).font(.footnote).foregroundStyle(Color.warning)
        }
        if let fix { GoogleFixRow(fix: fix, refresh: refresh) }
    }

    private func choose() {
        guard let relogin, !relogin.running else { return }
        choosing = true
        result = nil
        error = nil
        fix = nil
        relogin.chooseDocuments(alias: alias, instance: instance, openURL: { openURL($0) }, finish: { answer in
            result = answer
            if answer.state == "done" {
                await refresh?()
            } else {
                error = answer.error.flatMap { $0.isEmpty ? nil : $0 }
                    ?? String(localized: "Google did not grant any documents.")
            }
            choosing = false
        }, failed: { reason, repair in
            if let reason {
                error = reason
            } else {
                local = false
            }
            fix = repair
            choosing = false
        })
    }
}
#endif
