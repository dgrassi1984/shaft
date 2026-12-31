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
    @State private var wide = false

    /// A longer email scrolls inside its own view: a page can ask for any height.
    static let maxHeight: CGFloat = 12_000

    var body: some View {
        MailWebView(document: document, scrolls: scrolls, wide: wide, onSize: {
            height = min($0, Self.maxHeight)
            scrolls = $0 > Self.maxHeight
            wide = $1
        }, onLink: onLink)
            .frame(height: height)
            .frame(maxWidth: .infinity)
            .background(styled ? .white : Color.elevated)
            .accessibilityLabel(Text("Email body", tableName: "MailPreview"))
    }

    // On the elements themselves and important: no style sheet of the email outranks them.
    /// A page too wide even when shrunk can be scrolled sideways, whatever it says about overflow.
    private static let scrollable = "overflow: visible !important"
    /// The content is as tall as what is in it: a percentage of the view would grow at every measure.
    private static let ownHeight = "height: auto !important; min-height: 0 !important; max-height: none !important"

    private var document: String {
        let color = styled ? MailPaper.ink : Color.textPrimary.mailCSS(in: colorScheme)
        let background = styled ? MailPaper.background : Color.elevated.mailCSS(in: colorScheme)
        let accent = styled ? MailPaper.link : Color.brand.mailCSS(in: colorScheme)
        return """
        <!doctype html>
        <html style="\(Self.scrollable)"><head><meta charset="utf-8">
        <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:\(showImages ? " https:; upgrade-insecure-requests" : "")">
        <meta name="viewport" content="width=device-width, initial-scale=1, shrink-to-fit=no">
        <meta name="referrer" content="no-referrer">
        <style>
        html, body { margin: 0; padding: 0; background: \(background); -webkit-text-size-adjust: 100%; }
        body { color: \(color); font: \(textSize)px -apple-system, system-ui, sans-serif; overflow-wrap: anywhere; }
        a { color: \(accent); }
        #shaft-mail { display: flow-root; position: relative; box-sizing: border-box; padding: 8px \(styled ? "8px" : "0"); }
        </style></head>
        <body style="\(Self.scrollable)"><div id="shaft-mail" style="\(Self.ownHeight)">\(html)</div></body></html>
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
    let wide: Bool
    let onSize: (CGFloat, Bool) -> Void
    let onLink: (URL) -> Void

    private static let world = WKContentWorld.world(name: "SHAFT.MailLayout")
    private static let sizeHandler = "mailSize"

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
        config.userContentController.add(coordinator, contentWorld: Self.world, name: Self.sizeHandler)
        #if os(macOS)
        let view = MailWheelWebView(frame: .zero, configuration: config)
        #else
        let view = WKWebView(frame: .zero, configuration: config)
        view.isOpaque = false
        view.backgroundColor = .clear
        view.scrollView.isScrollEnabled = false
        view.scrollView.isDirectionalLockEnabled = true
        view.scrollView.alwaysBounceVertical = false
        view.scrollView.contentInsetAdjustmentBehavior = .never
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
    let lastWide = false;
    function fit() {
        const width = document.documentElement.clientWidth;
        if (width <= 0) return;
        lastWidth = width;
        content.style.zoom = '1';
        const scale = Math.max(0.4, Math.min(1, width / Math.max(1, content.scrollWidth)));
        content.style.zoom = String(scale);
        const wide = document.documentElement.scrollWidth > width + 1;
        const bar = wide ? Math.max(0, window.innerHeight - document.documentElement.clientHeight) : 0;
        const height = Math.ceil(Math.max(content.getBoundingClientRect().height, content.scrollHeight * scale)) + bar;
        if (height > 0 && (height !== lastHeight || wide !== lastWide)) {
            lastHeight = height;
            lastWide = wide;
            window.webkit.messageHandlers.mailSize.postMessage({ height: height, wide: wide });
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
        private var onSize: ((CGFloat, Bool) -> Void)?
        private var onLink: ((URL) -> Void)?

        func update(_ host: MailWebView, in view: WKWebView) {
            onSize = host.onSize
            onLink = host.onLink
            #if os(iOS)
            view.scrollView.isScrollEnabled = host.scrolls || host.wide
            #else
            (view as? MailWheelWebView)?.scrolls = host.scrolls
            (view as? MailWheelWebView)?.wide = host.wide
            #endif
            guard document != host.document else { return }
            document = host.document
            initialLoad = true
            view.loadHTMLString(host.document, baseURL: nil)
        }

        func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
            guard message.frameInfo.isMainFrame, message.name == MailWebView.sizeHandler,
                  let size = message.body as? [String: Any], let height = size["height"] as? Double,
                  let wide = size["wide"] as? Bool, height.isFinite, height > 0 else { return }
            onSize?(CGFloat(height), wide)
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
    /// Whether it is wider than its view even when shrunk: then a sideways gesture is its own, and the rest the chat's.
    var wide = false
    private var takesGesture = false

    override func scrollWheel(with event: NSEvent) {
        // Decided as a gesture starts, and kept to its end; a mouse wheel has no phases.
        if event.phase == .began || (event.phase.isEmpty && event.momentumPhase.isEmpty) {
            takesGesture = wide && abs(event.scrollingDeltaX) > abs(event.scrollingDeltaY)
        }
        if scrolls || takesGesture { super.scrollWheel(with: event) } else { nextResponder?.scrollWheel(with: event) }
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
