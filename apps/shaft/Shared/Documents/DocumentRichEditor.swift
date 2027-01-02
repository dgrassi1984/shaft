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
    /// The page has shown the document: while a newer version is put in, the last one stays in sight.
    private(set) var shown = false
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
    /// Waits for what is typed in Edit to be saved, a few seconds at most; the reason when it is not.
    var finishSaving: (() async -> String?)?
    /// Whether what was typed in Edit is still on its way in, also once Edit is left: the page is not to be let go of
    /// without asking (`finishSaving`).
    var holdsTyping: (() -> Bool)?
    /// The page, closed to typing by `finishSaving`, takes it again: it was not let go of after all.
    var reopenEdit: (() -> Void)?
    /// The text as it reads after a change in Edit, a moment after the typing stops (the page's `snapshot`): what
    /// autosave sends.
    var onSnapshot: ((Answer) -> Void)?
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

    /// ⌘F in the page (`PageFind`).
    let find = PageFind()

    fileprivate weak var webView: WKWebView?
    /// The last version asked for: the page may still say that the one before it is in.
    private var loads = 0
    /// The page's script runs, and takes a document.
    private var ready = false
    private var markdown: String
    private var zoom: Double
    private var mode: DocumentMode
    private var annotations: Data?
    private var pendingProposals: CheckedContinuation<Result<[Proposal], DocumentProblem>, Never>?

    /// How long a page is waited for before it is said that it does not answer.
    static let patience = Duration.seconds(3)
    /// Its text read and replaced, as it is waited for.
    let asks = PageAsks(patience: patience)

    static var silent: String {
        String(localized: "The page is not answering, so your last changes could not be read. Try again in a moment.")
    }

    struct DocumentProblem: Error, Equatable { let message: String }

    init(markdown: String, zoom: Double, mode: DocumentMode) {
        self.markdown = markdown
        self.zoom = zoom
        self.mode = mode
    }

    #if os(iOS)
    func documentHeight() async -> CGFloat? {
        guard let webView else { return nil }
        let result = try? await webView.evaluateJavaScript("document.querySelector('.shaft-editor')?.getBoundingClientRect().height")
        return (result as? NSNumber).map { CGFloat($0.doubleValue.rounded(.up)) }
    }
    #endif

    func setZoom(_ zoom: Double) {
        self.zoom = zoom
        guard ready else { return }
        webView?.evaluateJavaScript("ShaftEditorHost.setZoom(\(zoom))")
    }

    func setMode(_ mode: DocumentMode) {
        self.mode = mode
        guard ready else { return }             // while a version is being put in, it takes the mode too
        webView?.evaluateJavaScript("ShaftEditorHost.setMode('\(mode.rawValue)')")
    }

    /// The document's open threads and suggestions, drawn in the text.
    func annotate(_ doc: DocumentDetail) {
        struct Thread: Encodable {
            let id, exact, prefix, suffix: String
            let start: Int?
            let loose: Bool
        }
        struct Suggestion: Encodable { let id, old, new, by: String; let applies: Bool }
        struct Body: Encodable { let threads: [Thread]; let suggestions: [Suggestion] }
        let threads = doc.threads.filter { $0.state == "open" }.compactMap { thread -> Thread? in
            switch thread.place {
            case .absent:
                return thread.anchor.map {
                    Thread(id: thread.id, exact: $0.exact, prefix: $0.prefix, suffix: $0.suffix, start: nil, loose: false)
                }
            case .missing:
                return nil
            case .found(let place):
                return Thread(id: thread.id, exact: place.exact, prefix: place.prefix, suffix: place.suffix,
                              start: place.start, loose: place.loose)
            }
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

    /// Whether the page was loaded with this very text: what suggestions are told from, and Discard goes back to.
    func startsFrom(_ text: String) -> Bool { markdown == text }

    /// The document as it now reads: a suggestion accepted, the instance's changes. In every mode the passage being read
    /// stays where it is on screen, and the caret after the same words.
    func reload(markdown: String) {
        self.markdown = markdown
        // Not `loaded`: a version that comes while another is being put in takes its place.
        guard ready else { return }
        loaded = false
        // The new version's text replaces the page: a selection in the old one is not in it any more.
        selection = nil
        selectionEnd = nil
        pageReady()
    }

    /// The document as it now reads, made from `read`: put in only while the page still holds that text, checked in the
    /// page in one step with the swap; the reader stays where they were, the caret after the same words. False: it was typed over since (or is not up), and stays as it is.
    func replace(markdown: String, read: String) async -> Bool {
        guard loaded, let webView else { return false }
        let arguments: [String: Any] = [
            "text": Data(markdown.utf8).base64EncodedString(), "read": Data(read.utf8).base64EncodedString(),
            "zoom": zoom, "mode": mode.rawValue, "load": loads,
        ]
        let answer = await asks.ask {
            try? await webView.callAsyncJavaScript(
                "return await ShaftEditorHost.load(text, zoom, mode, true, load, read)", arguments: arguments, contentWorld: .page) as? Bool
        }
        guard answer == true else { return false }
        self.markdown = markdown
        return true
    }

    /// The Markdown to save, or why there is none.
    func save() async -> Answer {
        guard loaded, let webView else { return .refused(String(localized: "The editor is not ready yet.")) }
        // Each asks for itself: two at once are both answered.
        return await asks.ask {
            Self.answer(try? await webView.callAsyncJavaScript("return ShaftEditorHost.read()", contentWorld: .page))
        }
    }

    /// Out of Edit: its last text, taken in one step with the page being closed to typing. Refused: still in Edit. nil: no
    /// page is up to be read, so nothing is being typed in it.
    func leaveEdit() async -> Answer? {
        guard loaded, let webView else {
            setMode(.view)
            return nil
        }
        let answer = Self.answer(
            try? await webView.callAsyncJavaScript("return ShaftEditorHost.leaveEdit()", contentWorld: .page))
        if case .markdown = answer {
            mode = .view
            dirty = false                                       // the saver's from here, not suggestions to send
        }
        return answer
    }

    private static func answer(_ answer: Any?) -> Answer {
        let body = answer as? [String: Any]
        guard body?["ok"] as? Bool == true, let text = body?["markdown"] as? String else {
            return .refused(body?["error"] as? String ?? String(localized: "The editor gave no text."))
        }
        return .markdown(text)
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

    /// Whether the page holds suggestions not sent, asked of the page itself: `dirty` follows the typing by a moment, and
    /// a tab closed or an app quit within it dropped them without a word.
    func holdsSuggestions() async -> Bool {
        if dirty { return true }
        guard loaded else { return false }
        // A page that does not answer may hold some.
        let answered = await within(Self.patience) { await self.proposals() }
        if case .success(let proposals)? = answered { return !proposals.isEmpty }
        return true
    }

    fileprivate func pageReady() {
        let encoded = Data(markdown.utf8).base64EncodedString()
        loads += 1
        // `true`: what is on the page already is this same document, so its place is kept.
        webView?.evaluateJavaScript("ShaftEditorHost.load('\(encoded)', \(zoom), '\(mode.rawValue)', true, \(loads))")
    }

    nonisolated func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        guard let body = message.body as? [String: Any], let type = body["type"] as? String else { return }
        let ok = body["ok"] as? Bool ?? false
        let text = body["markdown"] as? String
        let error = (body["error"] as? String) ?? (body["message"] as? String)
        let flag = (body["lossless"] as? Bool) ?? (body["dirty"] as? Bool) ?? false
        let requested = body["requested"] as? String
        let load = body["load"] as? Int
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
            case "ready":
                // Again after the page was restarted: it holds nothing yet.
                ready = true
                loaded = false
                shown = false
                pageReady()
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
            case "loaded" where load != loads: break
            case "loaded":
                loaded = true
                shown = true
                lossless = flag
                dirty = false
                sendAnnotations()
            case "changed": dirty = flag
            case "snapshot":
                onSnapshot?(ok && text != nil ? .markdown(text!)
                            : .refused(error ?? String(localized: "The editor gave no text.")))
            case "markdown":
                if requested == "shortcut" { onShortcutSave?() }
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
    var dictateComment: (() -> Void)? = nil

    #if os(iOS)
    var selectionActionTitle: String? = nil
    var embedsInPage = false
    #endif

    func make() -> WKWebView {
        let configuration = WKWebViewConfiguration()
        CodeCopy.install(in: configuration)
        configuration.userContentController.add(WeakHandler(bridge), name: "shaftEditor")
        configuration.userContentController.addUserScript(WKUserScript(source: Self.links, injectionTime: .atDocumentStart,
                                                                       forMainFrameOnly: true))
        configuration.websiteDataStore = .nonPersistent()
        bridge.find.install(in: configuration)
        #if os(iOS)
        if embedsInPage {
            configuration.userContentController.addUserScript(WKUserScript(source: Self.embedded, injectionTime: .atDocumentEnd,
                                                                           forMainFrameOnly: true))
        }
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
        bridge.find.webView = view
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

    /// Inside another page the text has that page's color and margins, not its own. The page's policy takes no style
    /// element, but takes a sheet made here. flow-root: the last
    /// paragraph's margin counts in the height the app asks for, or the text would be cut.
    private static let embedded = """
    const style = new CSSStyleSheet();
    style.replaceSync('html, body, .shaft-editor { background: transparent !important; } .shaft-editor .ProseMirror { max-width: none; min-height: 0; padding: 0; display: flow-root; } .shaft-editor .ProseMirror > :first-child { margin-top: 0; }');
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, style];
    """

    private static let links = """
    document.addEventListener('click', event => {
      const link = event.target instanceof Element ? event.target.closest('a[href]') : null;
      if (!link || link.closest('[contenteditable="true"]')) return;
      const href = link.getAttribute('href') || '';
      if (href.startsWith('#')) return;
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
    func updateUIView(_ view: WKWebView, context: Context) {
        view.scrollView.isScrollEnabled = !embedsInPage
        if let menu = view as? CommentMenuWebView {
            menu.comment = comment
            menu.dictateComment = dictateComment
            menu.selectionActionTitle = selectionActionTitle
        }
    }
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
/// (Edit: Edit Markdown, Done Editing; Suggest: Discard, Send Suggestions; any mode: Comment on the selection).
/// Edit has no Save step: what the operator types is saved as they go (`DocumentAutosaver`), merged into whatever the
/// instance writes meanwhile, and the instance's changes are put into the text while they are not typing.
struct DocumentSurface: View {
    let path: String
    let doc: DocumentDetail
    @Binding var mode: DocumentMode
    let archived: Bool
    let bridge: EditorBridge
    var editMarkdown: (String) -> Void
    var comment: (CommentAnchor, Bool) -> Void
    var opened: ([String]) -> Void
    /// Another document or an artifact a link in the page names (`ChatLink.document`).
    var openDocument: (String) -> Void = { _ in }
    @Environment(DocumentsStore.self) private var docs
    @Environment(InstancesStore.self) private var instances
    @Environment(FilePreview.self) private var preview
    #if os(macOS)
    @Environment(\.openWindow) private var openWindow
    @Environment(\.pageChrome) private var chrome
    #endif
    @AppStorage(DocumentZoom.storageKey) private var zoom = 1.0
    @State private var sha: String
    /// The text the editor was last loaded with.
    @State private var loadedText: String
    @State private var busy = false
    @State private var problem: String?
    @State private var leaving: DocumentMode?
    /// Saving what Edit types, while in Edit.
    @State private var autosaver: DocumentAutosaver?
    /// The one of the Edit just left, until what was typed there is in.
    @State private var finishing: DocumentAutosaver?
    /// Which departure from Edit is the last: an earlier one, still waiting, has nothing more to do.
    @State private var departures = 0
    /// The document as last read from the server: a task that waits sees the newest, where `doc` is the one it began with.
    @State private var latest: DocumentDetail
    /// The last version read that is in the page, or in what it was saved as: what was saved since may be newer.
    @State private var seen: String
    /// The saver of the last Edit, while it has something to tell (words both changed).
    @State private var told: DocumentAutosaver?
    /// The page is being asked for its last text, on the way out of Edit.
    @State private var closing = false
    /// How often Edit was entered, each time open to typing.
    @State private var entries = 0
    /// The page's last text, which closes it to typing, as it is asked for.
    @State private var lastTexts = LatestAsked()
    /// Why the editor's latest change cannot be saved in place (Edit Markdown can).
    @State private var unsavable: String?

    init(path: String, doc: DocumentDetail, mode: Binding<DocumentMode>, archived: Bool, bridge: EditorBridge,
         editMarkdown: @escaping (String) -> Void, comment: @escaping (CommentAnchor, Bool) -> Void,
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
        _loadedText = State(initialValue: doc.text)
        _latest = State(initialValue: doc)
        _seen = State(initialValue: doc.sha)
    }

    var body: some View {
        DocumentRichEditorView(bridge: bridge, comment: archived ? nil : { commentOnSelection(dictate: false) },
                               dictateComment: archived ? nil : { commentOnSelection(dictate: true) })
            .selectionCommentButton(at: archived || bridge.selection == nil ? nil : bridge.selectionEnd,
                                    action: { commentOnSelection(dictate: false) },
                                    dictate: { commentOnSelection(dictate: true) })
            .background(Color.canvas)
            .overlay {
                if !bridge.shown && bridge.failure == nil { ProgressView() }
            }
            .pageFind(bridge.find)
            .safeAreaBar(edge: .top) {
                if bridge.loaded && !bridge.lossless && mode != .view {
                    DocumentStatus(text: String(localized: "This document has parts the editor cannot keep exactly as they are: use Edit Markdown to change it."),
                                   color: Color.warning)
                }
            }
            .safeAreaBar(edge: .bottom) {
                if let problem = problem ?? bridge.failure ?? (mode == .edit ? unsavable : nil) {
                    DocumentStatus(text: problem, color: Color.danger)
                } else if let saver = autosaver ?? finishing ?? told {
                    AutosaveStatus(autosaver: saver)
                }
            }
            #if os(macOS)
            // Beside the chat they sit in the page, as its other actions; behind another tab Escape and ⌘Return are not
            // this page's to take.
            .safeAreaBar(edge: .top) {
                if chrome == .bar, mode != .view || bridge.selection != nil {
                    HStack(spacing: Design.Space.s8) {
                        Spacer(minLength: 0)
                        actions
                    }
                    .controlSize(.small)
                    .padding(.horizontal, Design.Space.s12)
                    .padding(.vertical, Design.Space.s4)
                    .background(Color.canvas)
                }
            }
            #endif
            .toolbar {
                #if os(macOS)
                if chrome == .window { ToolbarItemGroup(placement: .primaryAction) { actions } }
                #else
                ToolbarItemGroup(placement: .primaryAction) { actions }
                if mode != .view {
                    ToolbarItem(placement: .confirmationAction) { confirmation }
                }
                #endif
            }
            .onChange(of: zoom) { _, new in bridge.setZoom(DocumentZoom.stepped(new)) }
            .onChange(of: mode, initial: true) { _, new in
                problem = nil
                told = nil
                // The page opens in the new mode once what Edit typed is in.
                if new != .edit, autosaver != nil || finishing != nil { return leaveEdit() }
                bridge.setMode(new)
                if new == .edit { entries += 1 }
                if new == .edit, autosaver == nil { startAutosave() }
            }
            .onChange(of: doc, initial: true) { _, doc in
                latest = doc
                bridge.annotate(doc)
                if let saver = autosaver ?? finishing {
                    // The instance wrote: shown at once when nothing is unsaved, else merged with what was typed.
                    Task { await saver.remote(text: doc.text, sha: doc.sha) }
                } else if doc.sha == sha {
                    seen = sha
                } else if mode == .view || !bridge.dirty {
                    // A newer version arrived while only reading: show it.
                    show(doc.text, sha: doc.sha)
                }
            }
            .onChange(of: bridge.loaded) { _, loaded in
                // A version that came before the page was up.
                if loaded, let autosaver { Task { await autosaver.catchUp() } }
            }
            .onChange(of: autosaver?.sha) { _, saved in if let saved { sha = saved } }
            .onDisappear {
                // Closing the window keeps what was typed: the last text goes out on its own.
                if let saver = autosaver ?? finishing { Task { await saver.flush() } }
            }
            .onAppear {
                bridge.onShortcutSave = { if mode == .edit, let autosaver { Task { await autosaver.flush() } } }
                bridge.finishSaving = finishSaving
                bridge.reopenEdit = { if mode == .edit, autosaver != nil, !closing { bridge.setMode(.edit) } }
                bridge.holdsTyping = { autosaver != nil || finishing != nil }
                bridge.onSnapshot = { answer in
                    guard let autosaver else { return }
                    switch answer {
                    case .markdown(let text):
                        unsavable = nil
                        autosaver.edited(text)
                    case .refused(let why):
                        unsavable = why
                    }
                }
                bridge.onThreads = opened
                bridge.onDecide = { id, accept in decide(id, accept: accept) }
                bridge.onLink = { href in followLink(href) }
            }
            #if os(macOS)
            .onChange(of: archived, initial: true) { _, archived in
                bridge.onCommandLink = { href in followLink(href, background: true, archived: archived) }
            }
            #endif
            .confirmationDialog("Drop your changes to \(path)?", isPresented: Binding(
                get: { leaving != nil }, set: { if !$0 { leaving = nil } }), titleVisibility: .visible) {
                Button("Discard changes", role: .destructive) {
                    let next = leaving
                    leaving = nil
                    if mode == .edit { dropEdit(for: next ?? .view) } else { bridge.discard() }
                    if let next { mode = next }
                }
            }
    }

    /// The editor shows `text`, the server's version `sha`; while suggesting, only if nothing was written meanwhile.
    private func show(_ text: String, sha: String) {
        guard mode == .suggest, bridge.loaded else {
            open(text, sha: sha)
            return
        }
        Task {
            guard await bridge.replace(markdown: text, read: loadedText) else { return }
            self.sha = sha
            seen = sha
            loadedText = text
        }
    }

    private func open(_ text: String, sha: String) {
        self.sha = sha
        seen = sha
        loadedText = text
        bridge.reload(markdown: text)
    }

    private func startAutosave() {
        unsavable = nil
        // Back in Edit before what was typed there was in: the same saving goes on.
        if let saver = finishing {
            finishing = nil
            autosaver = saver
            return
        }
        let saver = DocumentAutosaver(text: loadedText, sha: sha) { [docs, path] text, base, id in
            try await docs.autosave(path: path, text: text, base: base, id: id)
        }
        // The saver reads and writes the page for as long as it lives, in Edit and as it is left.
        saver.apply = { [bridge] text, read in await bridge.replace(markdown: text, read: read) }
        saver.current = { [bridge] in
            if case .markdown(let text) = await bridge.save() { return text }
            return nil
        }
        autosaver = saver
        // A version that came while suggestions kept it from being shown.
        let latest = latest
        if latest.sha != sha, latest.sha != seen { Task { await saver.remote(text: latest.text, sha: latest.sha) } }
    }

    private func finishSaving() async -> String? {
        guard let saver = autosaver ?? finishing else { return nil }
        // Already on its way out of Edit: that has its own limit, and stays in Edit when the page does not answer.
        while closing { try? await Task.sleep(for: .milliseconds(20)) }
        // Its last text, and no more typing: what came after it would go with the page.
        let leaves = autosaver == nil, entered = entries
        let asked = leaves ? lastTexts.asked : lastTexts.next()
        if !leaves {
            switch await lastText(for: saver, asked: asked) {
            case .markdown(let text)?:
                unsavable = nil
                saver.edited(text)
            case .refused(let why)?:
                unsavable = why
                return why
            case nil: break
            }
        }
        // Offline, a save is tried again without end: what is asked is whether it is in, not that it ends.
        var done = false
        Task {
            await saver.flush()
            done = true
        }
        // On its way out of Edit, also since, the page may come back to it and be typed in.
        for _ in 0..<60 where !done || finishing === saver { try? await Task.sleep(for: .milliseconds(50)) }
        // It did, with the same saver or a new one: its last text now.
        if let now = autosaver ?? finishing, now !== saver || (autosaver != nil && (leaves || entered != entries)) {
            return await finishSaving()
        }
        if finishing === saver, done, !saver.hasUnsaved {
            return String(localized: "The page is not answering. Try again in a moment.")
        }
        guard unsavable != nil || !done || saver.hasUnsaved else { return nil }
        if asked == lastTexts.asked { bridge.reopenEdit?() }    // asked again since: that one closed it
        if let unsavable { return unsavable }
        if case .failed(let why) = saver.status { return why }
        return String(localized: "The last changes are not saved yet.")
    }

    /// The page's last text, closing it to typing; nil: no page is up. One that does not answer within `patience` is said to,
    /// and when it does after all, its text is kept and it takes typing again: it was not let go of. Asked again since, that
    /// one has the newer text, and says whether it stays closed.
    private func lastText(for saver: DocumentAutosaver, asked: Int) async -> EditorBridge.Answer? {
        let given = await lastTexts.within(EditorBridge.patience, asked: asked, late: { text in
            if case .markdown(let text)? = text, autosaver === saver || finishing === saver {
                unsavable = nil
                saver.edited(text)
            }
            bridge.setMode(mode)
        }, of: { await bridge.leaveEdit() })
        return given ?? .refused(EditorBridge.silent)
    }

    /// Out of Edit: the page takes no more typing from the moment its text is read, and opens in the mode chosen once that
    /// text is in. A change that cannot be read or saved is not left behind: back to Edit, asking whether to drop it.
    private func leaveEdit() {
        guard let saver = autosaver, !closing else { return }  // already on its way: it goes to the mode chosen last
        closing = true
        Task {
            let answer = await lastText(for: saver, asked: lastTexts.next())
            closing = false
            // The saver's from here, whatever comes next: the page tells of no change made before it was closed.
            if case .markdown(let text)? = answer { saver.edited(text) }
            guard autosaver === saver else { return }
            guard mode != .edit else { return bridge.setMode(.edit) }           // back before it had left
            if case .refused(let why)? = answer {
                unsavable = why
                return stayInEdit()
            }
            unsavable = nil
            autosaver = nil
            finishing = saver
            await finish(saver)
        }
    }

    private func finish(_ saver: DocumentAutosaver) async {
        departures += 1
        let departure = departures
        // Not once back in Edit, where the same saving goes on, nor for one that left again since.
        func stillLeaving() -> Bool { finishing === saver && departures == departure }
        repeat {
            await Task.yield()
            let answers = await pageAnswers {
                if isNew(to: saver) { await saver.remote(text: latest.text, sha: latest.sha) }
                await saver.flush()
                await saver.catchUp()
            }
            guard stillLeaving() else { return }
            guard answers else { return stayInEdit(silent: saver) }
            guard !saver.hasUnsaved else {
                finishing = nil
                autosaver = saver
                return stayInEdit()
            }
            // The server refuses to say what it holds: what was last read of it.
            if case .failed = saver.status, !saver.busy, isNew(to: saver) {
                finishing = nil
                saver.drop()
                bridge.setMode(mode)
                return open(latest.text, sha: latest.sha)
            }
            // Suggestions are told from the document as it is saved, not as Edit found it.
            if !bridge.startsFrom(saver.saved) {
                let text = saver.saved
                let put = Put()
                let answers = await pageAnswers { put.done = await bridge.replace(markdown: text, read: text) }
                guard stillLeaving() else { return }
                guard answers else { return stayInEdit(silent: saver) }
                if !put.done { bridge.reload(markdown: text) }
            }
            // Another version may have come at each wait: the page opens only on the last one.
        } while saver.busy || isNew(to: saver) || !bridge.startsFrom(saver.saved)
        finishing = nil
        sha = saver.sha
        seen = latest.sha
        loadedText = saver.saved
        if saver.conflicts > 0 { told = saver }
        saver.drop()                                            // nothing is left in it, and the page is not its any more
        bridge.setMode(mode)
    }

    /// Whether the last version read is one neither this saver nor the page has had: a read that failed after a save leaves
    /// an older one there, which is not to be shown over it.
    private func isNew(to saver: DocumentAutosaver) -> Bool { latest.sha != seen && !saver.knows(latest.sha) }

    private final class Put { var done = false }

    /// Whether the page answered what `work` asks of it. If it does later, the message goes.
    private func pageAnswers(during work: @escaping @MainActor () async -> Void) async -> Bool {
        await bridge.asks.answers(late: { if unsavable == EditorBridge.silent { unsavable = nil } }, during: work)
    }

    /// The page fell silent on its way out of Edit: the same saving goes on, and it takes typing again once it answers.
    private func stayInEdit(silent saver: DocumentAutosaver) {
        finishing = nil
        autosaver = saver
        unsavable = EditorBridge.silent
        stayInEdit()
    }

    private func stayInEdit() {
        leaving = mode
        mode = .edit
    }

    /// Leave Edit without the change that cannot be saved: what was saved before it stays.
    private func dropEdit(for next: DocumentMode) {
        guard let saver = autosaver else { return }
        autosaver = nil
        unsavable = nil
        saver.drop()
        bridge.setMode(next)
        if saver.knows(latest.sha) {
            open(saver.saved, sha: saver.sha)
            seen = latest.sha
        } else {
            open(latest.text, sha: latest.sha)                  // it came while the change could not be saved
        }
    }

    private func followLink(_ href: String, background: Bool = false, archived: Bool? = nil) {
        guard let url = URL(string: href)
            ?? href.addingPercentEncoding(withAllowedCharacters: .urlFragmentAllowed).flatMap(URL.init(string:)) else {
            preview.error = String(localized: "This link can't be opened here: \(href)")
            return
        }
        _ = ChatLink.follow(url, instance: docs.instance, from: path, client: instances.client, preview: preview) { target in
            #if os(macOS)
            if background {
                LinkWindows.follow(target, instance: docs.instance, cid: docs.cid, archived: archived ?? self.archived,
                                   click: .background, using: openWindow)
                return
            }
            if LinkWindows.click == .window {
                LinkWindows.open(target, instance: docs.instance, cid: docs.cid, archived: self.archived,
                                 using: openWindow)
                return
            }
            #endif
            openDocument(target)
        }
    }

    /// A comment on the text selected in the editor, anchored where it starts in the rendered text.
    private func commentOnSelection(dictate: Bool) {
        guard let selection = bridge.selection, !archived else { return }
        let rendered = RenderedText.plain(AgentMarkdown.documentBody(doc.text))
        var anchor = CommentAnchor(exact: selection.exact, prefix: selection.prefix, suffix: selection.suffix, start: 0)
        anchor.start = Anchoring.locate(anchor, in: rendered)?.location ?? 0
        comment(anchor, dictate)
    }

    @ViewBuilder
    private var actions: some View {
        // Kept beside the floating one: it still comments on a selection scrolled out of sight.
        if bridge.selection != nil, !archived {
            Button { commentOnSelection(dictate: false) } label: { Label("Comment", systemImage: "text.bubble") }
                .help("Comment on the selection")
            Button { commentOnSelection(dictate: true) } label: { Label("Dictate Comment", systemImage: "mic") }
                .help("Comment on the selection by dictating")
        }
        switch mode {
        case .view:
            EmptyView()
        case .edit:
            Button {
                Task {
                    // Saved first, so the Markdown sheet starts from the document as it is now.
                    await autosaver?.flush()
                    editMarkdown(autosaver?.saved ?? doc.text)
                }
            } label: { Label("Edit Markdown", systemImage: "chevron.left.forwardslash.chevron.right") }
                .help("Edit Markdown")
        case .suggest:
            Button("Discard") { finish(.view) }
                .keyboardShortcut(escapeShortcut)
                .disabled(!bridge.dirty)
        }
        #if os(macOS)
        confirmation
        #endif
    }

    /// Esc leaves the mode, except while the find bar shows: there it closes the bar (a button's key equivalent
    /// would take it before the bar's field).
    private var escapeShortcut: KeyboardShortcut? { bridge.find.shown ? nil : .cancelAction }

    @ViewBuilder
    private var confirmation: some View {
        switch mode {
        case .view:
            EmptyView()
        case .edit:
            // Nothing to save: Done only leaves Edit, once the last change is in.
            Button("Done Editing") { mode = .view }
                .keyboardShortcut(escapeShortcut)
                .buttonStyle(.borderedProminent)
        case .suggest:
            Button("Send Suggestions") { sendSuggestions() }
                .keyboardShortcut(.return, modifiers: .command)
                .disabled(busy || !bridge.loaded || !bridge.dirty)
                .buttonStyle(.borderedProminent)
        }
    }

    /// Leave Suggest: with changes, after the operator says to drop them.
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
}

/// Where autosave is: saving, saved (with the instance's changes, or places where both changed and the operator's
/// text was kept), or why the last save failed (it is tried again).
struct AutosaveStatus: View {
    let autosaver: DocumentAutosaver

    var body: some View {
        switch autosaver.status {
        case .idle:
            EmptyView()
        case .saving:
            DocumentStatus(text: String(localized: "Saving…"), color: Color.textSecondary)
        case .saved(let merged):
            if autosaver.conflicts > 0 {
                DocumentStatus(text: autosaver.conflicts == 1
                               ? String(localized: "Saved. You and the instance changed the same words in 1 place: yours were kept (theirs are in History).")
                               : String(localized: "Saved. You and the instance changed the same words in \(autosaver.conflicts) places: yours were kept (theirs are in History)."),
                               color: Color.warning)
            } else {
                DocumentStatus(text: merged ? String(localized: "Saved, with the instance's changes added.")
                                            : String(localized: "Saved"),
                               color: Color.textSecondary)
            }
        case .failed(let why):
            DocumentStatus(text: String(localized: "Not saved yet: \(why)"), color: Color.danger)
        }
    }
}
