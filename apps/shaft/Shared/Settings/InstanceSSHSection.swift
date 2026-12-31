import SHAFTKit
import SwiftUI

struct InstanceSSHSheetTarget: Identifiable {
    enum Destination {
        case add
        case review(SSHHost)
        case history(SSHHost)
    }

    let store: InstanceSSHStore
    let destination: Destination

    var id: String {
        switch destination {
        case .add: "add"
        case .review(let host): "review:\(host.id)"
        case .history(let host): "history:\(host.id)"
        }
    }

    @MainActor @ViewBuilder func sheet() -> some View {
        switch destination {
        case .add: AddSSHHostSheet(store: store)
        case .review(let host): ReviewSSHHostKeySheet(store: store, host: host)
        case .history(let host): SSHHostHistorySheet(store: store, host: host)
        }
    }
}

struct InstanceSSHSection: View {
    let store: InstanceSSHStore
    @Binding var sheet: InstanceSSHSheetTarget?

    var body: some View {
        if !store.unsupported {
            Section {
                LoadWarnings(store.loadError) { await store.load() }
                if let hosts = store.hosts {
                    if hosts.isEmpty && store.loadError == nil {
                        Text("No SSH hosts yet.").foregroundStyle(Color.textSecondary)
                    }
                    ForEach(hosts) { host in
                        SSHHostRow(store: store, host: host, sheet: $sheet)
                            .id("\(store.instance)/\(host.id)")
                    }
                    Button("Add Host…") { sheet = InstanceSSHSheetTarget(store: store, destination: .add) }
                        .foregroundStyle(Color.brand)
                        .disabled(store.busy)
                } else if store.loadError == nil {
                    LoadPending("Loading SSH hosts…")
                }
            } header: {
                Text("SSH hosts")
            } footer: {
                Text("SHAFT makes the connection, so the instance never sees the key. It reaches only these hosts. On a card, Run approves one run. You can also allow the same request for a while.")
                    .foregroundStyle(Color.textSecondary)
            }
            .listRowBackground(Color.elevated)
        }
    }
}

private struct SSHHostRow: View {
    private enum Confirmation { case free, remove }

    let store: InstanceSSHStore
    let host: SSHHost
    @Binding var sheet: InstanceSSHSheetTarget?
    @State private var confirmation: Confirmation?
    @State private var error: String?

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            Text(verbatim: host.label).font(.body.weight(.medium)).foregroundStyle(Color.textPrimary)
            Text(verbatim: "\(host.user)@\(host.host):\(host.port)")
                .font(.footnote.monospaced()).foregroundStyle(Color.textSecondary)
            switch host.state {
            case .ok:
                Text("Host key confirmed").foregroundStyle(Color.textSecondary)
            case .hostKeyChanged:
                Text("The host key changed. SHAFT cannot connect until you trust the new key.")
                    .foregroundStyle(Color.warning)
                Button("Review New Key…") {
                    sheet = InstanceSSHSheetTarget(store: store, destination: .review(host))
                }
                    .foregroundStyle(Color.brand)
            case .unknown:
                Text("Unknown host state").foregroundStyle(Color.warning)
            }
            if host.state != .hostKeyChanged, host.problem != nil || host.tested != nil {
                SSHTestResult(host: host)
            }
            Picker("Commands", selection: Binding(
                get: { host.mode },
                set: { mode in
                    guard mode != host.mode else { return }
                    switch mode {
                    case .free: confirmation = .free
                    case .ask: perform { try await store.setMode(id: host.id, mode: .ask) }
                    case .unknown: break
                    }
                }
            )) {
                if host.mode == .unknown { Text("Unknown mode").tag(SSHHost.Mode.unknown) }
                Text("Ask me each time").tag(SSHHost.Mode.ask)
                Text("Run freely").tag(SSHHost.Mode.free)
            }
            .pickerStyle(.menu)
            HStack(spacing: Design.Space.s16) {
                Button("Test") { perform { _ = try await store.test(id: host.id) } }
                Button("Copy Public Key") { Clipboard.copy(host.publicKey) }
            }
            .foregroundStyle(Color.brand)
            HStack(spacing: Design.Space.s16) {
                Button("History") { sheet = InstanceSSHSheetTarget(store: store, destination: .history(host)) }
                    .foregroundStyle(Color.brand)
                Button("Remove", role: .destructive) { confirmation = .remove }
                    .foregroundStyle(Color.danger)
            }
            if let error { Text(verbatim: error).foregroundStyle(Color.warning) }
        }
        .buttonStyle(.borderless)
        .disabled(store.busy)
        .confirmationDialog(confirmation == .free ? "Run commands freely?" : "Remove SSH host?",
                            isPresented: Binding(
                                get: { confirmation != nil },
                                set: { if !$0 { confirmation = nil } }
                            ), titleVisibility: .visible, presenting: confirmation) { action in
            switch action {
            case .free:
                Button("Run Freely", role: .destructive) {
                    perform { try await store.setMode(id: host.id, mode: .free) }
                }
            case .remove:
                Button("Remove", role: .destructive) { perform { try await store.remove(id: host.id) } }
            }
        } message: { action in
            switch action {
            case .free:
                Text("The instance can do anything \(host.user) can do on \(host.host), including in its own autonomous cycles, without asking you.")
            case .remove:
                Text("You can also delete this public key’s line from ~/.ssh/authorized_keys for \(host.user) on \(host.host).")
            }
        }
    }

    private func perform(_ action: @escaping @MainActor () async throws -> Void) {
        Task {
            error = nil
            do { try await action() }
            catch { self.error = APIError.from(error)?.message }
        }
    }
}

