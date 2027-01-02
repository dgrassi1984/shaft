import CoreFoundation
import ImageIO
import PDFKit
import SHAFTKit
import UniformTypeIdentifiers
import SwiftUI
import WebKit

#if os(macOS)
import AppKit
#else
import UIKit
#endif

struct ArtifactStateRequest: Sendable {
    let op: String
    let key: String?
    let json: String?
}

@MainActor
final class ArtifactProposal {
    let text: String
    let writes: [Task<Void, Never>]
    var onInvalidated: (() -> Void)?
    private var reply: ((Bool) -> Void)?
    var isPending: Bool { reply != nil }
    /// The operator pressed Send: only the server's answer settles it, whatever closes meanwhile.
    var sending = false
    private(set) var closedWhileSending = false

    init(text: String, writes: [Task<Void, Never>], reply: @escaping (Bool) -> Void) {
        self.text = text
        self.writes = writes
        self.reply = reply
    }

    func finish(sent: Bool) {
        let reply = self.reply
        self.reply = nil
        onInvalidated = nil
        reply?(sent)
    }

    /// Closed without being sent.
    func close() {
        guard !sending else { closedWhileSending = true; return }
        finish(sent: false)
    }

    func invalidate() {
        guard !sending else { closedWhileSending = true; return }
        let notify = onInvalidated
        finish(sent: false)
        // A reload can happen inside updateNSView/updateUIView.
        Task { notify?() }
    }
}

@MainActor
protocol ArtifactPagePlaces: AnyObject {
    func update(_ page: ArtifactPage, store: ArtifactsStore, in view: WKWebView, loaded: Bool)
    func detach(from view: WKWebView)
    func commentsExpanded()
    func reveal(_ id: String, slug: String, version: String)
}

@MainActor
struct ArtifactWebView {
    var page: ArtifactPage
    let rules: WKContentRuleList
    /// The operator confirms links reported by the artifact before the app opens them.
    let openLink: (URL) -> Void
    /// The supervisor's selection script reports the selected text, its context and where it ends for an HTML page.
    var onSelection: ((PageSelection?) -> Void)? = nil
    var stateStore: ((ArtifactStateRequest) async throws -> String)? = nil
    var onProposal: ((ArtifactProposal) -> Void)? = nil
    var acceptsProposals = true
    /// 💬 Comment in the selection's own menu (iOS: CommentMenuWebView); the Mac floats it beside the selection instead.
    var onComment: (() -> Void)? = nil
    var onDictateComment: (() -> Void)? = nil
    /// The page's zoom (ArtifactZoom); a deck fits its slides to the window and ignores it.
    var zoom: CGFloat = 1

    var deckHost: DeckHost? = nil
    var deckState: DeckState? = nil
    var deckHTMLVersion: String? = nil
    var deckMode: DeckMode = .edit
    var deckModeRevision: UUID? = nil
    var deckJump: DeckJump? = nil
    var onDeckMessage: ((DeckMessage) -> Void)? = nil
    var deckCapabilities = DeckCapabilities()
    var saveDeckEdit: ((DeckEdit) async throws -> DeckState)? = nil
    var deckFile: ((DeckExport) -> Void)? = nil
    var deckFailure: ((String) -> Void)? = nil
    var fetchDeckImage: ((String) async throws -> DeckImage)? = nil
    /// A file the page hands over itself (`<a download href="data:…">`, a blob: link): its bytes and the name it
    /// suggests, for the operator to save. Nothing comes from the network: the rule list still blocks every load.
    var onDownload: ((Data, String) -> Void)? = nil
    /// ⌘F in the page (`PageFind`); nil: none, as a deck being presented.
    var find: PageFind? = nil
    var places: (bridge: any ArtifactPagePlaces, store: ArtifactsStore)? = nil

    static func compileRules() async throws -> WKContentRuleList? {
        try await WKContentRuleListStore.default().compileContentRuleList(
            forIdentifier: "shaft-artifact-block-loads",
            encodedContentRuleList: #"[{"trigger":{"url-filter":".*"},"action":{"type":"block"}}]"#
        )
    }

