import SHAFTKit
import SwiftUI
import WebKit

/// The pop out's WYSIWYG editing: the document is edited where it reads, in the web's own editor (`editor/` in the
/// bundle, built from apps/shaft/Editor) in a web view of its own. What it saves is the loaded Markdown with only the
/// blocks the operator changed rewritten; when it cannot promise that, it says so and nothing is saved
/// (`EditorBridge.Answer.refused`), and Edit Markdown is the way on.
@MainActor
@Observable
final class EditorBridge: NSObject, WKScriptMessageHandler {
    enum Answer: Equatable {
        case markdown(String)
        case refused(String)
    }

    /// The page is up and holds the document.
    private(set) var loaded = false
    /// The editor could map every block of the document to its source: WYSIWYG saving keeps what was not touched.
    private(set) var lossless = true
    private(set) var dirty = false
    private(set) var failure: String?
    /// ⌘S pressed inside the page (the web view takes the key before the window's menu).
    var onShortcutSave: (() -> Void)?

    fileprivate weak var webView: WKWebView?
    private var markdown: String
    private var zoom: Double
    private var pending: CheckedContinuation<Answer, Never>?

    init(markdown: String, zoom: Double) {
        self.markdown = markdown
        self.zoom = zoom
    }

    func setZoom(_ zoom: Double) {
        self.zoom = zoom
        guard loaded else { return }
        webView?.evaluateJavaScript("ShaftEditorHost.setZoom(\(zoom))")
    }

    func exec(_ command: String) {
        guard loaded, command.allSatisfy({ $0.isLetter || $0.isNumber }) else { return }
        webView?.evaluateJavaScript("ShaftEditorHost.exec('\(command)')")
    }

    /// The Markdown to save, or why there is none.
    func save() async -> Answer {
        guard loaded, let webView else { return .refused(String(localized: "The editor is not ready yet.")) }
        pending?.resume(returning: .refused(String(localized: "Saving again.")))
        return await withCheckedContinuation { continuation in
            pending = continuation
            webView.evaluateJavaScript("ShaftEditorHost.save()")
        }
    }

    fileprivate func pageReady() {
        let encoded = Data(markdown.utf8).base64EncodedString()
        webView?.evaluateJavaScript("ShaftEditorHost.load('\(encoded)', \(zoom))")
    }

    nonisolated func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        guard let body = message.body as? [String: Any], let type = body["type"] as? String else { return }
        let ok = body["ok"] as? Bool ?? false
        let text = body["markdown"] as? String
        let error = (body["error"] as? String) ?? (body["message"] as? String)
        let flag = (body["lossless"] as? Bool) ?? (body["dirty"] as? Bool) ?? false
        let requested = body["requested"] as? String
        MainActor.assumeIsolated {
            switch type {
            case "ready": pageReady()
            case "loaded":
                loaded = true
                lossless = flag
            case "changed": dirty = flag
            case "markdown":
                let answer: Answer = ok && text != nil ? .markdown(text!)
                    : .refused(error ?? String(localized: "The editor gave no text."))
                if let pending {
                    self.pending = nil
                    pending.resume(returning: answer)
                } else if requested == "shortcut" {
                    onShortcutSave?()
                }
            case "error": failure = error
            default: break
            }
        }
    }
}

#if os(macOS)
typealias PlatformViewRepresentable = NSViewRepresentable
#else
typealias PlatformViewRepresentable = UIViewRepresentable
#endif

/// The editor's web view: the bundled page only, nothing from the network (its links open nowhere).
struct DocumentRichEditorView: PlatformViewRepresentable {
    let bridge: EditorBridge

    private func make() -> WKWebView {
        let configuration = WKWebViewConfiguration()
        configuration.userContentController.add(WeakHandler(bridge), name: "shaftEditor")
        configuration.websiteDataStore = .nonPersistent()
        let view = WKWebView(frame: .zero, configuration: configuration)
        view.navigationDelegate = NavigationGuard.shared
        #if os(macOS)
        view.setValue(false, forKey: "drawsBackground")
        #else
        view.isOpaque = false
        view.backgroundColor = .clear
        view.scrollView.backgroundColor = .clear
        #endif
        #if DEBUG
        view.isInspectable = true
        #endif
        bridge.webView = view
        if let page = Bundle.main.url(forResource: "editor", withExtension: "html", subdirectory: "editor") {
            view.loadFileURL(page, allowingReadAccessTo: page.deletingLastPathComponent())
        }
        return view
    }

    #if os(macOS)
    func makeNSView(context: Context) -> WKWebView { make() }
    func updateNSView(_ view: WKWebView, context: Context) {}
    #else
    func makeUIView(context: Context) -> WKWebView { make() }
    func updateUIView(_ view: WKWebView, context: Context) {}
    #endif
}

