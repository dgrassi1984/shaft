import SHAFTKit
import SwiftUI

/// A document's ways out besides its Markdown: a Word file (the server converts it, styles and all) saved where the
/// operator picks, and a new Google Doc in one of the operator's Google accounts, as a deck goes to Google Slides.
@MainActor
@Observable
final class DocumentExporter {
    /// The export under way, said under the page.
    private(set) var busy: String?
    /// Accounts to choose from when more than one is signed in.
    var choosing: (path: String, accounts: [DeckGoogleAccount])?
    /// The Google Doc just made.
    var created: URL?

    func word(_ path: String, docs: DocumentsStore, saver: DocumentSaver) {
        guard busy == nil else { return }
        busy = String(localized: "Making a Word file…")
        Task {
            defer { busy = nil }
            do {
                let file = try await docs.downloadWord(path)
                let stem = ((path as NSString).lastPathComponent as NSString).deletingPathExtension
                saver.save(file.data, name: file.filename ?? "\(stem).docx")
            } catch {
                report(error, saver: saver)
            }
        }
    }

    func google(_ path: String, docs: DocumentsStore, saver: DocumentSaver) {
        guard busy == nil else { return }
        busy = String(localized: "Exporting to Google Docs…")
        Task {
            defer { busy = nil }
            do {
                let accounts = try await docs.googleAccounts()
                switch accounts.count {
                case 0: saver.problem = String(localized: "Connect a Google account in Access to export.")
                case 1: try await upload(path, account: accounts[0], docs: docs, saver: saver)
                default: choosing = (path, accounts)
                }
            } catch {
                report(error, saver: saver)
            }
        }
    }

    func upload(_ path: String, to account: DeckGoogleAccount, docs: DocumentsStore, saver: DocumentSaver) {
        busy = String(localized: "Exporting to Google Docs…")
        Task {
            defer { busy = nil }
            do { try await upload(path, account: account, docs: docs, saver: saver) }
            catch { report(error, saver: saver) }
        }
    }

    private func upload(_ path: String, account: DeckGoogleAccount, docs: DocumentsStore,
                        saver: DocumentSaver) async throws {
        if !account.ready {
            saver.show(account.why.isEmpty ? String(localized: "That Google account cannot export yet.") : account.why,
                       fix: account.fix)
            return
        }
        let url = try await docs.exportToGoogle(path: path, account: account.alias)
        if url.scheme == "https", url.host() == "docs.google.com" {
            created = url
        } else {
            saver.problem = String(localized: "Google Docs returned an invalid link.")
        }
    }

    private func report(_ error: any Error, saver: DocumentSaver) {
        if case .server(_, let refusal)? = error as? APIError { saver.show(refusal.message, fix: refusal.fix) }
        else if let failure = APIError.from(error) { saver.problem = failure.message }
    }
}

extension View {
    /// The account choice, the "Google Doc created" answer and the export under way, for `exporter`.
    func documentExporter(_ exporter: DocumentExporter, docs: DocumentsStore, saver: DocumentSaver) -> some View {
        modifier(DocumentExporterPresentation(exporter: exporter, docs: docs, saver: saver))
    }
}

private struct DocumentExporterPresentation: ViewModifier {
    @Bindable var exporter: DocumentExporter
    let docs: DocumentsStore
    let saver: DocumentSaver
    @Environment(\.openURL) private var openURL

    func body(content: Content) -> some View {
        content
            .safeAreaBar(edge: .bottom) {
                if let busy = exporter.busy { DocumentStatus(text: busy, color: Color.textSecondary) }
            }
            .confirmationDialog("Choose a Google account", isPresented: Binding(
                get: { exporter.choosing != nil }, set: { if !$0 { exporter.choosing = nil } }),
                                titleVisibility: .visible) {
                if let choosing = exporter.choosing {
                    ForEach(choosing.accounts) { account in
                        Button(account.email.isEmpty ? account.alias : "\(account.email) (\(account.alias))") {
                            exporter.choosing = nil
                            exporter.upload(choosing.path, to: account, docs: docs, saver: saver)
                        }
                    }
                }
            }
            .alert("Google Doc created", isPresented: Binding(
                get: { exporter.created != nil }, set: { if !$0 { exporter.created = nil } }),
                   presenting: exporter.created) { url in
                Button("Open in browser") { openURL(url) }
                Button("Done", role: .cancel) {}
            } message: { url in
                Text(url.absoluteString)
            }
    }
}