    static func embedding(_ state: DeckState, in page: ArtifactPage) -> ArtifactPage? {
        let marker = #"<script type="application/json" id="shaft-deck">"#
        guard page.kind == "deck", let start = page.html.range(of: marker)?.upperBound,
              let end = page.html.range(of: "</script>", range: start..<page.html.endIndex)?.lowerBound,
              let data = try? JSONEncoder().encode(state) else { return nil }
        var copy = page
        let payload = String(decoding: data, as: UTF8.self).replacingOccurrences(of: "<", with: #"\u003c"#)
        copy.html.replaceSubrange(start..<end, with: payload)
        copy.version = state.version
        copy.title = state.title
        copy.threads = []
        return copy
    }

    /// The name a page suggests for a download, as one plain file name: no folder, no hidden or empty name.
    nonisolated static func downloadName(_ suggested: String) -> String {
        let last = (suggested as NSString).lastPathComponent
            .replacingOccurrences(of: ":", with: "-")
            .trimmingCharacters(in: .whitespacesAndNewlines.union(CharacterSet(charactersIn: ".")))
        return last.isEmpty ? "download" : last
    }

    func makeCoordinator() -> Coordinator { Coordinator(openLink: openLink, onSelection: onSelection) }

    static let selectionHandler = "shaftSelection"
    static let deckHandler = "shaftDeck"
    static let stateHandler = "shaftState"
    private static let proposeHandler = "shaftPropose"
    private static let touchHandler = "shaftTouch"
    // WebKit preserves script order within a world so code copy can consume its own gestures first.
    private static let touchWorld = CodeCopy.world

    private static let touchScript = """
        (() => {
            const report = event => {
                const typing = event.type === "keydown" && event.target instanceof Element &&
                    (event.target.isContentEditable || event.target.matches("textarea, select, input:not([type=button], [type=submit], [type=checkbox], [type=radio])"));
                if (event.isTrusted && !event.repeat && !typing &&
                    (event.type === "click" || event.key === "Enter" || event.key === " ")) {
                    window.webkit.messageHandlers.shaftTouch.postMessage(true);
                }
            };
            window.addEventListener("click", report, true);
            window.addEventListener("keydown", report, true);
        })();
        """

    func makeWebView(_ coordinator: Coordinator, captureKeys: Bool = true, thumbnail: Bool = false) -> WKWebView {
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .nonPersistent()
        configuration.preferences.javaScriptCanOpenWindowsAutomatically = false
        configuration.preferences.shouldPrintBackgrounds = true
        configuration.defaultWebpagePreferences.allowsContentJavaScript = true
        configuration.userContentController.add(rules)
        if thumbnail {
            // An unshown web view may never receive a display refresh.
            configuration.userContentController.addUserScript(WKUserScript(source: """
                window.requestAnimationFrame = callback => setTimeout(() => callback(performance.now()), 16);
                window.cancelAnimationFrame = id => clearTimeout(id);
                """, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        }
        // The deck's slide snapshots (no keys of their own) are not what the find bar searches.
        if captureKeys { find?.install(in: configuration) }
        if page.kind == "deck" {
            configuration.userContentController.add(WeakHandler(coordinator), name: Self.deckHandler)
        } else if onSelection != nil {
            configuration.userContentController.add(WeakHandler(coordinator), name: Self.selectionHandler)
        }
        if page.kind == "page", stateStore != nil {
            configuration.userContentController.addScriptMessageHandler(WeakReplyHandler(coordinator),
                                                                        contentWorld: .page, name: Self.stateHandler)
        }
        if !thumbnail, captureKeys, page.kind != "deck" { CodeCopy.install(in: configuration) }
        if !thumbnail, captureKeys, page.kind == "page", onProposal != nil {
            let controller = configuration.userContentController
            controller.addScriptMessageHandler(WeakReplyHandler(coordinator), contentWorld: .page,
                                               name: Self.proposeHandler)
            controller.add(WeakHandler(coordinator), contentWorld: Self.touchWorld, name: Self.touchHandler)
            controller.addUserScript(WKUserScript(source: Self.touchScript, injectionTime: .atDocumentStart,
                                                  forMainFrameOnly: true, in: Self.touchWorld))
        }
        let view: WKWebView
        #if os(iOS)
        if thumbnail { view = WKWebView(frame: .zero, configuration: configuration) }
        else if page.kind == "deck" && captureKeys { view = DeckKeyboardWebView(frame: .zero, configuration: configuration) }
        else { view = CommentMenuWebView(frame: .zero, configuration: configuration) }
        #else
        view = WKWebView(frame: .zero, configuration: configuration)
        if page.kind == "deck" && captureKeys { coordinator.captureDeckKeys(in: view) }
        #endif
        view.navigationDelegate = coordinator
        view.uiDelegate = coordinator
        view.allowsLinkPreview = false
        view.underPageBackgroundColor = .clear
        if captureKeys { find?.webView = view }
        #if os(iOS)
        view.isOpaque = false
        view.backgroundColor = .clear
        #endif
        return view
    }

    @MainActor
    final class Coordinator: NSObject, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler, WKScriptMessageHandlerWithReply, WKDownloadDelegate {
        private var loadedPageKey: String?
        private var pageNavigation: WKNavigation?
        private var placesLoaded = false
        private var printingPage = false
        private weak var places: (any ArtifactPagePlaces)?
        private var awaitingInitialLoad = false
        private(set) var finishedLoad = false
        private(set) var loadFailure: Error?
        private let openLink: (URL) -> Void
        var onSelection: ((PageSelection?) -> Void)?
        private var stateStore: ((ArtifactStateRequest) async throws -> String)?
        private var stateWrites: [UUID: Task<Void, Never>] = [:]
        private var proposalGate = PageMessage.Gate()
        private var proposal: ArtifactProposal?
        private var proposalDocumentReady = false
        private var deckEnabled = false
        private var ready = false
        private var messages: [Outgoing] = []
        private var outgoing: Task<Void, Never>?
        private var imageTask: Task<Void, Never>?
        private struct ImageRequest: Hashable {
            let path: String
            let sha: String
        }

        private var pendingImages: [ImageRequest] = []
        private var requestedImages: Set<ImageRequest> = []
        private var state: DeckState?
        private var threads: [CommentThread]?
        private var modeRevision: UUID?
        private var mode: DeckMode?
        private var jump: DeckJump?
        private var onDeckMessage: ((DeckMessage) -> Void)?
        private var host: ArtifactWebView?
        private var capabilities: DeckCapabilities?
        private var editTask: Task<Void, Never>?
        private weak var webView: WKWebView?
        private var dirty = false
        private var saveRefusal: String?
        private var flushingEdits: Task<String?, Never>?
        private var discarded = false
        private var exportTask: Task<Void, Never>?
        // A print can come from any artifact window. A native export already rendering in another window must finish first.
        private static var activeExports = 0
        private static var printInProgress = false
        private var renderingDeckPDF = false
        private var position: DeckPosition?
        private var images: [String: DeckImage] = [:]
        #if os(macOS)
        private var keyMonitor: Any?
        #endif
        private var fetchDeckImage: ((String) async throws -> DeckImage)?

        private struct Outgoing {
            let body: [String: Any]
            var jump: DeckJump? = nil
            var didSend: (() -> Void)? = nil
        }

        init(openLink: @escaping (URL) -> Void, onSelection: ((PageSelection?) -> Void)?) {
            self.openLink = openLink
            self.onSelection = onSelection
        }

        /// The page's selection report, checked for shape and size. Older scripts can omit `rect`, `start` and `times`.
        func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
            guard message.frameInfo.isMainFrame else { return }
            if message.name == ArtifactWebView.touchHandler {
                if proposalDocumentReady, !printingPage, host?.acceptsProposals == true {
                    proposalGate.recordTouch(at: ProcessInfo.processInfo.systemUptime)
                }
                return
            }
            if deckEnabled, message.name == ArtifactWebView.deckHandler, let deck = DeckMessage(message.body),
               let view = message.webView {
                receive(deck, in: view)
                return
            }
            guard !deckEnabled, message.name == ArtifactWebView.selectionHandler, let body = message.body as? [String: Any],
                  body["shaft"] as? String == "selection", let exact = body["exact"] as? String,
                  let prefix = body["prefix"] as? String, let suffix = body["suffix"] as? String,
                  // code points, as the server counts an anchor (a grapheme count let combining marks through)
                  exact.unicodeScalars.count <= 2000, prefix.unicodeScalars.count <= 32,
                  suffix.unicodeScalars.count <= 32 else { return }
            let text = exact.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !text.isEmpty else { onSelection?(nil); return }
            let start = Self.pageOffset(body["start"]) ?? 0
            let end = PageSelection.end(PageSelection.numbers(body["rect"]), zoom: message.webView?.pageZoom ?? 1)
            var anchor = CommentAnchor(exact: text, prefix: prefix, suffix: suffix, start: start)
            anchor.times = Self.pageOffset(body["times"]).flatMap { $0 > 0 ? $0 : nil }
            onSelection?(PageSelection(anchor: anchor, end: end))
        }

        static func pageOffset(_ value: Any?) -> Int? {
            guard let number = value as? NSNumber, CFGetTypeID(number) != CFBooleanGetTypeID(),
                  let offset = number as? Int, offset >= 0 else { return nil }
            return offset
        }

        func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage,
                                   replyHandler: @escaping @MainActor (Any?, String?) -> Void) {
            if message.name == ArtifactWebView.proposeHandler {
                receiveProposal(message, reply: replyHandler)
                return
            }
            guard message.frameInfo.isMainFrame, message.name == ArtifactWebView.stateHandler,
                  let store = stateStore else {
                replyHandler(nil, "State is available only in the artifact page.")
                return
            }
            guard let body = message.body as? [String: Any], body["shaft"] as? String == "state",
                  let op = body["op"] as? String, ["get", "set", "remove"].contains(op),
                  op == "get" || body["key"] is String,
                  op != "set" || body["json"] is String else {
                replyHandler(nil, "Invalid state request.")
                return
            }
            let request = ArtifactStateRequest(op: op, key: body["key"] as? String, json: body["json"] as? String)
            let write = op == "get" ? nil : UUID()
            if write != nil { proposal?.invalidate() }
            let task = Task { @MainActor in
                defer { if let write { stateWrites[write] = nil } }
                do {
                    replyHandler(["json": try await store(request)], nil)
                } catch APIError.server(_, let error) {
                    replyHandler(nil, error.message)
                } catch {
                    replyHandler(nil, APIError.from(error)?.message ?? "State request cancelled.")
                }
            }
            if let write { stateWrites[write] = task }
        }

        private func receiveProposal(_ message: WKScriptMessage, reply: @escaping @MainActor (Any?, String?) -> Void) {
            guard message.frameInfo.isMainFrame, proposalDocumentReady, !printingPage, let host, host.page.kind == "page",
                  host.acceptsProposals, let offer = host.onProposal else {
                reply(nil, "Messages can only be proposed from the open artifact page.")
                return
            }
            guard let body = message.body as? [String: Any], body["shaft"] as? String == "propose",
                  let text = body["text"] as? String else {
                reply(nil, "Invalid message proposal.")
                return
            }
            switch proposalGate.propose(text, at: ProcessInfo.processInfo.systemUptime) {
            case .failure(let refusal):
                reply(nil, refusal.rawValue)
            case .success(let cleaned):
                let proposal = ArtifactProposal(text: cleaned, writes: Array(stateWrites.values)) { [weak self] sent in
                    self?.proposal = nil
                    self?.proposalGate.close(at: ProcessInfo.processInfo.systemUptime)
                    reply(["sent": sent], nil)
                }
                self.proposal = proposal
                offer(proposal)
            }
        }

        private func closeProposalDocument() {
            proposalDocumentReady = false
            proposalGate.resetTouch()
            proposal?.invalidate()
        }

        func update(_ host: ArtifactWebView, in view: WKWebView) {
            if !host.acceptsProposals { proposalGate.resetTouch() }
            self.host = host
            let page = host.page
            onSelection = host.onSelection
            stateStore = page.kind == "page" ? host.stateStore : nil
            #if os(iOS)
            if let menu = view as? CommentMenuWebView {
                menu.comment = page.kind == "deck" ? nil : host.onComment
                menu.dictateComment = page.kind == "deck" ? nil : host.onDictateComment
            }
            #endif
            onDeckMessage = host.onDeckMessage
            fetchDeckImage = host.fetchDeckImage
            deckEnabled = page.kind == "deck"
            webView = view
            host.deckHost?.printer = self
            let zoom = deckEnabled ? 1 : host.zoom
            if view.pageZoom != zoom { view.pageZoom = zoom }
            if deckEnabled {
                host.deckHost?.bridge = self
            }
            let key = deckEnabled ? page.slug : "\(page.slug)\n\(page.version)"
            if loadedPageKey != key {
                closeProposalDocument()
                loadedPageKey = key
                // The first state is already in the document. Later states stay in this web view.
                if host.deckState?.version == host.deckHTMLVersion { state = host.deckState }
                awaitingInitialLoad = true
                finishedLoad = false
                placesLoaded = false
                loadFailure = nil
                pageNavigation = view.loadHTMLString(page.html, baseURL: nil)
            }
            updatePlaces(in: view)
            guard deckEnabled else { return }
            if editTask == nil, state != host.deckState, let updated = host.deckState,
               let json = Self.json(updated) {
                adopt(updated)
                enqueue("state", ["state": json], in: view)
            }
            if threads != page.threads {
                threads = page.threads
                enqueue("threads", ["threads": page.threads.compactMap(DeckMessage.threadPayload)], in: view)
            }
            if mode != host.deckMode || modeRevision != host.deckModeRevision {
                mode = host.deckMode
                modeRevision = host.deckModeRevision
                enqueue("mode", ["mode": host.deckMode.rawValue], in: view)
            }
            if capabilities != host.deckCapabilities {
                capabilities = host.deckCapabilities
                enqueue("can", host.deckCapabilities.fields, in: view)
            }
            if let target = host.deckJump, jump != target, canGo(to: target.slide, mode: host.deckMode) {
                jump = target
                var fields = ["slide": target.slide]
                fields["el"] = target.el
                enqueue("go", fields, jump: target, in: view)
            }
        }

        private func canGo(to slide: String, mode: DeckMode) -> Bool {
            guard let state else { return true }
            guard state.order.contains(slide) else { return false }
            return mode == .edit || mode == .grid || !state.skipped.contains(slide)
        }

        private func receive(_ message: DeckMessage, in view: WKWebView) {
            if case .ready = message {
                guard !ready else { return }
                ready = true
                let order = ["state", "threads", "mode", "go", "can"]
                messages.sort {
                    (order.firstIndex(of: $0.body["type"] as? String ?? "") ?? order.count)
                        < (order.firstIndex(of: $1.body["type"] as? String ?? "") ?? order.count)
                }
                flush(in: view)
                return
            }
            guard ready else { return }
            switch message {
            case .link(let url):
                openLink(url)
            case .need(let paths):
                loadImages(paths, in: view)
            case .view(let position, _):
                self.position = position
                // A go sent by the host reports a view too. It must not move the other window back.
                let commanded = commandedSlide != nil || messages.contains { $0.jump != nil }
                onDeckMessage?(.view(position, commanded: commanded))
            case .edit(let id, let edit):
                saveEdit(id, edit: edit, in: view)
            case .dirty(let on):
                dirty = on
                if !on { saveRefusal = nil }
            case .history:
                if capabilities?.history == true { onDeckMessage?(message) }
            case .file(let file):
                if Self.printInProgress {
                    host?.deckFailure?(ArtifactPrintError.busy.localizedDescription)
                } else if !file.google || capabilities?.google == true {
                    host?.deckFile?(file)
                }
            case .print:
                if !Self.printInProgress, exportTask == nil, host?.deckFile != nil {
                    export { try await self.printDeck(in: view) }
                } else {
                    if Self.printInProgress { host?.deckFailure?(ArtifactPrintError.busy.localizedDescription) }
                    // printDeck removes the layout when the current render finishes.
                    if !renderingDeckPDF {
                        Task { _ = try? await view.evaluateJavaScript("window.shaftDeck.printed()") }
                    }
                }
            case .failed(let what, let reason):
                if what == "png", reason.localizedCaseInsensitiveContains("taint") {
                    export { try await self.snapshotSlide(in: view) }
                } else {
                    host?.deckFailure?(reason)
                }
            default:
                onDeckMessage?(message)
            }
        }

        private static func json(_ state: DeckState) -> Any? {
            guard let data = try? JSONEncoder().encode(state) else { return nil }
            return try? JSONSerialization.jsonObject(with: data)
        }

        private func adopt(_ state: DeckState) {
            self.state = state
            requestedImages = requestedImages.filter { state.images[$0.path]?.sha == $0.sha }
            images = images.filter { state.images[$0.key]?.sha == $0.value.sha }
        }

        private func saveEdit(_ id: String, edit: DeckEdit, in view: WKWebView) {
            guard !discarded else { return }
            let unavailable = String(localized: "The deck cannot be edited right now.", table: "Deck")
            guard capabilities?.edit == true, let save = host?.saveDeckEdit, editTask == nil else {
                saveRefusal = unavailable
                enqueue("refused", ["id": id, "reason": unavailable], in: view)
                return
            }
            saveRefusal = nil
            editTask = Task {
                defer { editTask = nil }
                do {
                    let updated = try await save(edit)
                    guard !Task.isCancelled, !discarded else { return }
                    adopt(updated)
                    var reply: [String: Any] = ["id": id]
                    reply["state"] = Self.json(updated)
                    enqueue("saved", reply, in: view)
                } catch {
                    guard !Task.isCancelled, !discarded else { return }
                    let reason: String
                    if case .server(_, let refusal)? = error as? APIError { reason = refusal.message }
                    else { reason = APIError.from(error)?.message ?? unavailable }
                    saveRefusal = reason
                    var reply: [String: Any] = ["id": id, "reason": reason]
                    if case .server(409, let refusal)? = error as? APIError, refusal.code == "changed", let state = refusal.state {
                        adopt(state)
                        reply["state"] = Self.json(state)
                    }
                    enqueue("refused", reply, in: view)
                }
            }
        }

        private func export(action: @escaping @MainActor () async throws -> DeckExport) {
            if Self.printInProgress {
                host?.deckFailure?(ArtifactPrintError.busy.localizedDescription)
                return
            }
            guard exportTask == nil, host?.deckFile != nil else { return }
            Self.activeExports += 1
            exportTask = Task {
                defer {
                    exportTask = nil
                    Self.activeExports -= 1
                }
                do {
                    let file = try await action()
                    if !Task.isCancelled { host?.deckFile?(file) }
                } catch {
                    if !Task.isCancelled { host?.deckFailure?(error.localizedDescription) }
                }
            }
        }

        #if os(macOS)
        fileprivate func captureDeckKeys(in view: WKWebView) {
            keyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak view] event in
                guard let view, let window = view.window, event.window === window,
                      let responder = window.firstResponder as? NSView,
                      responder === view || responder.isDescendant(of: view) else { return event }
                let flags = event.modifierFlags.intersection([.command, .option, .control, .shift])
                let key = event.charactersIgnoringModifiers?.lowercased()
                let editing = flags.contains(.command) && !flags.contains(.option) && !flags.contains(.control)
                    && (key == "z" || (!flags.contains(.shift) && (key == "b" || key == "d")))
                let navigation = [123, 124, 125, 126].contains(event.keyCode)
                    || (event.keyCode == 53 && flags.isEmpty)
                guard editing || navigation else { return event }
                responder.keyDown(with: event)
                return nil
            }
        }
        #endif

