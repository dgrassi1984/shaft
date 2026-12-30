import AppKit
import SHAFTKit
import SwiftUI
import Testing

struct AppearanceTests {
    @Test func appearanceValuesRoundTripAndUnknownValuesUseSystem() {
        for theme in AppTheme.allCases {
            #expect(AppTheme(rawValue: theme.rawValue) == theme)
            #expect(AppTheme.stored(theme.rawValue) == theme)
        }
        for size in ChatTextSize.allCases {
            #expect(ChatTextSize(rawValue: size.rawValue) == size)
            #expect(ChatTextSize.stored(size.rawValue) == size)
        }
        for unknown in ["", "future-value", "LIGHT"] {
            #expect(AppTheme.stored(unknown) == .system)
            #expect(ChatTextSize.stored(unknown) == .system)
        }
        #expect(AppTheme.system.colorScheme == nil)
        #expect(AppTheme.light.colorScheme == .light)
        #expect(AppTheme.dark.colorScheme == .dark)
    }

    private let markdown = "# Heading\n\nBody with `inline`.\n\n```swift\nlet value = 1\n```\n\n| Column | Count |\n| --- | --- |\n| Cell | 123 |\n\nTail."

    private func font(_ word: String, in rendered: MarkdownAttributed.Rendered) throws -> NSFont {
        let range = (rendered.text.string as NSString).range(of: word)
        try #require(range.location != NSNotFound)
        return try #require(rendered.text.attribute(.font, at: range.location, effectiveRange: nil) as? NSFont)
    }

    @Test @MainActor func everyTextSizeScalesBodyHeadingsCodeAndTables() throws {
        let body = NSFont.preferredFont(forTextStyle: .body).pointSize
        let table = NSFont.preferredFont(forTextStyle: .subheadline).pointSize
        let scales: [ChatTextSize: CGFloat] = [.small: 0.9, .system: 1, .large: 1.12, .extraLarge: 1.25, .huge: 1.4]
        for size in ChatTextSize.allCases {
            let scale = try #require(scales[size])
            #expect(size.scale == scale)
            let rendered = MarkdownAttributed.render(markdown, scale: size.scale)
            #expect(rendered.textScale == scale)
            #expect(abs(try font("Body", in: rendered).pointSize - body * scale) < 0.01)
            #expect(try font("Heading", in: rendered).pointSize == (body * scale * 1.25).rounded())
            for code in ["inline", "let value"] {
                #expect(abs(try font(code, in: rendered).pointSize - body * scale * 0.88) < 0.01)
            }
            #expect(abs(try font("Cell", in: rendered).pointSize - table * scale) < 0.01)
            let own = MarkdownAttributed.operatorText("Body\n```\ncode\n```", scale: size.scale)
            #expect(abs(try font("Body", in: own).pointSize - body * scale) < 0.01)
            #expect(abs(try font("code", in: own).pointSize - body * scale * 0.88) < 0.01)
        }
    }

    @Test @MainActor func aLargerTextSizeMakesTheSameMessageTaller() throws {
        let small = MarkdownAttributed.render(markdown, scale: ChatTextSize.small.scale)
        let large = MarkdownAttributed.render(markdown, scale: ChatTextSize.huge.scale)
        for word in ["Heading", "Body", "inline", "let value", "Cell"] {
            #expect(try font(word, in: large).pointSize > font(word, in: small).pointSize)
        }
        let previous = MarkdownAttributed.Measure(small)
        for width in [CGFloat(280), 620] {
            let before = previous.layout(width: width)
            let fresh = MarkdownAttributed.Measure(large).layout(width: width)
            let reused = MarkdownAttributed.Measure(large, after: previous).layout(width: width)
            #expect(fresh.size.height > before.size.height)
            #expect(reused == fresh)
        }
    }

