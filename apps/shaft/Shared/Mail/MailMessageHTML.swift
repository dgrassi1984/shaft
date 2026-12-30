import SwiftUI
import WebKit
#if os(macOS)
import AppKit
#else
import UIKit
#endif

struct MailMessageHTML: View {
    let html: String
    let styled: Bool
    let showImages: Bool
    let onLink: (URL) -> Void

    @Environment(\.colorScheme) private var colorScheme
    @ScaledMetric(relativeTo: .body) private var textSize = 17.0
    @State private var height: CGFloat = 44
    @State private var scrolls = false

    /// A longer email scrolls inside its own view: a page can ask for any height.
    static let maxHeight: CGFloat = 12_000

    var body: some View {
        MailWebView(document: document, scrolls: scrolls, onHeight: {
            height = min($0, Self.maxHeight)
            scrolls = $0 > Self.maxHeight
        }, onLink: onLink)
            .frame(height: height)
            .frame(maxWidth: .infinity)
            .background(styled ? .white : Color.elevated)
            .accessibilityLabel(Text("Email body", tableName: "MailPreview"))
    }

    private var document: String {
        let color = styled ? "#202128" : Color.textPrimary.mailCSS(in: colorScheme)
        let background = styled ? "#fff" : Color.elevated.mailCSS(in: colorScheme)
        let accent = styled ? "#1656aa" : Color.brand.mailCSS(in: colorScheme)
        return """
        <!doctype html>
        <html><head><meta charset="utf-8">
        <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:\(showImages ? " https:; upgrade-insecure-requests" : "")">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <meta name="referrer" content="no-referrer">
        <style>
        html, body { margin: 0; padding: 0; background: \(background); -webkit-text-size-adjust: 100%; }
        body { color: \(color); font: \(textSize)px -apple-system, system-ui, sans-serif; overflow-wrap: anywhere; }
        a { color: \(accent); }
        #shaft-mail { display: flow-root; box-sizing: border-box; padding: 8px; }
        </style></head>
        <body><div id="shaft-mail">\(html)</div></body></html>
        """
    }
}

private extension Color {
    func mailCSS(in scheme: ColorScheme) -> String {
        var environment = EnvironmentValues()
        environment.colorScheme = scheme
        let color = resolve(in: environment)
        return "rgb(\(color.red * 100)% \(color.green * 100)% \(color.blue * 100)%)"
    }
}

@MainActor
private struct MailWebView {
    let document: String
    let scrolls: Bool
    let onHeight: (CGFloat) -> Void
    let onLink: (URL) -> Void

    private static let world = WKContentWorld.world(name: "SHAFT.MailLayout")
    private static let heightHandler = "mailHeight"

    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeWebView(_ coordinator: Coordinator) -> WKWebView {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        config.defaultWebpagePreferences.allowsContentJavaScript = false
        config.preferences.javaScriptCanOpenWindowsAutomatically = false
        #if os(iOS)
        config.dataDetectorTypes = []
        #endif
        config.userContentController.addUserScript(WKUserScript(
            source: Self.measure, injectionTime: .atDocumentEnd, forMainFrameOnly: true, in: Self.world))
        config.userContentController.add(coordinator, contentWorld: Self.world, name: Self.heightHandler)
        #if os(macOS)
        let view = MailWheelWebView(frame: .zero, configuration: config)
        #else
        let view = WKWebView(frame: .zero, configuration: config)
        view.isOpaque = false
        view.backgroundColor = .clear
        view.scrollView.isScrollEnabled = false
        #endif
        view.underPageBackgroundColor = .clear
        view.allowsLinkPreview = false
        view.navigationDelegate = coordinator
        view.uiDelegate = coordinator
        return view
    }

    /// The view takes its height from the page, so the page is measured only when something of its own changed: its
    /// load, an image, the quoted history opened, another width. Never because the view grew: an email sized from the
    /// view (100vh, height: 100%) would grow it again, without end.
    private static let measure = """
    const content = document.getElementById('shaft-mail');
    let lastHeight = 0;
    let lastWidth = 0;
    function fit() {
        const width = document.documentElement.clientWidth;
        if (width <= 0) return;
        lastWidth = width;
        content.style.zoom = '1';
        const scale = Math.max(0.4, Math.min(1, width / Math.max(1, content.scrollWidth)));
        content.style.zoom = String(scale);
        const height = Math.ceil(Math.max(content.getBoundingClientRect().height, content.scrollHeight * scale));
        if (height > 0 && height !== lastHeight) {
            lastHeight = height;
            window.webkit.messageHandlers.mailHeight.postMessage(height);
        }
    }
    window.addEventListener('resize', () => {
        if (document.documentElement.clientWidth !== lastWidth) fit();
    });
    window.addEventListener('load', fit);
    document.addEventListener('toggle', fit, true);
    document.addEventListener('load', fit, true);
    document.addEventListener('error', fit, true);
    document.addEventListener('contextmenu', event => event.preventDefault(), true);
    document.addEventListener('dragstart', event => event.preventDefault(), true);
    fit();
    """

    final class Coordinator: NSObject, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler {
        private var document: String?
        private var initialLoad = false
        private var onHeight: ((CGFloat) -> Void)?
        private var onLink: ((URL) -> Void)?

        func update(_ host: MailWebView, in view: WKWebView) {
            onHeight = host.onHeight
            onLink = host.onLink
            #if os(iOS)
            view.scrollView.isScrollEnabled = host.scrolls
            #else
            (view as? MailWheelWebView)?.scrolls = host.scrolls
            #endif
            guard document != host.document else { return }
            document = host.document
            initialLoad = true
            view.loadHTMLString(host.document, baseURL: nil)
        }

        func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
            guard message.frameInfo.isMainFrame, message.name == MailWebView.heightHandler,
                  let height = message.body as? Double, height.isFinite, height > 0 else { return }
            onHeight?(CGFloat(height))
        }

        func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction) async -> WKNavigationActionPolicy {
            if initialLoad, action.navigationType == .other, action.targetFrame?.isMainFrame == true,
               action.request.url?.absoluteString == "about:blank" {
                initialLoad = false
                return .allow
            }
            if action.navigationType == .linkActivated, let url = action.request.url, MailExternalLink.allows(url) {
                onLink?(url)
            }
            return .cancel
        }

        func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                     for navigationAction: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
            nil
        }

        #if os(iOS)
        func webView(_ webView: WKWebView,
                     contextMenuConfigurationForElement elementInfo: WKContextMenuElementInfo) async -> UIContextMenuConfiguration? {
            nil
        }
        #endif
    }
}

#if os(macOS)
private final class MailWheelWebView: WKWebView {
    /// Whether the email is longer than its view: then the wheel is its own.
    var scrolls = false

    override func scrollWheel(with event: NSEvent) {
        if scrolls { super.scrollWheel(with: event) } else { nextResponder?.scrollWheel(with: event) }
    }

    override func menu(for event: NSEvent) -> NSMenu? { nil }
}

extension MailWebView: NSViewRepresentable {
    func makeNSView(context: Context) -> WKWebView { makeWebView(context.coordinator) }
    func updateNSView(_ view: WKWebView, context: Context) { context.coordinator.update(self, in: view) }
}
#else
extension MailWebView: UIViewRepresentable {
    func makeUIView(context: Context) -> WKWebView { makeWebView(context.coordinator) }
    func updateUIView(_ view: WKWebView, context: Context) { context.coordinator.update(self, in: view) }
}
#endif