        /// The presentation reports its position before the images and fonts have necessarily painted.
        func slidePainted(_ slide: String) async throws -> Bool {
            guard position?.slide == slide, position?.mode == .present, outgoing == nil else { return false }
            return try await withCheckedThrowingContinuation { continuation in
                guard let view = webView else { continuation.resume(throwing: CancellationError()); return }
                view.callAsyncJavaScript(
                    """
                    const canvas = document.querySelector(".deck-stage .deck-canvas");
                    if (!canvas || canvas.querySelector(".deck-image-pending")) return false;
                    await document.fonts.ready;
                    await Promise.all([...canvas.querySelectorAll("img")].map(image => image.decode()));
                    const stage = canvas.closest(".deck-stage");
                    for (const fragment of canvas.querySelectorAll(".fragment"))
                        stage.dispatchEvent(new KeyboardEvent("keydown", {key: "ArrowRight", bubbles: true}));
                    return true;
                    """, arguments: [:], in: nil, in: .page, completionHandler: { reply in
                        continuation.resume(with: reply.map { $0 as? Bool == true })
                    })
            }
        }

        private func snapshotSlide(in view: WKWebView) async throws -> DeckExport {
            guard var copy = host, var state, let position, state.order.contains(position.slide),
                  let parent = view.superview else { throw DeckRenderError.snapshot }
            state.skipped.removeAll { $0 == position.slide }
            for (path, image) in images { state.images[path]?.data = image.data }
            guard let page = ArtifactWebView.embedding(state, in: copy.page) else { throw DeckRenderError.snapshot }
            copy.page = page
            copy.deckHTMLVersion = state.version
            copy.deckState = state
            copy.deckMode = .present
            copy.deckJump = DeckJump(slide: position.slide)
            copy.deckCapabilities = DeckCapabilities()
            copy.deckHost = nil
            copy.onDeckMessage = nil
            copy.saveDeckEdit = nil
            copy.deckFile = nil
            copy.deckFailure = nil
            let coordinator = copy.makeCoordinator()
            let snapshotView = copy.makeWebView(coordinator, captureKeys: false)
            let ratio: CGFloat = state.size == "4:3" ? 4.0 / 3 : 16.0 / 9
            let width = min(view.bounds.width, view.bounds.height * ratio)
            guard width >= 1 else { throw DeckRenderError.snapshot }
            snapshotView.frame = CGRect(x: view.frame.minX, y: view.frame.minY, width: width, height: width / ratio)
            #if os(macOS)
            parent.addSubview(snapshotView, positioned: .below, relativeTo: view)
            #else
            parent.insertSubview(snapshotView, belowSubview: view)
            #endif
            defer {
                coordinator.dismantle(snapshotView)
                snapshotView.removeFromSuperview()
            }
            coordinator.update(copy, in: snapshotView)

            let deadline = ContinuousClock.now + .seconds(10)
            var painted = false
            while ContinuousClock.now < deadline {
                if try await coordinator.slidePainted(position.slide) {
                    painted = true
                    break
                }
                try await Task.sleep(for: .milliseconds(50))
            }
            guard painted else { throw DeckRenderError.snapshot }
            let configuration = WKSnapshotConfiguration()
            configuration.rect = snapshotView.bounds
            configuration.snapshotWidth = 1920
            let image = try await snapshotView.takeSnapshot(configuration: configuration)
            #if os(macOS)
            let source = image.cgImage(forProposedRect: nil, context: nil, hints: nil)
            #else
            let source = image.cgImage
            #endif
            let height = Int((1920 / ratio).rounded())
            guard let source,
                  let bitmap = CGContext(data: nil, width: 1920, height: height, bitsPerComponent: 8, bytesPerRow: 0,
                                         space: CGColorSpaceCreateDeviceRGB(),
                                         bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)
            else { throw DeckRenderError.snapshot }
            bitmap.draw(source, in: CGRect(x: 0, y: 0, width: 1920, height: CGFloat(height)))
            let bytes = NSMutableData()
            guard let output = bitmap.makeImage(),
                  let destination = CGImageDestinationCreateWithData(bytes, UTType.png.identifier as CFString, 1, nil)
            else { throw DeckRenderError.snapshot }
            CGImageDestinationAddImage(destination, output, nil)
            guard CGImageDestinationFinalize(destination) else { throw DeckRenderError.snapshot }
            return DeckExport(name: DeckExport.filename("\(position.title)-\(position.slide)", extension: "png"),
                              data: bytes as Data, google: false)
        }