    @Test @MainActor func theDefaultTextSizeRendersAsBefore() throws {
        let source = "# Heading\n\nBody with `inline`.\n\n```swift\nlet value = 1\n```"
        let rendered = MarkdownAttributed.render(source, scale: ChatTextSize.system.scale)
        #expect(rendered.text.isEqual(to: MarkdownAttributed.render(source).text))
        #expect(rendered.text.string == "Heading\nBody with inline.\nlet value = 1")
        let body = NSFont.preferredFont(forTextStyle: .body)
        #expect(try font("Body", in: rendered) == body)
        #expect(try font("Heading", in: rendered) == NSFont.systemFont(ofSize: (body.pointSize * 1.25).rounded(), weight: .bold))
        #expect(try font("inline", in: rendered) == NSFont.monospacedSystemFont(ofSize: body.pointSize * 0.88, weight: .regular))
        #expect(try font("let value", in: rendered) == NSFont.monospacedSystemFont(ofSize: body.pointSize * 0.88, weight: .regular))
        let paragraph = try #require(rendered.text.attribute(.paragraphStyle, at: 8, effectiveRange: nil) as? NSParagraphStyle)
        #expect(paragraph.lineSpacing == 4)
        #expect(paragraph.paragraphSpacing == 10)
        let own = "Body\n```\ncode\n```"
        #expect(MarkdownAttributed.operatorText(own, scale: 1).text.isEqual(to: MarkdownAttributed.operatorText(own).text))
    }

