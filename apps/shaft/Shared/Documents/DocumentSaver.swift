import SHAFTKit
import SwiftUI
import UniformTypeIdentifiers

@MainActor
final class WarnedDocument {
    private(set) var document: SavedDocument?

    init(_ document: SavedDocument) {
        self.document = document
    }

    func take() -> SavedDocument? {
        let document = self.document
        self.document = nil
        return document
    }
}

/// Download on a document, from its row in the list, its page or its pop out: the document's bytes (§10.3, whatever its
/// size) saved where the operator picks, under its own name — the save panel on a Mac, Files on an iPhone or iPad. An
/// artifact's pop out saves the page it shows the same way (`save`).
@MainActor
@Observable
final class DocumentSaver {
    /// The bytes fetched, waiting for the operator to pick where they go.
    var file: SavedDocument?
    /// A download problem or a warning to acknowledge before saving. Setting it drops an earlier `fix`.
    var problem: String? {
        didSet {
            fix = nil
            warned = nil
        }
    }
    /// The downloaded file waiting for the operator to acknowledge a warning.
    private(set) var warned: WarnedDocument?
    var warningFile: SavedDocument? { warned?.document }
    /// The steps out of `problem`, when it is an operator Google account's refusal: offered as the alert's buttons.
    private(set) var fix: GoogleFix?

    /// A problem with its way out (a refusal's or an account's `fix`), or without one.
    func show(_ problem: String, fix: GoogleFix?) {
        self.problem = problem
        self.fix = fix
    }
    /// The document being fetched: a second Download waits for it, and the list says so.
    private(set) var fetching: String?

    func download(_ path: String, from docs: DocumentsStore) {
        guard fetching == nil else { return }
        fetching = path
        Task {
            defer { fetching = nil }
            do {
                let fetched = try await docs.download(path)
                file = SavedDocument(data: fetched.data, name: SavedDocument.name(fetched.filename, path: path))
            } catch {
                guard let failure = APIError.from(error) else { return }      // cancelled: nothing failed
                problem = "Could not download \((path as NSString).lastPathComponent): \(failure.message)"
            }
        }
    }

    func downloadWord(slug: String, name: String, comments: Bool, from artifacts: ArtifactsStore) {
        guard fetching == nil else { return }
        fetching = name
        Task {
            defer { fetching = nil }
            do {
                let (download, unplaced) = try await artifacts.downloadWord(slug: slug, comments: comments)
                let stem = (name as NSString).deletingPathExtension
                let fallback = comments ? "\(stem) (comments).docx" : name
                let filename = SavedDocument.name(download.filename, path: fallback)
                if unplaced > 0 {
                    let warning = unplaced == 1
                        ? String(localized: "1 comment's text was not found: it is on the first paragraph.", table: "Deck")
                        : String(localized: "\(unplaced) comments' text was not found: they are on the first paragraph.", table: "Deck")
                    save(download.data, name: filename, warning: warning)
                } else {
                    save(download.data, name: filename)
                }
            } catch {
                if let failure = APIError.from(error) { problem = failure.message }
            }
        }
    }

    /// Bytes already here (an artifact's page as shown, one self-contained HTML file) saved under `name`.
    func save(_ data: Data, name: String, warning: String? = nil) {
        let document = SavedDocument(data: data, name: SavedDocument.name(name, path: name))
        if let warning {
            problem = warning
            warned = WarnedDocument(document)
            return
        }
        #if DEBUG
        // A dev run writes it straight to a folder: the save panel is another process's, which no script reaches.
        if let folder = ProcessInfo.processInfo.environment["SHAFT_DEV_SAVE_DIR"] {
            try? data.write(to: URL(filePath: folder).appending(path: document.name))
            return
        }
        #endif
        file = document
    }

    func saveWarned(_ warned: WarnedDocument) {
        let document = warned.take()
        problem = nil
        if let document { save(document.data, name: document.name) }
    }

    func dropWarned(_ warned: WarnedDocument) {
        _ = warned.take()
        problem = nil
    }
}

/// A downloaded document as the system's exporter writes it: its bytes as they are, under the document's name.
struct SavedDocument: FileDocument {
    // Any bytes: the name carries the extension, so a `.md` stays a `.md` (a narrower type would make the panel
    // rename it, and the exporter would refuse a type the document does not list).
    static let readableContentTypes: [UTType] = [.data]

    let data: Data
    let name: String

    init(data: Data, name: String) {
        self.data = data
        self.name = name
    }

    init(configuration: ReadConfiguration) throws {
        data = configuration.file.regularFileContents ?? Data()
        name = configuration.file.filename ?? "document"
    }

    func fileWrapper(configuration: WriteConfiguration) throws -> FileWrapper {
        FileWrapper(regularFileWithContents: data)
    }

    /// The server's name for it when it gives one, else the last part of its path; never a path of its own.
    static func name(_ served: String?, path: String) -> String {
        let candidate = (served?.isEmpty == false ? served! : (path as NSString).lastPathComponent)
        let safe = candidate.replacingOccurrences(of: "/", with: "_")
        return safe.isEmpty ? "document" : safe
    }
}

extension View {
    /// Where `saver`'s downloads go: the save panel (or Files), and an alert when one could not be fetched.
    func documentSaver(_ saver: DocumentSaver) -> some View {
        documentExporter(saver)
            .safeAreaBar(edge: .bottom) {
                if let fetching = saver.fetching {
                    DocumentStatus(text: String(localized: "Downloading \((fetching as NSString).lastPathComponent)…"),
                                   color: Color.textSecondary)
                }
            }
            .modifier(SaverProblemAlert(saver: saver))
    }

    func documentExport(_ saver: DocumentSaver) -> some View {
        documentExporter(saver).modifier(SaverProblemAlert(saver: saver))
    }

    private func documentExporter(_ saver: DocumentSaver) -> some View {
        // A cancelled panel closes through the binding, which lets the bytes go.
        fileExporter(isPresented: Binding(get: { saver.file != nil }, set: { if !$0 { saver.file = nil } }),
                     document: saver.file, contentType: .data, defaultFilename: saver.file?.name) { result in
            if case .failure(let error) = result {
                saver.problem = "Could not save it: \(error.localizedDescription)"
            }
            saver.file = nil
        }
    }
}

/// The saver's problem: with a `fix`, its short words and its steps as buttons (GoogleFixButtons); a login started
/// there says how it ended in the same alert.
private struct SaverProblemAlert: ViewModifier {
    let saver: DocumentSaver
    #if os(macOS)
    @Environment(\.googleRelogin) private var relogin
    #endif

    private var canLogIn: Bool {
        #if os(macOS)
        if let fix = saver.fix { return relogin != nil && fix.loginArguments != nil }
        #endif
        return false
    }

    func body(content: Content) -> some View {
        content
            .alert(saver.fix?.summary ?? saver.problem ?? "", isPresented: Binding(get: { saver.problem != nil },
                                                                                   set: { if !$0 { saver.problem = nil } })) {
                // The buttons hold a box so their closures can outlive the bytes.
                if let warned = saver.warned {
                    Button {
                        saver.saveWarned(warned)
                    } label: {
                        Text("Save…", tableName: "Deck")
                    }
                    Button("Cancel", role: .cancel) { saver.dropWarned(warned) }
                } else {
                    if let fix = saver.fix {
                        GoogleFixButtons(fix: fix) { saver.problem = $0 }
                    }
                    Button("OK", role: .cancel) { saver.problem = nil }
                }
            } message: {
                if let fix = saver.fix { Text(fix.steps(canLogIn: canLogIn)) }
            }
    }
}