        private func printDeck(in view: WKWebView) async throws -> DeckExport {
            renderingDeckPDF = true
            defer { renderingDeckPDF = false }
            do {
                let file = try await renderPDF(in: view)
                _ = try? await view.evaluateJavaScript("window.shaftDeck.printed()")
                return file
            } catch {
                _ = try? await view.evaluateJavaScript("window.shaftDeck.printed()")
                throw error
            }
        }

        /// The page's root zoomed to `size` for print media (`window.shaftPrintZoom`, a constructed sheet after the
        /// page's own, so it wins a tie with one of the page's `!important` rules); nil takes it away. Run in the
        /// app's own content world, where the page's scripts cannot reach the sheet.
        static func printZoom(_ size: Double?) -> String {
            let rule = size.map { "@media print { html { zoom: \($0) !important } }" } ?? ""
            return """
            (() => {
              const sheets = document.adoptedStyleSheets.filter(sheet => sheet !== window.shaftPrintZoom);
              if (\(size == nil ? "true" : "false")) { document.adoptedStyleSheets = sheets; delete window.shaftPrintZoom; return null; }
              const sheet = window.shaftPrintZoom || new CSSStyleSheet();
              sheet.replaceSync('\(rule)');
              window.shaftPrintZoom = sheet;
              document.adoptedStyleSheets = [...sheets, sheet];
              return null;
            })()
            """
        }

