import Foundation
import Testing
import WebKit

@MainActor
struct CodeCopyTests {
    @Test func copiesExactCodeThroughTheIsolatedWorld() async throws {
        var copied: [String] = []
        let view = try await page("<pre><code>\tfirst&nbsp;  <br>  second  \n</code></pre>") { copied.append($0) }

        let expected = "\tfirst\u{00a0}  \n  second  "
        let expression = "ShaftCodeCopy.text(document.querySelector('pre'))"
        let extracted = try await view.evaluateJavaScript(expression, in: nil, contentWorld: CodeCopy.world)
        #expect(extracted as? String == expected)

        // A page's own script has no way to the clipboard.
        let pageHandler = try await view.evaluateJavaScript(
            "typeof window.webkit?.messageHandlers?.shaftCodeCopy", in: nil, contentWorld: .page)
        #expect(pageHandler as? String == "undefined")

        let reply = try await view.callAsyncJavaScript(
            "return await window.webkit.messageHandlers.shaftCodeCopy.postMessage(\(expression));",
            arguments: [:], in: nil, contentWorld: CodeCopy.world)
        #expect(reply as? Bool == true)
        #expect(copied == [expected])
    }

    /// WebKit computes `user-select` only under its prefix: read as `userSelect`, the numbers were copied with the code.
    @Test func lineNumbersThatCannotBeSelectedAreLeftOut() async throws {
        let view = try await page("""
            <style>.n { -webkit-user-select: none; user-select: none }</style>
            <pre><span class="n">1 </span>let a = 1\n<span class="n">2 </span>  let b = 2</pre>
            """)
        let text = try await view.evaluateJavaScript("ShaftCodeCopy.text(document.querySelector('pre'))", in: nil,
                                                     contentWorld: CodeCopy.world)
        #expect(text as? String == "let a = 1\n  let b = 2")
    }

    @Test func everyReadableBlockHasAButtonAndThePageIsUnchanged() async throws {
        let body = """
            <pre>one line</pre><div style="overflow:hidden;border-radius:8px"><pre style="margin:0">in a card</pre></div>\
            <div style="height:1500px"></div><pre>far below</pre><pre contenteditable="true">being edited</pre>
            """
        let view = try await page("<style>html,body{height:100%}body{overflow-x:hidden}</style><body>\(body)</body>")
        let before = try await view.evaluateJavaScript("document.body.innerHTML", in: nil, contentWorld: .page) as? String
        let shown = try await view.evaluateJavaScript("ShaftCodeCopy.place()", in: nil, contentWorld: CodeCopy.world)
        #expect(shown as? Int == 3)
        let after = try await view.evaluateJavaScript("document.body.innerHTML", in: nil, contentWorld: .page) as? String
        #expect(before != nil && before == after)
    }

    /// An artifact's zoom (`pageZoom`): a button hides when its place is outside the boxes around its block, which mixes
    /// a rectangle with the box's own width. In two units, a block in a card lost its button.
    @Test func zoomKeepsTheButtonOfABlockInACard() async throws {
        let view = try await page("""
            <body style="margin:0"><div style="overflow:auto;width:280px"><pre style="margin:0">let a = 1</pre></div></body>
            """)
        for zoom in [1, 2, 0.75] {
            view.pageZoom = zoom
            let shown = try await view.evaluateJavaScript("ShaftCodeCopy.place()", in: nil, contentWorld: CodeCopy.world)
            #expect(shown as? Int == 1, "at \(zoom)")
        }
    }

    /// A page with the production install, and the script as it is bundled: this test bundle has no app around it.
    private func page(_ html: String, copy: @escaping (String) -> Void = { _ in }) async throws -> WKWebView {
        let script = try String(contentsOf: URL(filePath: #filePath).deletingLastPathComponent()
            .appending(path: "../../../supervisor/web_static/editor/code-copy.js").standardizedFileURL, encoding: .utf8)
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .nonPersistent()
        CodeCopy.install(in: configuration, script: script, copy: copy)
        let view = WKWebView(frame: CGRect(x: 0, y: 0, width: 600, height: 500), configuration: configuration)
        let load = Load()
        view.navigationDelegate = load
        view.loadHTMLString("<!doctype html>" + html, baseURL: nil)
        let deadline = ContinuousClock.now + .seconds(5)
        while !load.finished, ContinuousClock.now < deadline {
            try await Task.sleep(for: .milliseconds(10))
        }
        try #require(load.finished)
        return view
    }

    private final class Load: NSObject, WKNavigationDelegate {
        var finished = false

        func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
            finished = true
        }
    }
}
