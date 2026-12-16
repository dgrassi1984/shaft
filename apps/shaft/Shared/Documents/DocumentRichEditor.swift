import SHAFTKit
import SwiftUI
import WebKit

/// What a pop out does with its document, chosen in its toolbar: read it (comments and suggestions shown in the text),
/// edit it in place, or suggest edits that the instance accepts or rejects. Kept between pop outs.
enum DocumentMode: String, CaseIterable, Identifiable {
    case view, edit, suggest

    static let storageKey = "documents.popoutMode"
    var id: String { rawValue }

    var title: LocalizedStringKey {
        switch self {
        case .view: "Viewing"
        case .edit: "Editing"
        case .suggest: "Suggesting"
        }
    }

    var symbol: String {
        switch self {
        case .view: "eye"
        case .edit: "pencil"
        case .suggest: "text.badge.plus"
        }
    }
}

/// The pop out's document surface: the web's own editor (`editor/` in the bundle, built from apps/shaft/Editor) in a web
/// view of its own, in every mode. What it saves is the loaded Markdown with only the blocks the operator changed
/// rewritten; when it cannot promise that, it says so and nothing is saved (`Answer.refused`), and Edit Markdown is the
/// way on. Comment passages and open suggestions are drawn in the text; the comments themselves stay in the native
/// sidebar beside it.
@MainActor
@Observable
final class EditorBridge: NSObject, WKScriptMessageHandler {
    enum Answer: Equatable {
        case markdown(String)
        case refused(String)
    }

    /// A suggested edit as the editor sends it: the file's exact text, what to put there, and where it reads.
    struct Proposal: Equatable {
        let old: String
        let new: String
        let anchor: CommentAnchor?
    }

    /// The page is up and holds the document.
    private(set) var loaded = false
    /// The editor could map every block of the document to its source: in-place saving keeps what was not touched.
    private(set) var lossless = true
    private(set) var dirty = false
    private(set) var failure: String?
    /// The text selected in the page, as a comment's anchor (its `start` found in the rendered text by the host).
    private(set) var selection: (exact: String, prefix: String, suffix: String)?
    /// Where that selection ends in the web view (its `rect`), for 💬 Comment floating there; nil from an older editor.
    private(set) var selectionEnd: CGRect?
    /// ⌘S pressed inside the page (the web view takes the key before the window's menu).
    var onShortcutSave: (() -> Void)?
    /// A highlighted passage clicked: its threads.
    var onThreads: (([String]) -> Void)?
    /// ✓ or ✗ on a suggestion in the text: its id (`pid:n`) and whether it is accepted.
    var onDecide: ((String, Bool) -> Void)?
    /// A link clicked in the page while it is read, not edited, with its address as written in the document (`href`,
    /// never resolved against the bundled page): another document or an artifact opens in the app (`ChatLink`).
    var onLink: ((String) -> Void)?
    #if os(macOS)
    var onCommandLink: ((String) -> Void)?
    #endif

    fileprivate weak var webView: WKWebView?
    private var markdown: String
    private var zoom: Double
    private var mode: DocumentMode
    private var annotations: Data?
    private var pending: CheckedContinuation<Answer, Never>?
    private var pendingProposals: CheckedContinuation<Result<[Proposal], DocumentProblem>, Never>?

    struct DocumentProblem: Error, Equatable { let message: String }

    init(markdown: String, zoom: Double, mode: DocumentMode) {
        self.markdown = markdown
        self.zoom = zoom
        self.mode = mode
    }

    func setZoom(_ zoom: Double) {
        self.zoom = zoom
        guard loaded else { return }
        webView?.evaluateJavaScript("ShaftEditorHost.setZoom(\(zoom))")
    }

    func setMode(_ mode: DocumentMode) {
        self.mode = mode
        guard loaded else { return }
        webView?.evaluateJavaScript("ShaftEditorHost.setMode('\(mode.rawValue)')")
    }

    /// The document's open threads and suggestions, drawn in the text.
    func annotate(_ doc: DocumentDetail) {
        struct Thread: Encodable { let id, exact, prefix, suffix: String }
        struct Suggestion: Encodable { let id, old, new, by: String; let applies: Bool }
        struct Body: Encodable { let threads: [Thread]; let suggestions: [Suggestion] }
        let threads = doc.threads.filter { $0.state == "open" }.compactMap { thread in
            thread.anchor.map { Thread(id: thread.id, exact: $0.exact, prefix: $0.prefix, suffix: $0.suffix) }
        }
        let suggestions = doc.threads.filter { $0.state == "open" }.flatMap { thread in
            thread.posts.flatMap { post in
                post.suggestions.filter { $0.state == "open" }.map {
                    Suggestion(id: "\(post.pid):\($0.n)", old: $0.old, new: $0.new, by: post.by, applies: $0.applies)
                }
            }
        }
        guard let data = try? JSONEncoder().encode(Body(threads: threads, suggestions: suggestions)),
              data != annotations else { return }
        annotations = data
        sendAnnotations()
    }