struct AddSSHHostSheet: View {
    let store: InstanceSSHStore
    @Environment(\.dismiss) private var dismiss
    @State private var label = ""
    @State private var address = ""
    @State private var portText = "22"
    @State private var user = ""
    @State private var scan: SSHScan?
    @State private var added: SSHHost?
    @State private var tested: SSHHost?
    @State private var working = false
    @State private var error: String?

    var body: some View {
        NavigationStack {
            Form {
                if let added {
                    Section {
                        Text("Add this line to ~/.ssh/authorized_keys of \(added.user) on \(added.host)")
                        SSHVerbatim(added.publicKey)
                        Button("Copy") { Clipboard.copy(added.publicKey) }
                        Button("Test") {
                            perform {
                                tested = nil
                                tested = try await store.test(id: added.id)
                            }
                        }
                        if let tested { SSHTestResult(host: tested) }
                    } header: {
                        Text("Public Key")
                    }
                } else if let scan {
                    Section {
                        LabeledContent("Address") {
                            Text(verbatim: "\(scan.host):\(scan.port)").font(.body.monospaced())
                        }
                        SSHFingerprint("Fingerprint", value: scan.fingerprint)
                        SSHFingerprintInstructions(keyType: scan.keyType)
                        Button("Trust This Host") {
                            perform { added = try await store.add(label: label.trimmed, user: user.trimmed, scan: scan) }
                        }
                        Button("Back") {
                            self.scan = nil
                            error = nil
                        }
                    } header: {
                        Text("Verify the Host Key")
                    }
                } else {
                    Section {
                        TextField("Name", text: $label)
                        TextField("Address", text: $address)
                        TextField("Port", text: $portText)
                            #if os(iOS)
                            .keyboardType(.numberPad)
                            #endif
                        TextField("User", text: $user)
                    } footer: {
                        Text("Use a dedicated user without administrator rights.")
                            .foregroundStyle(Color.textSecondary)
                    }
                    .autocorrectionDisabled()
                    #if os(iOS)
                    .textInputAutocapitalization(.never)
                    #endif
                    Button("Scan Host") { startScan() }
                        .disabled(!canScan)
                }
                if working { ProgressView() }
                if let error { Text(verbatim: error).foregroundStyle(Color.warning) }
            }
            .listRowBackground(Color.elevated)
            .disabled(working)
            .sshSheetStyle()
            .uxScreen("settings.instance.ssh.add")
            .navigationTitle("Add SSH Host")
            .toolbar {
                if added == nil {
                    ToolbarItem(placement: .cancellationAction) {
                        Button("Cancel") { dismiss() }.disabled(working)
                    }
                } else {
                    ToolbarItem(placement: .confirmationAction) {
                        Button("Done") { dismiss() }.disabled(working)
                    }
                }
            }
        }
        .interactiveDismissDisabled(working)
        .staysThroughQuit()
    }