        func printArtifact() async throws {
            _ = try await printArtifact(toPDF: false)
        }

        /// The pages Print… would print (a deck: its slides), as a PDF file, with no print panel.
        func artifactPDF() async throws -> DeckExport {
            guard let file = try await printArtifact(toPDF: true) else { throw ArtifactPrintError.failed }
            return file
        }

        private func printArtifact(toPDF: Bool) async throws -> DeckExport? {
            guard !Self.printInProgress, Self.activeExports == 0 else { throw ArtifactPrintError.busy }
            guard let view = webView, let host, view.window != nil,
                  host.deckHost?.printer === self, host.deckHost?.canPrint == true,
                  !view.isLoading, !deckEnabled || ready else { throw ArtifactPrintError.unavailable }
            #if os(macOS)
            guard view.window?.attachedSheet == nil else { throw ArtifactPrintError.unavailable }
            #endif
            Self.printInProgress = true
            if !deckEnabled {
                printingPage = true
                proposalGate.resetTouch()
                updatePlaces(in: view)
            }
            defer {
                Self.printInProgress = false
                if printingPage {
                    printingPage = false
                    if pageNavigation != nil { updatePlaces(in: view) }
                }
            }

            var title = host.page.title
            let data: Data?
            if deckEnabled {
                if let problem = await flushEdits() { throw ArtifactPrintError.unsaved(problem) }
                guard host.deckHost?.printer === self, host.deckHost?.canPrint == true else {
                    throw ArtifactPrintError.unavailable
                }
                data = try await printDeck(in: view).data
                title = state?.title ?? title
            } else {
                _ = try? await view.evaluateJavaScript("window.shaftPrint && window.shaftPrint(); null")
                data = nil
                // A page's text at the Print Text Size, on paper only: a print-media rule the screen never applies.
                _ = try? await view.evaluateJavaScript(Self.printZoom(PrintTextSize.current), in: nil, contentWorld: .defaultClient)
            }
            let zoomed = data == nil
            defer {
                if zoomed { view.evaluateJavaScript(Self.printZoom(nil), in: nil, in: .defaultClient, completionHandler: nil) }
            }
            guard host.deckHost?.printer === self, host.deckHost?.canPrint == true,
                  self.host?.page.slug == host.page.slug,
                  deckEnabled || self.host?.page.version == host.page.version else {
                throw ArtifactPrintError.unavailable
            }
            if toPDF {
                let name = DeckExport.filename(title.isEmpty ? host.page.slug : title, extension: "pdf")
                if let data { return DeckExport(name: name, data: data, google: false) }
                // The page is printed to a file, as Print… with a saving destination does, then read back.
                let file = FileManager.default.temporaryDirectory.appending(path: "shaft-artifact-\(UUID()).pdf")
                defer { try? FileManager.default.removeItem(at: file) }
                try await printContent(in: view, data: nil, title: title, destination: file)
                guard let pdf = try? Data(contentsOf: file), PDFDocument(data: pdf)?.pageCount ?? 0 > 0 else {
                    throw ArtifactPrintError.failed
                }
                return DeckExport(name: name, data: pdf, google: false)
            }
            var destination: URL?
            #if DEBUG
            if let folder = ProcessInfo.processInfo.environment["SHAFT_DEV_SAVE_DIR"] {
                let name = "\(host.page.slug)-print.pdf"
                destination = URL(filePath: folder).appending(path: SavedDocument.name(name, path: name))
            }
            #endif
            try await printContent(in: view, data: data, title: title, destination: destination)
            return nil
        }

        #if os(macOS)
        private func printContent(in view: WKWebView, data: Data?, title: String, destination: URL?) async throws {
            guard let window = view.window, window.attachedSheet == nil,
                  let info = NSPrintInfo.shared.copy() as? NSPrintInfo else { throw ArtifactPrintError.unavailable }
            info.topMargin = 36
            info.bottomMargin = 36
            info.leftMargin = 36
            info.rightMargin = 36
            info.horizontalPagination = .fit
            info.verticalPagination = .automatic
            info.isVerticallyCentered = false
            if let destination {
                info.jobDisposition = .save
                info.dictionary()[NSPrintInfo.AttributeKey.jobSavingURL.rawValue] = destination
            } else {
                info.jobDisposition = .spool
            }
            let operation: NSPrintOperation
            let pdf = data.flatMap { PDFDocument(data: $0) }
            if data != nil {
                info.orientation = .landscape
                guard let printOperation = pdf?.printOperation(for: info, scalingMode: .pageScaleDownToFit,
                                                               autoRotate: true) else { throw ArtifactPrintError.failed }
                operation = printOperation
            } else {
                operation = view.printOperation(with: info)
                operation.view?.frame = CGRect(origin: .zero, size: view.bounds.size)
            }
            operation.jobTitle = title
            operation.showsPrintPanel = destination == nil
            operation.showsProgressPanel = destination == nil
            let completed = await runPrintOperation(operation, for: window)
            withExtendedLifetime(pdf) {}
            if !completed, destination != nil || operation.printInfo.jobDisposition != .cancel {
                throw ArtifactPrintError.failed
            }
        }

