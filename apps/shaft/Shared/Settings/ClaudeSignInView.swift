import SHAFTKit
import SwiftUI

/// Read from the containing pane, which is present before the server confirms the row is available.
struct ClaudePlanRefresh: ViewModifier {
    let signIn: ClaudeSignIn?
    @Environment(\.scenePhase) private var scenePhase

    func body(content: Content) -> some View {
        content.task(id: scenePhase == .active ? signIn.map(ObjectIdentifier.init) : nil) {
            if scenePhase == .active { await signIn?.refresh() }
        }
    }
}

struct ClaudeSignInView: View {
    let signIn: ClaudeSignIn
    var optional = false
    @Environment(\.openURL) private var openURL
    @State private var code = ""
    @State private var confirmRestart = false

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            Text("Claude", tableName: "Fix").font(.headline)
            if optional && signIn.phase != .elsewhere {
                Text("Optional sign-in for Claude Code routing.", tableName: "Fix")
                    .font(.footnote).foregroundStyle(Color.textSecondary)
            }
            if let plan = signIn.plan {
                Text(status(plan.login))
                if let expires = plan.expires {
                    Text("Estimated expiry: \(expires)", tableName: "Fix")
                        .font(.footnote).foregroundStyle(Color.textSecondary)
                }
                if let problem = plan.problem {
                    Text(verbatim: problem).font(.footnote).foregroundStyle(Color.textSecondary)
                }
            }
            if let problem = signIn.visibleProblem {
                Text(message(problem)).font(.footnote).foregroundStyle(Color.danger)
            }
            actions
        }
        .buttonStyle(.borderless)
        .task(id: signIn.isPolling) {
            if signIn.isPolling { await signIn.follow() }
        }
        .onChange(of: signIn.phase) { _, phase in
            if case .waiting = phase { return }
            code = ""
        }
        .onDisappear { code = "" }
        .alert(String(localized: "Restart Claude sign-in?", table: "Fix"), isPresented: $confirmRestart) {
            Button(String(localized: "Cancel", table: "Fix"), role: .cancel) { signIn.dismissRestart() }
            Button(String(localized: "Restart Sign-In", table: "Fix")) { start(restart: true) }
        } message: {
            Text("Restarting ends any Claude sign-in in progress on the server.", tableName: "Fix")
        }
    }

    @ViewBuilder
    private var actions: some View {
        switch signIn.phase {
        case .elsewhere, .idle:
            if signIn.phase == .elsewhere {
                Text("Sign in or renew in SHAFT on the Mac that runs it.", tableName: "Fix")
                    .font(.footnote).foregroundStyle(Color.textSecondary)
            }
            if signIn.visibleProblem == .readPlan {
                Button(String(localized: "Try Again", table: "Fix")) { Task { await signIn.refresh() } }
            } else if signIn.canSignIn, let plan = signIn.plan {
                Button(plan.login == .missing ? String(localized: "Sign In", table: "Fix")
                       : String(localized: "Renew", table: "Fix")) { start() }
            }
        case .starting:
            ProgressView { Text("Opening Claude sign-in…", tableName: "Fix") }.controlSize(.small)
        case .waiting(let url):
            Text("Finish in the browser", tableName: "Fix")
            Button(String(localized: "Open Claude in Browser", table: "Fix")) { openURL(url) }
            if !signIn.codeSubmitted {
                SecureField(String(localized: "Code (only if Claude shows one)", table: "Fix"), text: $code)
                    .textFieldStyle(.roundedBorder)
                    .disabled(signIn.submitting)
                    .onSubmit(submit)
                Button(String(localized: "Submit Code", table: "Fix"), action: submit)
                    .disabled(code.isEmpty || signIn.submitting)
            }
            if signIn.submitting || signIn.codeSubmitted {
                ProgressView { Text("Waiting for Claude…", tableName: "Fix") }.controlSize(.small)
            }
            cancel
        case .checking:
            ProgressView { Text("Checking Claude sign-in…", tableName: "Fix") }.controlSize(.small)
            cancel
        case .cancelling:
            ProgressView { Text("Cancelling Claude sign-in…", tableName: "Fix") }.controlSize(.small)
        case .confirmRestart:
            Button(String(localized: "Restart Sign-In", table: "Fix")) { confirmRestart = true }
        case .failed:
            Button(String(localized: "Try Again", table: "Fix")) { start() }
        }
    }

    private var cancel: some View {
        Button(String(localized: "Cancel", table: "Fix")) { Task { await signIn.cancel() } }
            .disabled(signIn.submitting)
    }

    private func start(restart: Bool = false) {
        Task {
            if let url = await signIn.start(restart: restart) { openURL(url) }
            if signIn.phase == .confirmRestart { confirmRestart = true }
        }
    }

    private func submit() {
        guard !code.isEmpty, !signIn.submitting else { return }
        let pasted = code
        code = ""
        Task { await signIn.submit(code: pasted) }
    }

    private func status(_ login: ClaudePlanStatus.Login) -> String {
        switch login {
        case .ok: String(localized: "Signed in", table: "Fix")
        case .expired: String(localized: "Expired", table: "Fix")
        case .missing: String(localized: "Not signed in", table: "Fix")
        }
    }

    private func message(_ problem: ClaudeSignIn.Problem) -> String {
        switch problem {
        case .readPlan: String(localized: "Could not read the Claude plan status.", table: "Fix")
        case .start: String(localized: "Could not start Claude sign-in.", table: "Fix")
        case .invalidPage: String(localized: "The server did not give a valid Claude sign-in page.", table: "Fix")
        case .progress: String(localized: "Could not check Claude sign-in progress.", table: "Fix")
        case .lost: String(localized: "The server no longer has this Claude sign-in.", table: "Fix")
        case .code: String(localized: "Could not submit the code. Paste the one-line code shown by Claude.", table: "Fix")
        case .cancel: String(localized: "Could not cancel Claude sign-in.", table: "Fix")
        case .server(let message): message
        }
    }
}