/// The content controller keeps its handler alive: a weak hop, so the bridge goes with the page.
private final class WeakHandler: NSObject, WKScriptMessageHandler {
    weak var target: (any WKScriptMessageHandler)?
    init(_ target: any WKScriptMessageHandler) { self.target = target }
    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        target?.userContentController(controller, didReceive: message)
    }
}

/// Only the bundled page loads; a link clicked in the document opens in the browser.
private final class NavigationGuard: NSObject, WKNavigationDelegate {
    static let shared = NavigationGuard()

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction) async -> WKNavigationActionPolicy {
        guard let url = action.request.url else { return .cancel }
        if url.isFileURL { return .allow }
        if action.navigationType == .linkActivated, ["http", "https", "mailto"].contains(url.scheme ?? "") {
            #if os(macOS)
            NSWorkspace.shared.open(url)
            #else
            await UIApplication.shared.open(url)
            #endif
        }
        return .cancel
    }
}

/// The page while it is edited in place: the editor, with Cancel / Edit Markdown / Save in the window's toolbar.
struct DocumentRichEditing: View {
    let path: String
    let doc: DocumentDetail
    var done: () -> Void
    var editMarkdown: (String) -> Void
    @Environment(DocumentsStore.self) private var docs
    @AppStorage(DocumentZoom.storageKey) private var zoom = 1.0
    @State private var bridge: EditorBridge
    @State private var sha: String
    @State private var saving = false
    @State private var problem: String?
    @State private var conflict: DocumentsStore.Conflict?
    @State private var leaving = false
    /// The Markdown last asked of the editor for a save that met a newer version.
    @State private var unsaved: String?

    init(path: String, doc: DocumentDetail, done: @escaping () -> Void, editMarkdown: @escaping (String) -> Void) {
        self.path = path
        self.doc = doc
        self.done = done
        self.editMarkdown = editMarkdown
        _bridge = State(initialValue: EditorBridge(markdown: doc.text, zoom: DocumentZoom.stepped(
            UserDefaults.standard.object(forKey: DocumentZoom.storageKey) as? Double ?? 1)))
        _sha = State(initialValue: doc.sha)
    }

    var body: some View {
        DocumentRichEditorView(bridge: bridge)
            .background(Color.canvas)
            .overlay {
                if !bridge.loaded && bridge.failure == nil { ProgressView() }
            }
            .safeAreaBar(edge: .top) {
                if bridge.loaded && !bridge.lossless {
                    DocumentStatus(text: String(localized: "This document has parts the editor cannot keep exactly as they are: use Edit Markdown to change it."),
                                   color: Color.warning)
                }
            }
            .safeAreaBar(edge: .bottom) {
                if let problem = problem ?? bridge.failure { DocumentStatus(text: problem, color: Color.danger) }
            }
            .toolbar {
                ToolbarItemGroup(placement: .primaryAction) {
                    DocumentZoomControls()
                    Button {
                        Task {
                            if case .markdown(let text) = await bridge.save() { editMarkdown(text) }
                            else { editMarkdown(doc.text) }
                        }
                    } label: { Label("Edit Markdown", systemImage: "chevron.left.forwardslash.chevron.right") }
                        .help("Edit Markdown")
                    Button("Cancel") { if bridge.dirty { leaving = true } else { done() } }
                        .keyboardShortcut(.cancelAction)
                    Button("Save") { save(over: sha) }
                        .keyboardShortcut("s", modifiers: .command)
                        .disabled(saving || !bridge.loaded || !bridge.lossless || !bridge.dirty)
                        .buttonStyle(.borderedProminent)
                }
            }
            .onChange(of: zoom) { _, new in bridge.setZoom(DocumentZoom.stepped(new)) }
            .onAppear { bridge.onShortcutSave = { save(over: sha) } }
            .confirmationDialog("Drop your changes to \(path)?", isPresented: $leaving, titleVisibility: .visible) {
                Button("Discard changes", role: .destructive) { done() }
            }
            .sheet(item: $conflict) { conflict in
                StaleSaveSheet(conflict: conflict,
                               replace: { save(over: conflict.sha ?? "none") },
                               takeTheirs: {
                                   Task {
                                       await docs.load(path)
                                       done()
                                   }
                               })
            }
            #if os(iOS)
            .interactiveDismissDisabled(bridge.dirty)
            #endif
    }

    private func save(over base: String) {
        guard !saving else { return }
        saving = true
        problem = nil
        Task {
            defer { saving = false }
            let text: String
            if base != sha, let unsaved {
                text = unsaved                                  // Replace after a conflict: what was asked then
            } else {
                switch await bridge.save() {
                case .markdown(let markdown): text = markdown
                case .refused(let why):
                    problem = why
                    return
                }
            }
            unsaved = text
            switch await docs.save(path: path, text: text, sha: base) {
            case .saved:
                done()
            case .stale(let stale):
                conflict = stale
            case .refused(let error):
                problem = error.message
            case .cancelled:
                break
            }
        }
    }
}
