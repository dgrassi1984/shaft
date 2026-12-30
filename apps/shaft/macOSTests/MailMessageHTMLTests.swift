import AppKit
import SwiftUI
import Testing

/// An email is drawn in a view as tall as its page, off screen.
@MainActor
@Suite(.serialized)
struct MailMessageHTMLTests {
    private func heights(_ html: String, seconds: Double = 3) async -> [CGFloat] {
        let window = NSWindow(contentRect: NSRect(x: -10000, y: -10000, width: 600, height: 400),
                              styleMask: .borderless, backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        let host = NSHostingView(rootView: MailMessageHTML(html: html, styled: false, showImages: false) { _ in }
            .frame(width: 600))
        window.contentView = host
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

    @Test func aHugeEmailScrollsInsideItsOwnView() async throws {
        let last = try #require(await heights("<div style=\"height: 90000000px\">Hello</div>").last)
        #expect(last == MailMessageHTML.maxHeight)
    }
}