        private func runPrintOperation(_ operation: NSPrintOperation, for window: NSWindow) async -> Bool {
            await withCheckedContinuation { continuation in
                let delegate = DeckPrintDelegate(continuation)
                operation.runModal(for: window, delegate: delegate,
                                   didRun: #selector(DeckPrintDelegate.finished(_:success:context:)),
                                   contextInfo: Unmanaged.passRetained(delegate).toOpaque())
            }
        }
        #else
        private func printContent(in view: WKWebView, data: Data?, title: String, destination: URL?) async throws {
            let formatter = data == nil ? view.viewPrintFormatter() : nil
            formatter?.perPageContentInsets = UIEdgeInsets(top: 36, left: 36, bottom: 36, right: 36)
            if let destination {
                let pdf: Data
                if let data { pdf = data }
                else if let formatter {
                    pdf = try renderPDF(formatter, size: CGSize(width: 595.28, height: 841.89))
                } else { throw ArtifactPrintError.failed }
                try pdf.write(to: destination, options: .atomic)
                return
            }
            guard view.window != nil, UIPrintInteractionController.isPrintingAvailable else {
                throw ArtifactPrintError.unavailable
            }
            let controller = UIPrintInteractionController.shared
            let info = UIPrintInfo(dictionary: nil)
            info.outputType = .general
            info.jobName = title
            info.orientation = data == nil ? .portrait : .landscape
            controller.printInfo = info
            if let data { controller.printingItem = data }
            else { controller.printFormatter = formatter }
            defer {
                controller.printingItem = nil
                controller.printFormatter = nil
            }
            let (results, result) = AsyncStream<Result<Void, Error>>.makeStream(bufferingPolicy: .bufferingOldest(1))
            defer { result.finish() }
            let completion: UIPrintInteractionController.CompletionHandler = { _, _, error in
                result.yield(error.map { .failure($0) } ?? .success(()))
                result.finish()
            }
            let presented: Bool
            if view.traitCollection.userInterfaceIdiom == .pad {
                let anchor = CGRect(x: view.bounds.maxX - 1, y: view.bounds.minY, width: 1, height: 1)
                presented = controller.present(from: anchor, in: view, animated: true, completionHandler: completion)
            } else {
                presented = controller.present(animated: true, completionHandler: completion)
            }
            guard presented else { throw ArtifactPrintError.failed }
            var iterator = results.makeAsyncIterator()
            guard let outcome = await iterator.next() else { throw CancellationError() }
            try outcome.get()
        }

        private func renderPDF(_ formatter: UIPrintFormatter, size: CGSize, expectedPages: Int? = nil) throws -> Data {
            let rect = CGRect(origin: .zero, size: size)
            let renderer = UIPrintPageRenderer()
            renderer.setValue(NSValue(cgRect: rect), forKey: "paperRect")
            renderer.setValue(NSValue(cgRect: rect), forKey: "printableRect")
            renderer.addPrintFormatter(formatter, startingAtPageAt: 0)
            let pages = renderer.numberOfPages
            guard pages > 0, expectedPages == nil || pages == expectedPages else { throw ArtifactPrintError.failed }
            let bytes = NSMutableData()
            UIGraphicsBeginPDFContextToData(bytes, rect, nil)
            renderer.prepare(forDrawingPages: NSRange(location: 0, length: pages))
            for page in 0..<pages {
                UIGraphicsBeginPDFPageWithInfo(rect, nil)
                renderer.drawPage(at: page, in: rect)
            }
            UIGraphicsEndPDFContext()
            return bytes as Data
        }
        #endif

        private func renderPDF(in view: WKWebView) async throws -> DeckExport {
            guard let state else { throw DeckRenderError.pdf }
            let size = CGSize(width: state.size == "4:3" ? 720 : 960, height: 540)
            // The runtime builds the print layout outside the visible viewport. Reload it if it captured placeholders.
            await imageTask?.value
            await outgoing?.value
            let count = try await view.callAsyncJavaScript(
                """
                const layout = document.querySelector(".deck-print");
                if (layout.querySelector(".deck-image-pending")) {
                    window.shaftDeck.printed();
                }
                if (!layout.childElementCount) window.dispatchEvent(new Event("beforeprint"));
                if (layout.querySelector(".deck-image-pending")) return -1;
                await document.fonts.ready;
                await Promise.all([...layout.querySelectorAll("img")].map(image => image.decode()));
                const sheet = new CSSStyleSheet();
                sheet.replaceSync(`@page {size: ${width}pt 540pt; margin: 0}
                    @media print {html, body {margin: 0; padding: 0} .deck-print > .deck-canvas {zoom: 0.6666666666666666}}`);
                document.adoptedStyleSheets = [...document.adoptedStyleSheets.filter(s => s !== window.shaftNativePrint), sheet];
                window.shaftNativePrint = sheet;
                return layout.childElementCount;
                """, arguments: ["width": size.width], in: nil, contentWorld: .page
            ) as? Int ?? 0
            if count == -1 { throw DeckRenderError.images }
            guard count > 0 else { throw DeckRenderError.pdf }
            let data: Data
            #if os(macOS)
            guard let window = view.window else { throw DeckRenderError.pdf }
            let file = FileManager.default.temporaryDirectory.appending(path: "shaft-deck-\(UUID()).pdf")
            defer { try? FileManager.default.removeItem(at: file) }
            let info = NSPrintInfo()
            info.orientation = .landscape
            info.paperSize = size
            info.topMargin = 0
            info.bottomMargin = 0
            info.leftMargin = 0
            info.rightMargin = 0
            info.isHorizontallyCentered = false
            info.isVerticallyCentered = false
            info.jobDisposition = .save
            info.dictionary()[NSPrintInfo.AttributeKey.jobSavingURL.rawValue] = file
            let operation = view.printOperation(with: info)
            operation.showsPrintPanel = false
            operation.showsProgressPanel = false
            operation.view?.frame = CGRect(origin: .zero, size: size)
            let completed = await runPrintOperation(operation, for: window)
            guard completed else { throw DeckRenderError.pdf }
            data = try Data(contentsOf: file)
            #else
            let formatter = view.viewPrintFormatter()
            formatter.perPageContentInsets = .zero
            do {
                data = try renderPDF(formatter, size: size, expectedPages: count)
            } catch {
                throw DeckRenderError.pdf
            }
            #endif
            guard let pdf = PDFDocument(data: data), pdf.pageCount == count,
                  (0..<count).allSatisfy({ pdf.page(at: $0)?.bounds(for: .mediaBox).size == size })
            else { throw DeckRenderError.pdf }
            return DeckExport(name: DeckExport.filename(state.title, extension: "pdf"),
                              data: data, google: false)
        }