    private var canScan: Bool {
        guard let port = Int(portText.trimmed), (1...65535).contains(port) else { return false }
        return !label.trimmed.isEmpty && !address.trimmed.isEmpty && !user.trimmed.isEmpty
    }

    private func startScan() {
        guard let port = Int(portText.trimmed), canScan else { return }
        let host = address.trimmed
        perform { scan = try await store.scan(host: host, port: port) }
    }

    private func perform(_ action: @escaping @MainActor () async throws -> Void) {
        guard !working else { return }
        working = true
        error = nil
        Task {
            defer { working = false }
            do { try await action() }
            catch { self.error = APIError.from(error)?.message }
        }
    }
}

private struct ReviewSSHHostKeySheet: View {
    let store: InstanceSSHStore
    let host: SSHHost
    @Environment(\.dismiss) private var dismiss
    @State private var review: InstanceSSHStore.Review?
    @State private var trusting = false
    @State private var error: String?
    @State private var attempt = 0

    var body: some View {
        NavigationStack {
            Form {
                LabeledContent("Host") { Text(verbatim: host.label) }
                SSHFingerprint("Old fingerprint", value: host.fingerprint)
                if let review {
                    LabeledContent("Scanned address") {
                        Text(verbatim: "\(review.scan.host):\(review.scan.port)").font(.body.monospaced())
                    }
                    SSHFingerprint("New fingerprint", value: review.scan.fingerprint)
                    SSHFingerprintInstructions(keyType: review.scan.keyType)
                    Button("Trust New Key") {
                        trusting = true
                        error = nil
                        Task {
                            defer { trusting = false }
                            do {
                                try await store.trust(review)
                                dismiss()
                            } catch { self.error = APIError.from(error)?.message }
                        }
                    }
                    .disabled(trusting)
                } else if error == nil {
                    ProgressView("Scanning host…")
                } else {
                    Button("Try again") { attempt += 1 }
                }
                if let error { Text(verbatim: error).foregroundStyle(Color.warning) }
            }
            .sshSheetStyle()
            .uxScreen("settings.instance.ssh.review")
            .navigationTitle("Review New Key")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }.disabled(trusting)
                }
            }
            .task(id: attempt) {
                error = nil
                do { review = try await store.scanNewKey(for: host) }
                catch { self.error = APIError.from(error)?.message }
            }
        }
        .interactiveDismissDisabled(trusting)
    }
}

