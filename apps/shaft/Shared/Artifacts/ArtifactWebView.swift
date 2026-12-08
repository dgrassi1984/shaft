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
    /// A link the page asked to follow (http or https): the operator confirms it before it opens in the browser. A
    /// script can make a navigation look like a click, so it never leaves on the page's word alone.
    let openLink: (URL) -> Void
    /// What the operator selected in the page, as the supervisor's script in it reports it (artifacts.SELECTION_JS):
    /// nil when nothing is selected. Only this one handler is added, and only when asked for; it takes three strings
    /// within a comment anchor's limits and nothing else, and the page gets nothing back.
    var onSelection: ((CommentAnchor?) -> Void)? = nil

    static func compileRules() async throws -> WKContentRuleList? {
        try await WKContentRuleListStore.default().compileContentRuleList(
            forIdentifier: "shaft-artifact-block-loads",
            encodedContentRuleList: #"[{"trigger":{"url-filter":".*"},"action":{"type":"block"}}]"#
        )
    }

    func makeCoordinator() -> Coordinator { Coordinator(openLink: openLink, onSelection: onSelection) }

    static let selectionHandler = "shaftSelection"

    private func makeWebView(_ coordinator: Coordinator) -> WKWebView {
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .nonPersistent()
        configuration.preferences.javaScriptCanOpenWindowsAutomatically = false
        configuration.defaultWebpagePreferences.allowsContentJavaScript = true
        configuration.userContentController.add(rules)
        if onSelection != nil {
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

    final class Coordinator: NSObject, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler {
        private var loadedPageKey: String?
        private var awaitingInitialLoad = false
        private let openLink: (URL) -> Void
        var onSelection: ((CommentAnchor?) -> Void)?

        init(openLink: @escaping (URL) -> Void, onSelection: ((CommentAnchor?) -> Void)?) {
            self.openLink = openLink
            self.onSelection = onSelection
        }

        /// The page's selection report: `{shaft: "selection", exact, prefix, suffix}`, checked for shape and size.
        func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
            guard message.name == ArtifactWebView.selectionHandler, let body = message.body as? [String: Any],
                  body["shaft"] as? String == "selection", let exact = body["exact"] as? String,
                  let prefix = body["prefix"] as? String, let suffix = body["suffix"] as? String,
                  // code points, as the server counts an anchor (a grapheme count let combining marks through)
                  exact.unicodeScalars.count <= 2000, prefix.unicodeScalars.count <= 32,
                  suffix.unicodeScalars.count <= 32 else { return }
            let text = exact.trimmingCharacters(in: .whitespacesAndNewlines)
            onSelection?(text.isEmpty ? nil : CommentAnchor(exact: text, prefix: prefix, suffix: suffix, start: 0))
        }

        func load(_ page: ArtifactPage, in view: WKWebView) {
            let pageKey = "\(page.slug)\n\(page.version)"
            guard loadedPageKey != pageKey else { return }
            loadedPageKey = pageKey
            awaitingInitialLoad = true
            view.loadHTMLString(page.html, baseURL: nil)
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
            if action.navigationType == .linkActivated, action.targetFrame?.isMainFrame != false, let url,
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
        context.coordinator.onSelection = onSelection
        context.coordinator.load(page, in: view)
    }

    static func dismantleNSView(_ view: WKWebView, coordinator: Coordinator) {
        view.configuration.userContentController.removeScriptMessageHandler(forName: selectionHandler)
    }
}
#else
extension ArtifactWebView: UIViewRepresentable {
    func makeUIView(context: Context) -> WKWebView { makeWebView(context.coordinator) }

    func updateUIView(_ view: WKWebView, context: Context) {
        context.coordinator.onSelection = onSelection
        context.coordinator.load(page, in: view)
    }

    static func dismantleUIView(_ view: WKWebView, coordinator: Coordinator) {
        view.configuration.userContentController.removeScriptMessageHandler(forName: selectionHandler)
    }
}
#endif