        private var commandedSlide: String?

        private func enqueue(_ type: String, _ fields: [String: Any], jump: DeckJump? = nil,
                             didSend: (() -> Void)? = nil, in view: WKWebView) {
            var body = fields
            body["shaft"] = "deck"
            body["type"] = type
            if !ready, ["state", "threads", "mode", "go", "can"].contains(type) {
                messages.removeAll { $0.body["type"] as? String == type }
            }
            messages.append(Outgoing(body: body, jump: jump, didSend: didSend))
            flush(in: view)
        }

        private func flush(in view: WKWebView) {
            guard ready, outgoing == nil else { return }
            outgoing = Task { [weak self, weak view] in
                guard let self else { return }
                defer { outgoing = nil }
                while !Task.isCancelled, !messages.isEmpty {
                    let message = messages.removeFirst()
                    commandedSlide = message.jump?.slide
                    // A suspended WebKit reply must not keep an off-screen thumbnail alive.
                    await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
                        guard let view else { continuation.resume(); return }
                        view.callAsyncJavaScript(
                            "window.shaftDeck.receive(message)", arguments: ["message": message.body],
                            in: nil, in: .page, completionHandler: { _ in continuation.resume() })
                    }
                    message.didSend?()
                    commandedSlide = nil
                }
            }
        }

        private func loadImages(_ paths: [String], in view: WKWebView) {
            guard let fetchDeckImage, let state else { return }
            for path in paths {
                guard let sha = state.images[path]?.sha else { continue }
                let request = ImageRequest(path: path, sha: sha)
                if requestedImages.insert(request).inserted { pendingImages.append(request) }
            }
            guard imageTask == nil, !pendingImages.isEmpty else { return }
            imageTask = Task { [weak self, weak view] in
                guard let self, let view else { return }
                defer { imageTask = nil }
                while !Task.isCancelled, !pendingImages.isEmpty {
                    let request = pendingImages.removeFirst()
                    guard self.state?.images[request.path]?.sha == request.sha else { continue }
                    let result = try? await fetchDeckImage(request.path)
                    guard !Task.isCancelled, self.state?.images[request.path]?.sha == request.sha else { continue }
                    guard let image = result, image.path == request.path, image.sha == request.sha,
                          image.data.hasPrefix("data:image/") else {
                        requestedImages.remove(request)
                        enqueue("image", ["path": request.path, "failed": true], in: view)
                        continue
                    }
                    images[request.path] = image
                    enqueue("image", ["path": image.path, "sha": image.sha, "data": image.data], in: view)
                }
            }
        }

        func flushEdits() async -> String? {
            guard let view = webView, ready, !discarded else { return nil }
            if let flushingEdits { return await flushingEdits.value }
            let task = Task { () -> String? in
                defer { flushingEdits = nil }
                let deadline = ContinuousClock.now + .seconds(3)
                var delivered = false
                enqueue("flush", [:], didSend: { delivered = true }, in: view)
                while ContinuousClock.now < deadline {
                    if delivered, !dirty, editTask == nil { return nil }
                    do { try await Task.sleep(for: .milliseconds(25)) }
                    catch { break }
                }
                guard dirty || editTask != nil else { return nil }
                return saveRefusal ?? String(localized: "Your changes have not been saved.", table: "Deck")
            }
            flushingEdits = task
            return await task.value
        }

        func discardEdits() { discarded = true }

        func dismantle(_ view: WKWebView) {
            closeProposalDocument()
            #if os(macOS)
            if let keyMonitor { NSEvent.removeMonitor(keyMonitor) }
            #endif
            if host?.deckHost?.bridge === self { host?.deckHost?.bridge = nil }
            if host?.deckHost?.printer === self { host?.deckHost?.printer = nil }
            places?.detach(from: view)
            places = nil
            pageNavigation = nil
            if deckEnabled, ready, !discarded {
                Task {
                    _ = await flushEdits()
                    tearDown(view)
                }
            } else {
                tearDown(view)
            }
        }

        private func tearDown(_ view: WKWebView) {
            editTask?.cancel()
            exportTask?.cancel()
            outgoing?.cancel()
            imageTask?.cancel()
            // A download still writing when the view goes: cancelled, its folder removed (its delegate is weak).
            for (download, file) in downloads.values {
                download.cancel(nil)
                try? FileManager.default.removeItem(at: file.deletingLastPathComponent())
            }
            downloads = [:]
            view.configuration.userContentController.removeScriptMessageHandler(forName: ArtifactWebView.selectionHandler)
            view.configuration.userContentController.removeScriptMessageHandler(forName: ArtifactWebView.deckHandler)
            view.configuration.userContentController.removeScriptMessageHandler(forName: ArtifactWebView.stateHandler,
                                                                                contentWorld: .page)
            view.configuration.userContentController.removeScriptMessageHandler(forName: ArtifactWebView.proposeHandler,
                                                                                contentWorld: .page)
            view.configuration.userContentController.removeScriptMessageHandler(forName: ArtifactWebView.touchHandler,
                                                                                contentWorld: ArtifactWebView.touchWorld)
            stateStore = nil
        }

        func webView(_ webView: WKWebView, didCommit navigation: WKNavigation!) {
            proposalDocumentReady = navigation != nil && navigation === pageNavigation
        }

        func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
            closeProposalDocument()
        }

        func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
            finishedLoad = true
            guard let navigation, navigation === pageNavigation else { return }
            placesLoaded = true
            updatePlaces(in: webView)
        }

        func webView(_ webView: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) {
            closeProposalDocument()
            guard let navigation, navigation === pageNavigation else { return }
            placesLoaded = false
            updatePlaces(in: webView)
        }

        private func updatePlaces(in view: WKWebView) {
            guard !printingPage, let host, host.page.kind == "page", let context = host.places else {
                places?.detach(from: view)
                places = nil
                return
            }
            if places !== context.bridge { places?.detach(from: view) }
            places = context.bridge
            context.bridge.update(host.page, store: context.store, in: view, loaded: placesLoaded)
        }

        func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
            loadFailure = error
        }

        func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
            loadFailure = error
        }

        func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                     decisionHandler: @escaping @MainActor (WKNavigationActionPolicy) -> Void) {
            let url = action.request.url
            if awaitingInitialLoad, action.navigationType == .other, action.targetFrame?.isMainFrame == true,
               url?.absoluteString == "about:blank" {
                awaitingInitialLoad = false
                decisionHandler(.allow)
                return
            }
            // A download link of the page's own bytes (data: or blob:, never the network) becomes a file to save.
            if action.shouldPerformDownload, host?.onDownload != nil, url?.scheme == "data" || url?.scheme == "blob" {
                decisionHandler(.download)
                return
            }
            decisionHandler(.cancel)
            if !deckEnabled, action.navigationType == .linkActivated, action.targetFrame?.isMainFrame != false, let url,
               url.scheme == "https" || url.scheme == "http" {
                openLink(url)
            }
        }

        func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
            download.delegate = self
        }

        func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) {
            download.delegate = self
        }

        /// Where each download is written before its bytes go to the save step: one fresh folder per file.
        private var downloads: [ObjectIdentifier: (download: WKDownload, file: URL)] = [:]

        func download(_ download: WKDownload, decideDestinationUsing response: URLResponse,
                      suggestedFilename: String) async -> URL? {
            let folder = FileManager.default.temporaryDirectory.appending(path: "shaft-artifact-download-\(UUID().uuidString)")
            do { try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true) } catch {
                host?.deckFailure?(String(localized: "Could not save the download: \(error.localizedDescription)", table: "Deck"))
                return nil
            }
            let name = ArtifactWebView.downloadName(suggestedFilename)
            let file = folder.appending(path: name)
            downloads[ObjectIdentifier(download)] = (download, file)
            return file
        }

        func downloadDidFinish(_ download: WKDownload) {
            guard let file = downloads.removeValue(forKey: ObjectIdentifier(download))?.file else { return }
            defer { try? FileManager.default.removeItem(at: file.deletingLastPathComponent()) }
            guard let data = try? Data(contentsOf: file) else {
                host?.deckFailure?(String(localized: "Could not read the downloaded file.", table: "Deck"))
                return
            }
            host?.onDownload?(data, file.lastPathComponent)
        }

        func download(_ download: WKDownload, didFailWithError error: any Error, resumeData: Data?) {
            if let file = downloads.removeValue(forKey: ObjectIdentifier(download))?.file {
                try? FileManager.default.removeItem(at: file.deletingLastPathComponent())
            }
            host?.deckFailure?(String(localized: "The download failed: \(error.localizedDescription)", table: "Deck"))
        }

        func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                     for navigationAction: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
            nil
        }
    }
}