    private func sendAnnotations() {
        guard loaded, let annotations else { return }
        webView?.evaluateJavaScript("ShaftEditorHost.setAnnotations('\(annotations.base64EncodedString())')")
    }

    func reveal(_ thread: String) {
        guard loaded, thread.allSatisfy({ $0.isLetter || $0.isNumber || $0 == "-" }) else { return }
        webView?.evaluateJavaScript("ShaftEditorHost.reveal('\(thread)')")
    }

    func exec(_ command: String) {
        guard loaded, command.allSatisfy({ $0.isLetter || $0.isNumber }) else { return }
        webView?.evaluateJavaScript("ShaftEditorHost.exec('\(command)')")
    }

    /// Back to the document as it was loaded (Suggest's Discard, Edit's Cancel).
    func discard() {
        guard loaded else { return }
        webView?.evaluateJavaScript("ShaftEditorHost.discard()")
    }

    /// The document as it now reads, after the page was reloaded with a newer version.
    func reload(markdown: String) {
        self.markdown = markdown
        guard loaded else { return }
        loaded = false
        // The new version's text replaces the page: a selection in the old one is not in it any more.
        selection = nil
        selectionEnd = nil
        pageReady()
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

    /// The edits made in Suggest, as suggestions.
    func proposals() async -> Result<[Proposal], DocumentProblem> {
        guard loaded, let webView else {
            return .failure(DocumentProblem(message: String(localized: "The editor is not ready yet.")))
        }
        pendingProposals?.resume(returning: .failure(DocumentProblem(message: String(localized: "Asked again."))))
        return await withCheckedContinuation { continuation in
            pendingProposals = continuation
            webView.evaluateJavaScript("ShaftEditorHost.suggestions()")
        }
    }

    fileprivate func pageReady() {
        let encoded = Data(markdown.utf8).base64EncodedString()
        webView?.evaluateJavaScript("ShaftEditorHost.load('\(encoded)', \(zoom), '\(mode.rawValue)')")
    }

    nonisolated func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        guard let body = message.body as? [String: Any], let type = body["type"] as? String else { return }
        let ok = body["ok"] as? Bool ?? false
        let text = body["markdown"] as? String
        let error = (body["error"] as? String) ?? (body["message"] as? String)
        let flag = (body["lossless"] as? Bool) ?? (body["dirty"] as? Bool) ?? false
        let requested = body["requested"] as? String
        let ids = body["ids"] as? [String] ?? []
        let id = body["id"] as? String
        let action = body["action"] as? String
        let href = body["href"] as? String
        #if os(macOS)
        let command = body["command"] as? Bool == true
        #endif
        let anchor = body["anchor"] as? [String: Any]
        let selected = anchor.flatMap { a -> (String, String, String)? in
            guard let exact = a["exact"] as? String, !exact.isEmpty else { return nil }
            return (exact, a["prefix"] as? String ?? "", a["suffix"] as? String ?? "")
        }
        let rect = PageSelection.numbers(body["rect"])
        let raw = body["suggestions"] as? [[String: Any]]
        let proposals = raw?.compactMap { item -> Proposal? in
            guard let old = item["old"] as? String, let new = item["new"] as? String else { return nil }
            let a = item["anchor"] as? [String: Any]
            let anchor = (a?["exact"] as? String).map {
                CommentAnchor(exact: $0, prefix: a?["prefix"] as? String ?? "", suffix: a?["suffix"] as? String ?? "",
                              start: 0)
            }
            return Proposal(old: old, new: new, anchor: anchor)
        }
        MainActor.assumeIsolated {
            let end = PageSelection.end(rect, zoom: message.webView?.pageZoom ?? 1)
            switch type {
            case "ready": pageReady()
            case "link":
                if let href {
                    #if os(macOS)
                    if command, let onCommandLink {
                        onCommandLink(href)
                        return
                    }
                    #endif
                    onLink?(href)
                }
            case "loaded":
                loaded = true
                lossless = flag
                dirty = false
                sendAnnotations()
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
            case "suggestions":
                let result: Result<[Proposal], DocumentProblem> = ok && proposals != nil ? .success(proposals!)
                    : .failure(DocumentProblem(message: error ?? String(localized: "The editor gave no suggestions.")))
                pendingProposals?.resume(returning: result)
                pendingProposals = nil
            case "threads": if !ids.isEmpty { onThreads?(ids) }
            case "decide":
                if let id, let action { onDecide?(id, action == "accept") }
            case "selection":
                selection = selected.map { (exact: $0.0, prefix: $0.1, suffix: $0.2) }
                selectionEnd = selected == nil ? nil : end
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

/// The editor's web view: the bundled page only, nothing from the network (its links open in the browser).
struct DocumentRichEditorView: PlatformViewRepresentable {
    let bridge: EditorBridge
    /// 💬 Comment in the selection's own menu (iOS: CommentMenuWebView); nil where it cannot be commented.
    var comment: (() -> Void)? = nil

    func make() -> WKWebView {
        let configuration = WKWebViewConfiguration()
        configuration.userContentController.add(WeakHandler(bridge), name: "shaftEditor")
        configuration.userContentController.addUserScript(WKUserScript(source: Self.links, injectionTime: .atDocumentStart,
                                                                       forMainFrameOnly: true))
        configuration.websiteDataStore = .nonPersistent()
        #if os(iOS)
        let view: WKWebView = CommentMenuWebView(frame: .zero, configuration: configuration)
        #else
        let view = WKWebView(frame: .zero, configuration: configuration)
        #endif
        view.navigationDelegate = NavigationGuard.shared
        view.uiDelegate = NavigationGuard.shared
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

    /// A link the reader clicks is handed to the app as written: the page is a bundled file, so a relative address
    /// (`notes/docs/a.md`, `../b.md`, `/i/<instance>/artifacts?a=…`) would resolve inside the app bundle and open
    /// nothing. Web, mail and phone links stay with the navigation guard; a link in text being edited only places the
    /// caret.
    #if os(macOS)
    private static let linkModifiers = ", command: event.metaKey"
    #else
    private static let linkModifiers = ""
    #endif

    private static let links = """
    document.addEventListener('click', event => {
      const link = event.target instanceof Element ? event.target.closest('a[href]') : null;
      if (!link || link.closest('[contenteditable="true"]')) return;
      const href = link.getAttribute('href') || '';
      if (/^(https?|mailto|tel):/i.test(href) || href.startsWith('#')) return;
      event.preventDefault();
      event.stopPropagation();
      window.webkit.messageHandlers.shaftEditor.postMessage({ type: 'link', href\(linkModifiers) });
    }, true);
    """

    #if os(macOS)
    func makeNSView(context: Context) -> WKWebView { make() }
    func updateNSView(_ view: WKWebView, context: Context) {}
    #else
    func makeUIView(context: Context) -> WKWebView { make() }
    func updateUIView(_ view: WKWebView, context: Context) { (view as? CommentMenuWebView)?.comment = comment }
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
@MainActor
private final class NavigationGuard: NSObject, WKNavigationDelegate, WKUIDelegate {
    static let shared = NavigationGuard()

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction) async -> WKNavigationActionPolicy {
        guard let url = action.request.url else { return .cancel }
        if url.isFileURL { return .allow }
        if action.navigationType == .linkActivated, ChatLink.opensOutside(url) {
            #if os(macOS)
            NSWorkspace.shared.open(url)
            #else
            await UIApplication.shared.open(url)
            #endif
        }
        return .cancel
    }

    func webView(_ webView: WKWebView, runJavaScriptTextInputPanelWithPrompt prompt: String,
                 defaultText: String?, initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping @MainActor @Sendable (String?) -> Void) {
        #if os(macOS)
        let alert = NSAlert()
        alert.messageText = prompt
        alert.addButton(withTitle: String(localized: "OK"))
        alert.addButton(withTitle: String(localized: "Cancel"))
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 280, height: 24))
        field.stringValue = defaultText ?? ""
        alert.accessoryView = field
        alert.window.initialFirstResponder = field
        if let window = webView.window {
            alert.beginSheetModal(for: window) { response in
                completionHandler(response == .alertFirstButtonReturn ? field.stringValue : nil)
            }
        } else {
            completionHandler(alert.runModal() == .alertFirstButtonReturn ? field.stringValue : nil)
        }
        #else
        guard var presenter = webView.window?.rootViewController else {
            completionHandler(nil)
            return
        }
        while let presented = presenter.presentedViewController { presenter = presented }
        let alert = UIAlertController(title: prompt, message: nil, preferredStyle: .alert)
        alert.addTextField { $0.text = defaultText }
        alert.addAction(UIAlertAction(title: String(localized: "Cancel"), style: .cancel) { _ in
            completionHandler(nil)
        })
        alert.addAction(UIAlertAction(title: String(localized: "OK"), style: .default) { [weak alert] _ in
            completionHandler(alert?.textFields?.first?.text)
        })
        presenter.present(alert, animated: true)
        #endif
    }
}

/// The pop out's document in its mode: the editor, with the mode's own actions in the window's toolbar
/// (Edit: Edit Markdown, Cancel, Save; Suggest: Discard, Send Suggestions; any mode: Comment on the selection).
struct DocumentSurface: View {
    let path: String
    let doc: DocumentDetail
    @Binding var mode: DocumentMode
    let archived: Bool
    let bridge: EditorBridge
    var editMarkdown: (String) -> Void
    var comment: (CommentAnchor) -> Void
    var opened: ([String]) -> Void
    /// Another document or an artifact a link in the page names (`ChatLink.document`).
    var openDocument: (String) -> Void = { _ in }
    @Environment(DocumentsStore.self) private var docs
    #if os(macOS)
    @Environment(\.openWindow) private var openWindow
    #endif
    @AppStorage(DocumentZoom.storageKey) private var zoom = 1.0
    @State private var sha: String
    @State private var busy = false
    @State private var problem: String?
    @State private var conflict: DocumentsStore.Conflict?
    @State private var leaving: DocumentMode?
    /// The Markdown last asked of the editor for a save that met a newer version.
    @State private var unsaved: String?

    init(path: String, doc: DocumentDetail, mode: Binding<DocumentMode>, archived: Bool, bridge: EditorBridge,
         editMarkdown: @escaping (String) -> Void, comment: @escaping (CommentAnchor) -> Void,
         opened: @escaping ([String]) -> Void, openDocument: @escaping (String) -> Void = { _ in }) {
        self.path = path
        self.doc = doc
        _mode = mode
        self.archived = archived
        self.bridge = bridge
        self.editMarkdown = editMarkdown
        self.comment = comment
        self.opened = opened
        self.openDocument = openDocument
        _sha = State(initialValue: doc.sha)
    }

    var body: some View {
        DocumentRichEditorView(bridge: bridge, comment: archived ? nil : { commentOnSelection() })
            .selectionCommentButton(at: archived || bridge.selection == nil ? nil : bridge.selectionEnd) {
                commentOnSelection()
            }
            .background(Color.canvas)
            .overlay {
                if !bridge.loaded && bridge.failure == nil { ProgressView() }
            }
            .safeAreaBar(edge: .top) {
                if bridge.loaded && !bridge.lossless && mode != .view {
                    DocumentStatus(text: String(localized: "This document has parts the editor cannot keep exactly as they are: use Edit Markdown to change it."),
                                   color: Color.warning)
                }
            }
            .safeAreaBar(edge: .bottom) {
                if let problem = problem ?? bridge.failure { DocumentStatus(text: problem, color: Color.danger) }
            }
            .toolbar {
                ToolbarItemGroup(placement: .primaryAction) { actions }
                #if os(iOS)
                if mode != .view {
                    ToolbarItem(placement: .confirmationAction) { confirmation }
                }
                #endif
            }
            .onChange(of: zoom) { _, new in bridge.setZoom(DocumentZoom.stepped(new)) }
            .onChange(of: mode) { old, new in
                bridge.setMode(new)
                problem = nil
                if old != .view, new != old { unsaved = nil }
            }
            .onChange(of: doc, initial: true) { _, doc in
                bridge.annotate(doc)
                // A newer version arrived while only reading: show it.
                if doc.sha != sha, mode == .view || !bridge.dirty {
                    sha = doc.sha
                    bridge.reload(markdown: doc.text)
                }
            }
            .onAppear {
                bridge.onShortcutSave = { if mode == .edit { save(over: sha) } }
                bridge.onThreads = opened
                bridge.onDecide = { id, accept in decide(id, accept: accept) }
                bridge.onLink = { href in
                    if let target = linkTarget(href) { openDocument(target) }
                }
            }
            #if os(macOS)
            .onChange(of: archived, initial: true) { _, archived in
                bridge.onCommandLink = { href in
                    if let target = linkTarget(href) {
                        LinkWindows.open(target, instance: docs.instance, cid: docs.cid, archived: archived,
                                         using: openWindow)
                    }
                }
            }
            #endif
            .confirmationDialog("Drop your changes to \(path)?", isPresented: Binding(
                get: { leaving != nil }, set: { if !$0 { leaving = nil } }), titleVisibility: .visible) {
                Button("Discard changes", role: .destructive) {
                    bridge.discard()
                    if let next = leaving { mode = next }
                    leaving = nil
                }
            }
            .sheet(item: $conflict) { conflict in
                StaleSaveSheet(conflict: conflict,
                               replace: { save(over: conflict.sha ?? "none") },
                               takeTheirs: {
                                   Task {
                                       await docs.load(path)
                                       mode = .view
                                   }
                               })
            }
    }

    /// What a link in the page opens in the app (`ChatLink.document`), resolved against this document.
    private func linkTarget(_ href: String) -> String? {
        let url = URL(string: href)
            ?? href.addingPercentEncoding(withAllowedCharacters: .urlFragmentAllowed).flatMap(URL.init(string:))
        return url.flatMap { ChatLink.document($0, instance: docs.instance, from: path) }
    }

    /// A comment on the text selected in the editor, anchored where it starts in the rendered text.
    private func commentOnSelection() {
        guard let selection = bridge.selection, !archived else { return }
        let rendered = RenderedText.plain(AgentMarkdown.documentBody(doc.text))
        var anchor = CommentAnchor(exact: selection.exact, prefix: selection.prefix, suffix: selection.suffix, start: 0)
        anchor.start = Anchoring.locate(anchor, in: rendered)?.location ?? 0
        comment(anchor)
    }

    @ViewBuilder
    private var actions: some View {
        // Kept beside the floating one: it still comments on a selection scrolled out of sight.
        if bridge.selection != nil, !archived {
            Button { commentOnSelection() } label: { Label("Comment", systemImage: "text.bubble") }
                .help("Comment on the selection")
        }
        switch mode {
        case .view:
            EmptyView()
        case .edit:
            Button {
                Task {
                    if case .markdown(let text) = await bridge.save() { editMarkdown(text) } else { editMarkdown(doc.text) }
                }
            } label: { Label("Edit Markdown", systemImage: "chevron.left.forwardslash.chevron.right") }
                .help("Edit Markdown")
            Button("Cancel") { finish(.view) }
                .keyboardShortcut(.cancelAction)
        case .suggest:
            Button("Discard") { finish(.view) }
                .keyboardShortcut(.cancelAction)
                .disabled(!bridge.dirty)
        }
        #if os(macOS)
        confirmation
        #endif
    }

    @ViewBuilder
    private var confirmation: some View {
        switch mode {
        case .view:
            EmptyView()
        case .edit:
            Button("Save") { save(over: sha) }
                .keyboardShortcut("s", modifiers: .command)
                .disabled(busy || !bridge.loaded || !bridge.lossless || !bridge.dirty)
                .buttonStyle(.borderedProminent)
        case .suggest:
            Button("Send Suggestions") { sendSuggestions() }
                .keyboardShortcut(.return, modifiers: .command)
                .disabled(busy || !bridge.loaded || !bridge.dirty)
                .buttonStyle(.borderedProminent)
        }
    }

    /// Leave an editing mode: with changes, after the operator says to drop them.
    private func finish(_ next: DocumentMode) {
        if bridge.dirty { leaving = next } else { mode = next }
    }

    private func decide(_ id: String, accept: Bool) {
        let parts = id.split(separator: ":")
        guard parts.count == 2, let n = Int(parts[1]) else { return }
        let item = SuggestionItem(pid: String(parts[0]), n: n)
        Task { await docs.decideSuggestions(path: path, items: [item], action: accept ? .accept : .reject) }
    }

    private func sendSuggestions() {
        guard !busy else { return }
        busy = true
        problem = nil
        Task {
            defer { busy = false }
            switch await bridge.proposals() {
            case .failure(let failure):
                problem = failure.message
            case .success(let proposals):
                guard !proposals.isEmpty else { mode = .view; return }
                let rendered = RenderedText.plain(AgentMarkdown.documentBody(doc.text))
                let items = proposals.map { proposal -> DocumentsStore.SuggestedEdit in
                    var anchor = proposal.anchor
                    if let found = anchor.flatMap({ Anchoring.locate($0, in: rendered) }) { anchor?.start = found.location }
                    return DocumentsStore.SuggestedEdit(old: proposal.old, new: proposal.new, anchor: anchor)
                }
                if await docs.suggest(path: path, sha: sha, edits: items) {
                    bridge.discard()
                    mode = .view
                } else {
                    problem = docs.error?.message ?? String(localized: "The suggestions were not sent.")
                }
            }
        }
    }

    private func save(over base: String) {
        guard !busy else { return }
        busy = true
        problem = nil
        Task {
            defer { busy = false }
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
                mode = .view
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