private struct SSHHostHistorySheet: View {
    let store: InstanceSSHStore
    let host: SSHHost
    @Environment(\.dismiss) private var dismiss
    @State private var runs: [SSHRun]?
    @State private var read = ReadState()

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    LoadWarnings(read.failure) { await load() }
                    if read.isEmpty(hasRows: runs?.isEmpty == false) {
                        Text("No runs yet.").foregroundStyle(Color.textSecondary)
                    } else if read.isPending(hasRows: runs?.isEmpty == false) {
                        LoadPending("Loading history…")
                    }
                    if let runs {
                        ForEach(runs) { run in
                            VStack(alignment: .leading, spacing: Design.Space.s4) {
                                SSHVerbatim(run.what)
                                Text(run.at.formatted(date: .abbreviated, time: .shortened))
                                Text(state(run.state))
                                switch run.how {
                                case "approved": Text("Approved")
                                case "allowed": Text("Allowed for a while")
                                case "free": Text("Ran freely")
                                default: Text("Unknown approval mode")
                                }
                                if let exit = run.exit { Text("Exit code \(exit)") }
                                if let seconds = run.seconds { Text("\(seconds.formatted()) seconds") }
                            }
                            .foregroundStyle(Color.textSecondary)
                        }
                    }
                } header: {
                    Text(verbatim: host.label)
                }
                .listRowBackground(Color.elevated)
            }
            .sshSheetStyle()
            .uxScreen("settings.instance.ssh.history")
            .navigationTitle("SSH History")
            .toolbar {
                ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } }
            }
            .task(id: host.id) { await load() }
        }
    }

    private func load() async {
        do {
            let answer = try await store.log(id: host.id)
            guard !Task.isCancelled else { return }
            runs = answer
            read.succeed()
        } catch {
            if !Task.isCancelled { read.fail(error) }
        }
    }

    private func state(_ state: SSHRun.State) -> LocalizedStringKey {
        switch state {
        case .running: "Running"
        case .done: "Completed"
        case .failed: "Failed"
        case .unknown: "Unknown"
        }
    }
}

private struct SSHTestResult: View {
    let host: SSHHost

    var body: some View {
        if let problem = host.problem {
            Text("Connection test failed: \(problem)").foregroundStyle(Color.warning)
        } else if let tested = host.tested {
            Text("Connection test succeeded on \(tested.formatted(date: .abbreviated, time: .shortened)).")
                .foregroundStyle(Color.textSecondary)
        } else {
            Text("No connection test result.").foregroundStyle(Color.textSecondary)
        }
    }
}

/// A value shown exactly as it is. A long one breaks at any character: left to itself the text system adds a hyphen
/// where it breaks, which reads as part of a fingerprint or a key. Copied from its menu, without those break points.
private struct SSHVerbatim: View {
    let value: String

    init(_ value: String) { self.value = value }

    var body: some View {
        Text(verbatim: value.map(String.init).joined(separator: "\u{200B}"))
            .font(.body.monospaced())
            .fixedSize(horizontal: false, vertical: true)
            .accessibilityLabel(Text(verbatim: value))
            .contextMenu { Button("Copy") { Clipboard.copy(value) } }
    }
}

private struct SSHFingerprint: View {
    let title: LocalizedStringKey
    let value: String

    init(_ title: LocalizedStringKey, value: String) {
        self.title = title
        self.value = value
    }

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            Text(title).foregroundStyle(Color.textSecondary)
            SSHVerbatim(value)
        }
    }
}

private struct SSHFingerprintInstructions: View {
    let keyType: String

    var body: some View {
        Text("Compare the fingerprint with the one from the host itself.")
        if let file {
            Text(verbatim: "ssh-keygen -lf /etc/ssh/ssh_host_\(file)_key.pub")
                .font(.body.monospaced()).textSelection(.enabled)
        } else {
            Text("On the host, run ssh-keygen -lf with the public host key file for \(keyType).")
        }
    }

    private var file: String? {
        switch keyType {
        case "ssh-ed25519": "ed25519"
        case "ssh-rsa", "rsa-sha2-256", "rsa-sha2-512": "rsa"
        case "ssh-dss": "dsa"
        case "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521": "ecdsa"
        default: nil
        }
    }
}

private extension View {
    func sshSheetStyle() -> some View {
        self
            .formStyle(.grouped)
            .scrollContentBackground(.hidden)
            .background(Color.canvas.ignoresSafeArea())
            #if os(macOS)
            .frame(minWidth: 460, idealWidth: 520, minHeight: 340, idealHeight: 420)
            #else
            .navigationBarTitleDisplayMode(.inline)
            #endif
    }
}

private extension String {
    var trimmed: String { trimmingCharacters(in: .whitespacesAndNewlines) }
}
