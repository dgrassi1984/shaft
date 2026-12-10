import Foundation
import Testing
import SHAFTKit

struct TextLinksTests {
    @Test func reminderBodyKeepsTheWholeEventAddress() {
        let address = "https://www.example.com/eventi/mostra-fabbrica-11-dicembre-2026.html"
        let body = "Museo, largo Sant’Agostino 228. Ingresso libero; sabato e domenica 10–19.\n\(address)"
        let linked = TextLinks.attributed(body)
        #expect(String(linked.characters) == body)
        #expect(linked.runs.compactMap { $0.link?.absoluteString } == [address])
        #expect(TextLinks.urls(in: body).map { TextLinks.label(for: $0) } == ["example.com"])
    }

    @Test func linkRangesFollowEmojiAndAccentsAndExcludeTrailingPunctuation() throws {
        let address = "https://example.com/a(b)"
        let text = "🧑🏽‍🎨 Caffè (\(address))."
        let linked = TextLinks.attributed(text)
        let run = try #require(linked.runs.first { $0.link != nil })
        #expect(String(linked.characters) == text)
        #expect(String(linked[run.range].characters) == address)
        #expect(run.link?.absoluteString == address)
    }

    @Test func reminderLinksAreDistinctInTitleThenBodyOrder() {
        let reminder = Reminder(id: "example", instance: nil,
                                title: "https://example.com/first https://example.com/first",
                                body: "http://example.com/second https://example.com/first",
                                dueAt: .distantFuture, fireAt: .distantFuture, due: false, status: "done",
                                notifyOperator: true, createdBy: "operator", rev: 1)
        #expect(reminder.links.map(\.absoluteString) == ["https://example.com/first", "http://example.com/second"])
        #expect(TextLinks.attributed(reminder.title).runs.compactMap(\.link).count == 2)
    }

    @Test func onlyWebAddressesWithHostsAreLinked() {
        let text = "mailto:example@example.com javascript:alert(1) custom://example.invalid? tel:+1-800-555-0100 https:/// HTTPS://www.example.com"
        let linked = TextLinks.attributed(text)
        #expect(String(linked.characters) == text)
        #expect(linked.runs.compactMap { $0.link?.absoluteString } == ["HTTPS://www.example.com"])
    }

    @Test func theLabelUsesTheHostAfterUserInfo() throws {
        let text = "See https://bank.com@evil.com."
        let url = try #require(TextLinks.urls(in: text).first)
        #expect(url.absoluteString == "https://bank.com@evil.com")
        #expect(TextLinks.label(for: url) == "evil.com")
        #expect(TextLinks.attributed(text).runs.compactMap(\.link) == [url])
    }

    /// Bug (found in review, 2026-12-10): NSDataDetector found nothing after an address with a user name.
    @Test func anAddressWithAUserNameDoesNotHideTheNext() {
        let urls = TextLinks.urls(in: "https://evil.com@example.com/a then https://example.org/b")
        #expect(urls.map(\.absoluteString) == ["https://evil.com@example.com/a", "https://example.org/b"])
    }

    @Test func labelsKeepAHostThatIsOnlyWwwAndCurlyQuotesEndAnAddress() {
        let urls = TextLinks.urls(in: "“https://www.com”, l’indirizzo https://example.com/a’.")
        #expect(urls.map(\.absoluteString) == ["https://www.com", "https://example.com/a"])
        #expect(urls.map(TextLinks.label(for:)) == ["www.com", "example.com"])
    }

    @Test func plainTextStaysPlain() {
        let text = "Call the museum tomorrow."
        let linked = TextLinks.attributed(text)
        #expect(String(linked.characters) == text)
        #expect(linked.runs.compactMap(\.link).isEmpty)
        #expect(TextLinks.urls(in: text).isEmpty)
    }
}