    @Test func readingChoicesRoundTripAndUnknownValuesUseTheDefault() {
        for font in ReadingFont.allCases { #expect(ReadingFont.stored(font.rawValue) == font) }
        for width in ReadingWidth.allCases { #expect(ReadingWidth.stored(width.rawValue) == width) }
        for spacing in MessageSpacing.allCases { #expect(MessageSpacing.stored(spacing.rawValue) == spacing) }
        for unknown in ["", "future-value", "SERIF"] {
            #expect(ReadingFont.stored(unknown) == .standard)
            #expect(ReadingWidth.stored(unknown) == .standard)
            #expect(MessageSpacing.stored(unknown) == .standard)
        }
        // Standard is what the app drew before these choices existed.
        #expect(ReadingWidth.standard.measure == Design.measure)
        #expect(MessageSpacing.standard.turn == Design.Space.turn)
        #expect(ReadingWidth.narrow.measure < ReadingWidth.standard.measure)
        #expect(ReadingWidth.standard.measure < ReadingWidth.wide.measure)
        #expect(MessageSpacing.compact.turn < MessageSpacing.standard.turn)
        #expect(MessageSpacing.standard.turn < MessageSpacing.roomy.turn)
    }

    /// The typeface reaches the Mac's AppKit text (body, headings and the operator's own text), never code or tables,
    /// and a serif rendering is cached apart from the default one.
    @Test @MainActor func theTypefaceSetsBodyAndHeadingsButNotCodeOrTables() throws {
        for design in [Font.Design.serif, .rounded] {
            let rendered = MarkdownAttributed.render(markdown, design: design.systemDesign)
            let plain = MarkdownAttributed.render(markdown)
            for word in ["Body", "Heading"] {
                let font = try font(word, in: rendered)
                #expect(font.fontName != (try self.font(word, in: plain)).fontName, "\(word) in \(design)")
                #expect(abs(font.pointSize - (try self.font(word, in: plain)).pointSize) < 0.01)
            }
            for word in ["inline", "let value", "Cell"] {
                #expect(try font(word, in: rendered) == (try self.font(word, in: plain)), "\(word) in \(design)")
            }
            let own = MarkdownAttributed.operatorText("Body\n```\ncode\n```", design: design.systemDesign)
            #expect(try font("Body", in: own).fontName != font("Body", in: MarkdownAttributed.operatorText("Body")).fontName)
            #expect(try font("code", in: own).fontName == font("code", in: MarkdownAttributed.operatorText("Body\n```\ncode\n```")).fontName)
        }
        let key = { (design: NSFontDescriptor.SystemDesign) in
            RenderCache.Key(source: "Body", markdown: true, scale: 1, appearance: .aqua, design: design)
        }
        #expect(key(.serif) != key(.default))
        #expect(key(.default) == RenderCache.Key(source: "Body", markdown: true, scale: 1, appearance: .aqua))
    }

    /// Bug (review of the Appearance pane): a message drawn again in another typeface kept the old typeface's measured
    /// segments, so its blocks sat where the old line breaks put them.
    @Test @MainActor func aNewTypefaceIsMeasuredAfresh() {
        let source = String(repeating: "A paragraph long enough to wrap at a narrow width, more than once. ", count: 12)
            + "\n\n```\ncode\n```\n\nTail."
        let plain = MarkdownAttributed.Measure(MarkdownAttributed.render(source))
        for width in [CGFloat(280), 620] { _ = plain.layout(width: width) }
        let serif = MarkdownAttributed.render(source, design: .serif)
        #expect(serif.textDesign == .serif)
        for width in [CGFloat(280), 620] {
            #expect(MarkdownAttributed.Measure(serif, after: plain).layout(width: width)
                    == MarkdownAttributed.Measure(serif).layout(width: width))
        }
    }

    /// A message is never laid out wider than the reading width chosen (the feed's column and the composer's).
    @Test @MainActor func aMessageIsNoWiderThanTheReadingWidth() {
        let long = String(repeating: "A long line of text that wraps. ", count: 60)
        let measure = MarkdownAttributed.Measure(MarkdownAttributed.render(long))
        for width in ReadingWidth.allCases {
            let size = measure.size(for: ProposedViewSize(width: 2000, height: nil), hugging: true, limit: width.measure)
            #expect(size.width <= width.measure, "\(width)")
        }
        let narrow = measure.size(for: ProposedViewSize(width: 2000, height: nil), hugging: false,
                                  limit: ReadingWidth.narrow.measure)
        let wide = measure.size(for: ProposedViewSize(width: 2000, height: nil), hugging: false,
                                limit: ReadingWidth.wide.measure)
        #expect(narrow.height > wide.height)
    }
}

struct SidebarRowPresentationTests {
    @Test func sidebarStampStaysShortSoTitlesAreNotTruncated() throws {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = try #require(TimeZone(identifier: "Europe/Rome"))
        func date(_ year: Int, _ month: Int, _ day: Int) throws -> Date {
            try #require(calendar.date(from: DateComponents(year: year, month: month, day: day, hour: 10)))
        }
        let now = try date(2026, 11, 15)
        let dates = try [now, date(2026, 11, 14), date(2026, 11, 11), date(2026, 10, 1), date(2025, 11, 14)]
        let stamps = dates.map { SidebarStamp.text($0, now: now, calendar: calendar) }
        let time = Date.FormatStyle(calendar: calendar, timeZone: calendar.timeZone).hour().minute()
        #expect(stamps[0] == now.formatted(time))
        #expect(stamps[1] == "Yesterday")
        #expect(stamps[2].count <= 4)
        #expect(!stamps[3].contains("2026"))
        #expect(stamps[4].contains("2025"))
        for (index, stamp) in stamps.enumerated() {
            #expect(stamp.count <= 11)
            #expect(!stamp.contains(" at "))
            if index != 0 { #expect(!stamp.contains(":")) }
        }
    }

    private func instance(replying: Bool = false) throws -> SHAFTKit.InstanceRow {
        let json = """
        {"name":"example","state":"idle","since":"","model":"example","usdToday":0,
         "line":"Main preview","replying":\(replying),"unread":false,"nextCycle":"","voiceMode":"off",
         "unreadThreads":2}
        """
        return try JSONDecoder().decode(SHAFTKit.InstanceRow.self, from: Data(json.utf8))
    }

    @Test func mainStateOverridesOtherThreadsActivity() throws {
        let row = try instance(replying: true)
        var main = SHAFTKit.FromRow(line: "Main preview", last: nil, unread: false)
        main.state = "idle"
        let state = ConversationRowState(row: row, main: main)
        #expect(state.state == "idle")
        #expect(state.label == "idle")
        #expect(ConversationRowState(row: row, main: nil).state == "replying")
    }

    @Test func mainFailureAndWaitingAreAnnounced() throws {
        let row = try instance()
        var main = SHAFTKit.FromRow(line: "Main preview", last: nil, unread: false)
        main.state = "idle"
        main.failed = true
        #expect(ConversationRowState(row: row, main: main).failed)
        #expect(SidebarRowLabels.instance(row, main: main, collapsed: false, subline: "Main preview")
                == "example, reply failed, Main preview")
        main.waiting = "answering in another thread"
        #expect(ConversationRowState(row: row, main: main).label == "waiting: answering in another thread")
    }

    @Test func collapsedMainAnnouncesUnreadThreadCount() throws {
        let row = try instance()
        #expect(SidebarRowLabels.instance(row, main: nil, collapsed: true, subline: "Main preview")
                == "example, idle, Main preview, 2 unread threads")
        #expect(SidebarRowLabels.instance(row, main: nil, collapsed: false, subline: "Main preview")
                == "example, idle, Main preview")
        #expect(SidebarRowLabels.disclosure("example", expanded: false) == "Expand threads for example")
        #expect(SidebarRowLabels.disclosure("example", expanded: true) == "Collapse threads for example")
    }

