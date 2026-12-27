import SHAFTKit
import SwiftUI

struct RemarkableSettingsPane: View {
    let client: APIClient
    #if os(macOS)
    @Environment(\.serverKeys) private var serverKeys
    #endif
    @State private var status: RemarkableStatus?
    @State private var code = ""
    @State private var busy = false
    @State private var failure: String?
    @State private var readFailure: String?
    @State private var confirmingUnpair = false

    private var localClient: APIClient? {
        #if os(macOS)
        if serverKeys?.reach == .here { return try? serverKeys?.localClient() }
        #endif
        return nil
    }

    var body: some View {
        Section {
            if let status {
                if status.paired {
                    Text("Paired")
                } else if readFailure == nil {
                    Text("Not paired")
                }
                if let localClient {
                    if status.paired {
                        Button("Unpair", role: .destructive) { confirmingUnpair = true }
                            .disabled(busy)
                    } else {
                        RemarkableCodeFields(connectUrl: status.connectUrl, code: $code)
                            .disabled(busy)
                        Button("Pair") { Task { await update(using: localClient, pair: true) } }
                            .disabled(busy || code.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    }
                } else {
                    Text("Pair the tablet on the Mac that runs SHAFT.")
                        .font(.footnote).foregroundStyle(Color.textSecondary)
                }
            }
            if busy { ProgressView().controlSize(.small) }
            if let failure {
                Text(failure).font(.footnote).foregroundStyle(Color.danger)
            }
            if let readFailure {
                Text(readFailure).font(.footnote).foregroundStyle(Color.danger)
                Button("Try again") { Task { await load() } }.disabled(busy)
            }
        }
        .listRowBackground(Color.elevated)
        .settingsForm()
        .task { await load() }
        .confirmationDialog("Unpair reMarkable?", isPresented: $confirmingUnpair, titleVisibility: .visible) {
            if let localClient {
                Button("Unpair", role: .destructive) { Task { await update(using: localClient, pair: false) } }
            }
            Button("Cancel", role: .cancel) {}
        }
    }

    private func load() async {
        guard !busy else { return }
        busy = true
        defer { busy = false }
        do {
            let loaded = try await client.remarkableStatus()
            guard !Task.isCancelled else { return }
            status = loaded
            readFailure = nil
            failure = nil
        } catch {
            guard !Task.isCancelled, let error = APIError.from(error) else { return }
            failure = nil
            readFailure = error.status == 404 ? String(localized: "This needs a newer SHAFT server.") : error.message
        }
    }

    private func update(using local: APIClient, pair: Bool) async {
        guard !busy else { return }
        busy = true
        failure = nil
        defer { busy = false }
        do {
            if pair {
                status = try await local.pairRemarkable(code: code)
                code = ""
            } else {
                status = try await local.unpairRemarkable()
            }
            readFailure = nil
        } catch {
            if !APIError.isCancellation(error) {
                failure = APIError.from(error)?.message ?? error.localizedDescription
            }
        }
    }
}

struct RemarkableCodeFields: View {
    let connectUrl: String
    @Binding var code: String

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            if let url = URL(string: connectUrl) {
                Link("Get a code", destination: url).foregroundStyle(Color.brand)
            }
            TextField("8-letter code", text: $code)
        }
    }
}
