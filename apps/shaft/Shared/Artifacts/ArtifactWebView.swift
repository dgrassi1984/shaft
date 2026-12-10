import SHAFTKit
import SwiftUI
import WebKit

#if os(macOS)
import AppKit
#else
import UIKit
#endif

@MainActor
struct ArtifactWebView {
    let page: ArtifactPage
    let rules: WKContentRuleList
    /// The operator confirms links reported by the artifact before the app opens them.
    let openLink: (URL) -> Void
    /// The supervisor's selection script reports the selected text and its context for an HTML page.
    var onSelection: ((CommentAnchor?) -> Void)? = nil

    var deckState: DeckState? = nil
    var deckHTMLVersion: String? = nil
    var deckMode: DeckMode = .edit
    var deckModeRevision: UUID? = nil
    var deckJump: DeckJump? = nil
    var onDeckMessage: ((DeckMessage) -> Void)? = nil
    var fetchDeckImage: ((String) async throws -> DeckImage)? = nil

    static func compileRules() async throws -> WKContentRuleList? {
        try await WKContentRuleListStore.default().compileContentRuleList(
            forIdentifier: "shaft-artifact-block-loads",
            encodedContentRuleList: #"[{"trigger":{"url-filter":".*"},"action":{"type":"block"}}]"#
        )
    }

    func makeCoordinator() -> Coordinator { Coordinator(openLink: openLink, onSelection: onSelection) }

    static let selectionHandler = "shaftSelection"
    static let deckHandler = "shaftDeck"

    private func makeWebView(_ coordinator: Coordinator) -> WKWebView {
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .nonPersistent()
        configuration.preferences.javaScriptCanOpenWindowsAutomatically = false
        configuration.defaultWebpagePreferences.allowsContentJavaScript = true
        configuration.userContentController.add(rules)
        if page.kind == "deck" {
            configuration.userContentController.add(WeakHandler(coordinator), name: Self.deckHandler)
        } else if onSelection != nil {
            configuration.userContentController.add(WeakHandler(coordinator), name: Self.selectionHandler)
        }
        let view = WKWebView(frame: .zero, configuration: configuration)
        view.navigationDelegate = coordinator
        view.uiDelegate = coordinator
        view.allowsLinkPreview = false
        view.underPageBackgroundColor = .clear
        #if os(iOS)
        view.isOpaque = false
        view.backgroundColor = .clear
        #endif
        return view
    }

    @MainActor
    final class Coordinator: NSObject, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler {
        private var loadedPageKey: String?
        private var awaitingInitialLoad = false
        private let openLink: (URL) -> Void
        var onSelection: ((CommentAnchor?) -> Void)?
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
        private var fetchDeckImage: ((String) async throws -> DeckImage)?

        private struct Outgoing {
            let body: [String: Any]
            var jump: DeckJump? = nil
        }

        init(openLink: @escaping (URL) -> Void, onSelection: ((CommentAnchor?) -> Void)?) {
            self.openLink = openLink
            self.onSelection = onSelection
        }

        /// The page's selection report: `{shaft: "selection", exact, prefix, suffix}`, checked for shape and size.
        func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
            guard message.frameInfo.isMainFrame else { return }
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
            onSelection?(text.isEmpty ? nil : CommentAnchor(exact: text, prefix: prefix, suffix: suffix, start: 0))
        }

        fileprivate func update(_ host: ArtifactWebView, in view: WKWebView) {
            let page = host.page
            onSelection = host.onSelection
            onDeckMessage = host.onDeckMessage
            fetchDeckImage = host.fetchDeckImage
            deckEnabled = page.kind == "deck"
            let key = deckEnabled ? page.slug : "\(page.slug)\n\(page.version)"
            if loadedPageKey != key {
                loadedPageKey = key
                // The first state is already in the document. Later states stay in this web view.
                if host.deckState?.version == host.deckHTMLVersion { state = host.deckState }
                awaitingInitialLoad = true
                view.loadHTMLString(page.html, baseURL: nil)
            }
            guard deckEnabled else { return }
            if state != host.deckState, let updated = host.deckState,
               let data = try? JSONEncoder().encode(updated),
               let json = try? JSONSerialization.jsonObject(with: data) {
                state = updated
                requestedImages = requestedImages.filter { updated.images[$0.path]?.sha == $0.sha }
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
                let order = ["state", "threads", "mode", "go"]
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
                // A go sent by the host reports a view too. It must not move the other window back.
                let commanded = commandedSlide != nil || messages.contains { $0.jump != nil }
                onDeckMessage?(.view(position, commanded: commanded))
            default:
                onDeckMessage?(message)
            }
        }

        private var commandedSlide: String?

        private func enqueue(_ type: String, _ fields: [String: Any], jump: DeckJump? = nil, in view: WKWebView) {
            var body = fields
            body["shaft"] = "deck"
            body["type"] = type
            if !ready, ["state", "threads", "mode", "go"].contains(type) {
                messages.removeAll { $0.body["type"] as? String == type }
            }
            messages.append(Outgoing(body: body, jump: jump))
            flush(in: view)
        }

        private func flush(in view: WKWebView) {
            guard ready, outgoing == nil else { return }
            outgoing = Task { [weak self, weak view] in
                guard let self, let view else { return }
                defer { outgoing = nil }
                while !Task.isCancelled, !messages.isEmpty {
                    let message = messages.removeFirst()
                    commandedSlide = message.jump?.slide
                    _ = try? await view.callAsyncJavaScript(
                        "window.shaftDeck.receive(message)", arguments: ["message": message.body],
                        in: nil, contentWorld: .page
                    )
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
                    guard self.state?.images[request.path]?.sha == request.sha,
                          let image = try? await fetchDeckImage(request.path), !Task.isCancelled,
                          image.path == request.path, image.sha == request.sha,
                          self.state?.images[request.path]?.sha == request.sha,
                          image.data.hasPrefix("data:image/") else { continue }
                    enqueue("image", ["path": image.path, "sha": image.sha, "data": image.data], in: view)
                }
            }
        }

        func dismantle(_ view: WKWebView) {
            outgoing?.cancel()
            imageTask?.cancel()
            view.configuration.userContentController.removeScriptMessageHandler(forName: ArtifactWebView.selectionHandler)
            view.configuration.userContentController.removeScriptMessageHandler(forName: ArtifactWebView.deckHandler)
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
            decisionHandler(.cancel)
            if !deckEnabled, action.navigationType == .linkActivated, action.targetFrame?.isMainFrame != false, let url,
               url.scheme == "https" || url.scheme == "http" {
                openLink(url)
            }
        }

        func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                     for navigationAction: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
            nil
        }
    }
}

/// The content controller holds its handlers strongly: this keeps it from holding the coordinator (and the view).
private final class WeakHandler: NSObject, WKScriptMessageHandler {
    weak var target: WKScriptMessageHandler?

    init(_ target: WKScriptMessageHandler) { self.target = target }

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        target?.userContentController(controller, didReceive: message)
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
