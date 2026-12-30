import AppKit
import SwiftUI
import Testing
import WebKit

private final class WheelWindow: NSWindow {
    var wheels = 0
    override func scrollWheel(with event: NSEvent) { wheels += 1 }
}

/// An email is drawn in a view as tall as its page, off screen.
@MainActor
@Suite(.serialized)
struct MailMessageHTMLTests {
    private func message(_ html: String) -> some View {
        MailMessageHTML(html: html, styled: false, showImages: false) { _ in }
    }

    private func webView(in view: NSView) -> WKWebView? {
        view as? WKWebView ?? view.subviews.lazy.compactMap { webView(in: $0) }.first
    }

    private func shown(_ html: String) -> (NSWindow, NSHostingView<AnyView>) {
        let window = NSWindow(contentRect: NSRect(x: -10000, y: -10000, width: 600, height: 400),
                              styleMask: .borderless, backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        let host = NSHostingView(rootView: AnyView(message(html).frame(width: 600)))
        window.contentView = host
        return (window, host)
    }

    private func heights(_ html: String, seconds: Double = 3) async -> [CGFloat] {
        let (window, host) = shown(html)
        defer { window.contentView = nil }
        var seen: [CGFloat] = []
        for _ in 0..<Int(seconds * 10) {
            host.layoutSubtreeIfNeeded()
            seen.append(host.fittingSize.height)
            try? await Task.sleep(for: .milliseconds(100))
        }
        return seen
    }

    @Test func theViewIsAsTallAsItsPage() async throws {
        let last = try #require(await heights("<div style=\"height: 300px\">Hello</div>").last)
        #expect((300...340).contains(last), "\(last)")
    }

    /// An email sized from the view made the view grow, which made the email grow, without end (review of PR 652).
    @Test(arguments: [
        "<div style=\"min-height: 100vh; padding: 20px\">Hello</div>",
        "<style>html, body, #shaft-mail, div { height: 100% } p { margin: 30px }</style><div><p>Hello</p></div><p>Bye</p>",
    ])
    func anEmailSizedFromTheViewDoesNotGrowIt(html: String) async throws {
        let seen = await heights(html)
        let last = try #require(seen.last)
        #expect(last > 44, "never measured")
        #expect(last < 400, "\(last)")
        #expect(Set(seen.suffix(10)).count == 1, "still moving: \(seen.suffix(10))")
    }

    /// The same email grew a step at each new width, up to the maximum.
    @Test func anEmailOfFullHeightBlocksDoesNotGrowWithEachWidth() async throws {
        let html = "<style>* { height: 100% !important; min-height: 100% !important }</style><div><p>Hello</p></div><p>Bye</p>"
        let (window, host) = shown(html)
        defer { window.contentView = nil }
        var seen: [CGFloat] = []
        for width in [600.0, 560, 620, 540, 640, 600] {
            window.setContentSize(NSSize(width: width, height: 400))
            host.rootView = AnyView(message(html).frame(width: width))
            for _ in 0..<10 {
                host.layoutSubtreeIfNeeded()
                try? await Task.sleep(for: .milliseconds(100))
            }
            seen.append(host.fittingSize.height)
        }
        #expect(seen.allSatisfy { $0 > 44 && $0 < 400 }, "\(seen)")
        #expect(seen.first == seen.last, "\(seen)")
    }

    /// Past the smallest zoom the right side was cut, with no way to reach it.
    @Test(arguments: [(3000, true), (1000, false)])
    func anEmailTooWideToShrinkScrollsSideways(width: Int, scrolls: Bool) async throws {
        let html = """
        <style>html, body { overflow: hidden !important }</style>
        <table style="width: \(width)px; min-width: \(width)px"><tr><td>Left</td><td>Right</td></tr></table>
        """
        let (window, host) = shown(html)
        defer { window.contentView = nil }
        for _ in 0..<20 {
            host.layoutSubtreeIfNeeded()
            try? await Task.sleep(for: .milliseconds(100))
        }
        let web = try #require(webView(in: host))
        let x = try #require(try await web.evaluateJavaScript("window.scrollTo(100000, 0); window.scrollX") as? Double)
        #expect(scrolls ? x > 500 : x <= 1, "\(x)")
    }

    /// Over a wide email a sideways gesture is the email's, and any other still scrolls the chat or the sheet.
    @Test func onlyASidewaysWheelIsTheWideEmails() async throws {
        let window = WheelWindow(contentRect: NSRect(x: -10000, y: -10000, width: 600, height: 400),
                                 styleMask: .borderless, backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        let host = NSHostingView(rootView: AnyView(message("<div style=\"width: 3000px\">Wide</div>").frame(width: 600)))
        window.contentView = host
        defer { window.contentView = nil }
        for _ in 0..<20 {
            host.layoutSubtreeIfNeeded()
            try? await Task.sleep(for: .milliseconds(100))
        }
        let web = try #require(webView(in: host))
        func wheel(dx: Int32, dy: Int32) throws {
            let event = try #require(CGEvent(scrollWheelEvent2Source: nil, units: .pixel, wheelCount: 2,
                                             wheel1: dy, wheel2: dx, wheel3: 0))
            web.scrollWheel(with: try #require(NSEvent(cgEvent: event)))
        }
        try wheel(dx: 0, dy: -40)
        #expect(window.wheels == 1, "the chat did not get the vertical wheel")
        try wheel(dx: -40, dy: -3)
        #expect(window.wheels == 1, "the sideways wheel left the email")
    }

    @Test func aHugeEmailScrollsInsideItsOwnView() async throws {
        let last = try #require(await heights("<div style=\"height: 90000000px\">Hello</div>").last)
        #expect(last == MailMessageHTML.maxHeight)
    }
}