    @Test func threadAnnouncesItsWaitingSentenceAndFailure() {
        var thread = SHAFTKit.ThreadRow(id: "example", title: "A topic", created: .distantPast, last: nil,
                                        line: "", state: "idle", waiting: "answering Main", unread: true)
        #expect(SidebarRowLabels.thread(thread) == "A topic, waiting: answering Main, unread")
        thread.waiting = nil
        thread.failed = true
        #expect(SidebarRowLabels.thread(thread) == "A topic, reply failed, unread")
    }

    @Test func movesAreAvailableOnlyWithinTheRowsOwnOrder() {
        let ids = ["first", "middle", "last"]
        #expect(!SidebarMoveAvailability(id: "first", ids: ids).up)
        #expect(SidebarMoveAvailability(id: "first", ids: ids).down)
        #expect(SidebarMoveAvailability(id: "middle", ids: ids).up)
        #expect(SidebarMoveAvailability(id: "middle", ids: ids).down)
        #expect(SidebarMoveAvailability(id: "last", ids: ids).up)
        #expect(!SidebarMoveAvailability(id: "last", ids: ids).down)
        for rows in [[], ["only"]] {
            #expect(!SidebarMoveAvailability(id: "only", ids: rows).up)
            #expect(!SidebarMoveAvailability(id: "only", ids: rows).down)
        }
        #expect(!SidebarMoveAvailability(id: "missing", ids: ids).up)
        #expect(!SidebarMoveAvailability(id: "missing", ids: ids).down)
    }
}

struct ChatLinkTests {
    @Test func gmailRoutesToMailOnlyWithAnInstance() throws {
        let url = try #require(URL(string: "https://mail.google.com/mail/?authuser=operator%40example.com#all/abc123"))
        #expect(ChatLink.route(url, instance: "example", from: nil) == .mail)
        #expect(ChatLink.route(url, instance: nil, from: nil) == .outside)
        let drafts = try #require(URL(string: "https://mail.google.com/mail/#drafts/abc123"))
        #expect(ChatLink.route(drafts, instance: "example", from: nil) == .outside)
    }

    @Test func unreadMarkdownRoutesDocumentLinksWithoutSendingRelativeURLsToTheSystem() throws {
        let cases: [(String, ChatLink.Route)] = [
            ("notes/docs/a.md", .document("a.md")),
            ("/i/example?doc=a.md", .document("a.md")),
            ("/i/example/artifacts?a=deck", .document("notes/artifacts/deck/")),
            ("https://x", .outside),
            ("file:///etc/passwd", .discard),
            ("foo:bar", .discard),
            ("notes/docs/../../x.md", .discard),
        ]
        for (link, expected) in cases {
            let url = try #require(URL(string: link))
            #expect(ChatLink.route(url, instance: "example", from: nil) == expected, "\(link)")
        }
    }

    /// The bug: a tap on a web Files link did nothing on iOS, and macOS drew it as plain text.
    @Test func webFilesLinksOpenTheirInstanceFiles() throws {
        for (link, path) in [
            ("/i/tundra/file?path=notes/private/x/Presentation.txt&open=1", "notes/private/x/Presentation.txt"),
            ("/i/tundra/file?path=notes/private/x/Essay.pdf", "notes/private/x/Essay.pdf"),
        ] {
            let url = try #require(URL(string: link))
            #expect(ChatLink.route(url, instance: "tundra", from: nil) == .file(path))
            #expect(ChatLink.isLink(url))
        }
    }

    @Test func fileLinksResolveWithinTheirInstanceAndDocumentFolder() throws {
        let cases: [(String, String?, ChatLink.Route)] = [
            ("notes/private/a.pdf", nil, .file("notes/private/a.pdf")),
            ("./notes/a.txt", nil, .file("notes/a.txt")),
            ("/notes/a.pdf", nil, .file("notes/a.pdf")),
            ("./figures/a.pdf", "plans/a.md", .file("notes/docs/plans/figures/a.pdf")),
            ("notes/private/a.pdf", "plans/a.md", .file("notes/private/a.pdf")),
            ("/i/tundra/file?path=notes%2Fdocs%2Fa.md&doc=ignored.md", nil, .document("a.md")),
            ("/i/tundra/file?path=notes/artifacts/deck/index.html", nil, .document("notes/artifacts/deck/")),
            ("/i/tundra/file?path=notes/private/r%C3%A9sum%C3%A9+%2B%26.pdf", nil,
             .file("notes/private/résumé +&.pdf")),
            ("/i/tundra/cycles?sort=recent#latest", nil, .page("/i/tundra/cycles?sort=recent#latest")),
            ("/i/other/cycles", nil, .discard),
            ("/i/other/file?path=notes/a.txt", nil, .discard),
            ("/i/tundra/file?path=/notes/a.txt", nil, .discard),
            ("/i/tundra/file?path=notes//a.txt", nil, .discard),
            ("/i/tundra/file?path=notes/", nil, .discard),
            ("/i/tundra/file?path=notes/%2E%2E/a.txt", nil, .discard),
            ("/i/tundra/file?open=1", nil, .discard),
            ("/i/tundra/file?path=notes/a%00.txt", nil, .discard),
            ("notes//a.txt", nil, .discard),
            ("../a.pdf", "plans/b.md", .discard),
            ("#heading", "plans/b.md", .discard),
        ]
        for (link, from, expected) in cases {
            let url = try #require(URL(string: link))
            #expect(ChatLink.route(url, instance: "tundra", from: from) == expected, "\(link)")
        }
    }