enum ArtifactPrintError: LocalizedError {
    case unavailable, busy, failed, unsaved(String)

    var errorDescription: String? {
        switch self {
        case .unavailable: String(localized: "This artifact is not ready to print.", table: "Deck")
        case .busy: String(localized: "Wait for the current print or export to finish.", table: "Deck")
        case .failed: String(localized: "The print operation failed.", table: "Deck")
        case .unsaved(let problem): problem
        }
    }
}

private enum DeckRenderError: LocalizedError {
    case snapshot, pdf, images

    var errorDescription: String? {
        switch self {
        case .snapshot: String(localized: "Could not capture this slide.", table: "Deck")
        case .pdf: String(localized: "Could not print the slides to PDF.", table: "Deck")
        case .images: String(localized: "Some deck images are still loading. Try the export again.", table: "Deck")
        }
    }
}

#if os(macOS)
/// AppKit calls `finished` on the print operation's own thread: on the main actor it stopped the app (2026-12-10).
private final class DeckPrintDelegate: NSObject, Sendable {
    private let continuation: CheckedContinuation<Bool, Never>

    init(_ continuation: CheckedContinuation<Bool, Never>) { self.continuation = continuation }

    @objc nonisolated func finished(_ operation: NSPrintOperation, success: Bool, context: UnsafeMutableRawPointer?) {
        guard let context else { return }
        let retained = Unmanaged<DeckPrintDelegate>.fromOpaque(context).takeRetainedValue()
        retained.continuation.resume(returning: success)
    }
}
#else
@MainActor
private final class DeckKeyboardWebView: WKWebView {
    override var keyCommands: [UIKeyCommand]? {
        let keys: [(String, UIKeyModifierFlags)] = [
            ("z", .command), ("z", [.command, .shift]), ("b", .command), ("d", .command),
            (UIKeyCommand.inputEscape, []),
        ]
        let commands = keys.map { key, flags in
            let command = UIKeyCommand(input: key, modifierFlags: flags, action: #selector(sendDeckKey(_:)))
            command.wantsPriorityOverSystemBehavior = true
            return command
        }
        return commands + (super.keyCommands ?? [])
    }

    @objc private func sendDeckKey(_ command: UIKeyCommand) {
        guard let input = command.input else { return }
        callAsyncJavaScript(
            """
            const target = document.activeElement || document.body;
            const event = new KeyboardEvent("keydown", {key, metaKey, shiftKey, bubbles: true, cancelable: true});
            if (target.dispatchEvent(event) && metaKey && key === "z" &&
                (target.isContentEditable || target.matches("input, textarea"))) {
                document.execCommand(shiftKey ? "redo" : "undo");
            }
            """, arguments: ["key": input == UIKeyCommand.inputEscape ? "Escape" : input,
                             "metaKey": command.modifierFlags.contains(.command),
                             "shiftKey": command.modifierFlags.contains(.shift)],
            in: nil, in: .page, completionHandler: nil
        )
    }
}
#endif

/// The content controller holds its handlers strongly: this keeps it from holding the coordinator (and the view).
private final class WeakHandler: NSObject, WKScriptMessageHandler {
    weak var target: WKScriptMessageHandler?

    init(_ target: WKScriptMessageHandler) { self.target = target }

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        target?.userContentController(controller, didReceive: message)
    }
}

private final class WeakReplyHandler: NSObject, WKScriptMessageHandlerWithReply {
    weak var target: WKScriptMessageHandlerWithReply?

    init(_ target: WKScriptMessageHandlerWithReply) { self.target = target }

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage,
                               replyHandler: @escaping @MainActor (Any?, String?) -> Void) {
        guard let target else {
            replyHandler(nil, "Artifact page closed.")
            return
        }
        target.userContentController(controller, didReceive: message, replyHandler: replyHandler)
    }
}

#if os(macOS)
extension ArtifactWebView: NSViewRepresentable {
    func makeNSView(context: Context) -> WKWebView { makeWebView(context.coordinator) }

    func updateNSView(_ view: WKWebView, context: Context) {
        context.coordinator.update(self, in: view)
    }

    static func dismantleNSView(_ view: WKWebView, coordinator: Coordinator) {
        coordinator.dismantle(view)
    }
}
#else
extension ArtifactWebView: UIViewRepresentable {
    func makeUIView(context: Context) -> WKWebView { makeWebView(context.coordinator) }

    func updateUIView(_ view: WKWebView, context: Context) {
        context.coordinator.update(self, in: view)
    }

    static func dismantleUIView(_ view: WKWebView, coordinator: Coordinator) {
        coordinator.dismantle(view)
    }
}
#endif