    @MainActor @Test func aDiscardedLinkExplainsItsDestinationAndAFragmentDoesNothing() throws {
        let preview = FilePreview()
        let action = ChatLink.action(instance: "tundra", preview: preview, open: nil)
        action(try #require(URL(string: "#heading")))
        #expect(preview.error == nil)
        let destination = "/i/other/file?path=notes/a.txt"
        action(try #require(URL(string: destination)))
        #expect(preview.error?.contains(destination) == true)
    }

    /// The Unread screen's replies had no link handler: a click on a document link went to the system, which showed
    /// "The application can't be opened. -50". The handler opens it in the app and hands the system only web links.
    @MainActor @Test func theUnreadLinkHandlerOpensDocumentsInTheAppNeverTheSystem() throws {
        final class Opened: @unchecked Sendable { var paths: [String] = [] }
        let opened = Opened()
        let action = ChatLink.action(instance: "example") { opened.paths.append($0) }
        action(try #require(URL(string: "notes/docs/summary.md")))
        action(try #require(URL(string: "/i/example/artifacts?a=deck")))
        action(try #require(URL(string: "notes/docs/../../secret.md")))     // discarded: neither opened nor the system's
        #expect(opened.paths == ["summary.md", "notes/artifacts/deck/"])
        // Without an opener (history, file previews, release notes) a document link opens nothing
        let inert = ChatLink.action(instance: nil, open: nil)
        inert(try #require(URL(string: "notes/docs/summary.md")))
        #expect(opened.paths.count == 2)
    }

    @Test func aDocumentLinkInAChatOpensTheDocumentNotTheSystem() throws {
        for (link, path) in [
            ("notes/docs/danos/streaming-confronto-2026-11-15.md", "danos/streaming-confronto-2026-11-15.md"),
            ("./notes/docs/a.md", "a.md"),
            ("/notes/docs/a.md", "a.md"),
            ("notes/docs/my%20plan.md", "my plan.md"),
            ("notes/docs/a.md#part", "a.md"),
            ("notes/docs/a.MD?view=raw", "a.MD"),
        ] {
            #expect(ChatLink.document(try #require(URL(string: link))) == path)
        }
        for link in [
            "notes/docs/../secret.md", "notes/docs/a.txt", "notes/journal.md", "notes/docs/",
            "https://example.com/notes/docs/a.md", "file:///notes/docs/a.md",
            "notes/docs/./a.md", "notes/docs//a.md", "notes/docs/%2E%2E/secret.md",
            "//example.com/notes/docs/a.md",
        ] {
            #expect(ChatLink.document(try #require(URL(string: link))) == nil)
        }
    }

    /// The bug: on the iPhone a tap on an instance's link to an artifact (`/i/<instance>/artifacts?a=<slug>`, its
    /// folder `notes/artifacts/<slug>/`) or to a document by its web page (`/i/<instance>?doc=…`) did nothing, and a
    /// document's own relative links (`../meetings/a.md`) and `tel:` numbers did nothing either. Each opens in the app.
    @Test func artifactAndWebPageLinksOpenInTheAppNotNowhere() throws {
        for (link, target) in [
            ("/i/tundra/artifacts?a=budget", "notes/artifacts/budget/"),
            ("/i/tundra/artifacts?a=reading-list&presenter=1", "notes/artifacts/reading-list/"),
            ("notes/artifacts/portfolio/", "notes/artifacts/portfolio/"),
            ("notes/artifacts/portfolio", "notes/artifacts/portfolio/"),
            ("./notes/artifacts/portfolio/index.html", "notes/artifacts/portfolio/"),
            ("/i/tundra?cid=web-0123456789abcdef&doc=meetings%2Freply-draft-2026-12-09.md", "meetings/reply-draft-2026-12-09.md"),
            ("/i/tundra/chat?doc=notes/docs/a.md", "a.md"),
            ("/i/tundra/artifacts/?a=budget", "notes/artifacts/budget/"),
        ] {
            let url = try #require(URL(string: link))
            #expect(ChatLink.document(url, instance: "tundra") == target, "\(link)")
            #expect(ChatLink.document(url) == target, "\(link)")
        }
        for link in [
            "/i/other/artifacts?a=x", "/i/tundra/artifacts", "/i/tundra/artifacts?a=", "/i/tundra/artifacts?a=..",
            "/i/tundra?doc=../secret.md", "/i/tundra?doc=a.txt", "notes/artifacts/", "notes/artifacts/../docs/",
            "/i/tundra/cycles", "https://example.com/i/tundra/artifacts?a=x",
            // a traversal or a second segment names no artifact, never the first one's
            "notes/artifacts/foo/../bar/", "notes/artifacts/foo//index.html", "notes/artifacts/foo/../../docs/secret.md",
            "/i/tundra/artifacts?a=foo%2F..%2Fbar", "/i/tundra/artifacts?a=foo/bar",
            "/i/tundra?doc=notes/artifacts/legit/../../docs/secret.md",
        ] {
            #expect(ChatLink.document(try #require(URL(string: link)), instance: "tundra") == nil, "\(link)")
        }
    }

    @Test func aDocumentsRelativeLinkOpensTheDocumentItNames() throws {
        for (link, from, target) in [
            ("../../meetings/team-sync-2026-12-14.md", "personal/home/x.md", "meetings/team-sync-2026-12-14.md"),
            ("../home/expenses-2026-11-30.md", "personal/insurance/x.md", "personal/home/expenses-2026-11-30.md"),
            ("b.md", "meetings/a.md", "meetings/b.md"),
            ("./b.md", "a.md", "b.md"),
            ("notes/docs/c.md", "meetings/a.md", "c.md"),
            ("notes/artifacts/portfolio/", "a.md", "notes/artifacts/portfolio/"),
        ] {
            #expect(ChatLink.document(try #require(URL(string: link)), from: from) == target, "\(link)")
        }
        for (link, from) in [("../../x.md", "a.md"), ("../b.md", "a.md"), ("/b.md", "a.md"), ("b.txt", "a.md"),
                             ("notes/journal.md", "a.md")] {
            #expect(ChatLink.document(try #require(URL(string: link)), from: from) == nil, "\(link)")
        }
        // In a chat there is no document to resolve against
        #expect(ChatLink.document(try #require(URL(string: "b.md"))) == nil)
        #expect(ChatLink.isLink(try #require(URL(string: "../b.md"))))
        #expect(!ChatLink.isLink(try #require(URL(string: "#heading"))))
        #expect(ChatLink.isLink(try #require(URL(string: "/i/tundra/artifacts?a=x"))))
    }

    @Test func onlyWebLinkSchemesOpenOutsideTheChat() throws {
        for link in ["https://example.com", "http://example.com", "mailto:operator@example.com", "HTTPS://example.com",
                     "tel:+390597160652"] {
            #expect(ChatLink.opensOutside(try #require(URL(string: link))))
        }
        for link in ["notes/docs/a.md", "file:///x", "javascript:alert(1)"] {
            #expect(!ChatLink.opensOutside(try #require(URL(string: link))))
        }
    }

    @Test @MainActor func chatLinksRenderAsClickableEvenIfFollowingThemWouldBeRefused() throws {
        let rendered = MarkdownAttributed.render(
            "[file](notes/journal.md) [doc](notes/docs/a.md) [web](https://example.com) "
                + "[page](/i/tundra/cycles) [other](/i/other/cycles)", scale: 1)
        for (word, target) in [("file", "notes/journal.md"), ("doc", "notes/docs/a.md"), ("web", "https://example.com"),
                               ("page", "/i/tundra/cycles"), ("other", "/i/other/cycles")] {
            let range = (rendered.text.string as NSString).range(of: word)
            try #require(range.location != NSNotFound)
            let link = rendered.text.attribute(.link, at: range.location, effectiveRange: nil) as? URL
            #expect(link == URL(string: target))
        }
    }
}
