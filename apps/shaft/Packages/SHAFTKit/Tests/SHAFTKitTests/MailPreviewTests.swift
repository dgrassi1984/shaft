import Foundation
import Testing
@testable import SHAFTKit

struct MailPreviewTests {
    private static let gmail = "https://mail.google.com/mail/?authuser=operator%40example.com#all/abc123"

    @Test(arguments: [
        "https://mail.google.com/mail/?authuser=operator%40example.com#all/abc123",
        "https://mail.google.com/mail/u/0/#inbox/ABc123",
        "https://mail.google.com/mail/u/operator@example.com/#all/abc123",
        "https://mail.google.com/mail/u/0/#search/report/abc123",
        "https://MAIL.GOOGLE.COM/mail/#label/Travel/0123456789abcdef0123456789abcdef",
    ])
    func recognizesMailLinks(_ link: String) throws {
        #expect(MailLinks.isEmail(try #require(URL(string: link))))
    }

    @Test(arguments: [
        "https://mail.google.com/mail/#drafts/abc123",
        "https://mail.google.com/mail/#inbox",
        "https://mail.google.com/mail/#search/report",
        "https://mail.google.com/mail/#all/abc12",
        "https://mail.google.com/mail/#all/abc123g",
        "https://mail.google.com/mail/#all/0123456789abcdef0123456789abcdef0",
        "https://mail.google.com/mail/?compose=new#all/abc123",
        "https://mail.google.com/mail/?view=cm#all/abc123",
        "https://mail.google.com/mail/#compose/abc123",
        "https://mail.google.com/mail/#all/abc123/",
        "https://mail.google.com/mail/#abc123",
        "https://calendar.google.com/mail/#all/abc123",
        "https://mail.google.com.evil.example/mail/#all/abc123",
        "https://mail.google.com/mail/#search/abc123",
        "https://mail.google.com/mail/extra#all/abc123",
        "https://mail.google.com/mail/#/abc123",
        "https://mail.google.com@evil.example/mail/#all/abc123",
        "https://mail.google.com/other/#all/abc123",
        "http://mail.google.com/mail/#all/abc123",
    ])
    func leavesOtherLinksAlone(_ link: String) throws {
        #expect(!MailLinks.isEmail(try #require(URL(string: link))))
        #expect(MailLinks.split(link).boxes.isEmpty)
    }

    @Test func takesWholeTrailingParagraphsInOrder() {
        let url = Self.gmail
        let text = "Read [the note](\(url)) for the details.  "
        let result = MailLinks.split("\(text)\r\n\r\n- [The note](\(url))\n<\(url)>\n\n+ \(url)\n\n")
        #expect(result.text == text)
        #expect(result.boxes.map(\.label) == ["The note", url, url])
        #expect(result.boxes.map { $0.url.absoluteString } == [url, url, url])
    }

    @Test func aReplyOfOnlyLinksHasNoText() {
        let url = Self.gmail
        let result = MailLinks.split("* [The note](<\(url)>)\n\n\(url)")
        #expect(result.text.isEmpty)
        #expect(result.boxes.count == 2)
    }

    @Test func leavesSixTrailingLinksAsText() {
        let five = Array(repeating: Self.gmail, count: 5).joined(separator: "\n\n")
        #expect(MailLinks.split(five).boxes.count == 5)
        let six = five + "\n" + Self.gmail
        let result = MailLinks.split(six)
        #expect(result.text == six)
        #expect(result.boxes.isEmpty)
    }

    @Test func leavesInlineAndCodeLinksAsText() {
        let url = Self.gmail
        for text in [
            "Read [the note](\(url)).",
            "Read this:\n\(url)",
            "\(url)\n\nMore text",
            "Read this.\n\n\(url)\nMore text",
            "\(url) <\(url)>",
            "[The note](<\(url))",
            "[The note](\(url)>)",
            "> \(url)",
            "`\(url)`",
            "    \(url)",
            "\t\(url)",
            "```markdown\n\n\(url)",
            "```\n\(url)\n```",
            "~~~~\n~~~\n\n\(url)",
            "- ~~~\n\n  \(url)",
        ] {
            let result = MailLinks.split(text)
            #expect(result.text == text)
            #expect(result.boxes.isEmpty, "\(text)")
        }

        let code = "~~~\n\(url)\n~~~"
        let result = MailLinks.split("\(code)\n<\(url)>")
        #expect(result.text == code)
        #expect(result.boxes.count == 1)
    }

    private static let payload = """
    {"account":"example","address":"operator@example.com","thread":"abc123",
     "url":"\(gmail)","subject":"Library visit","target":"abc124","omitted":1,"messages":[
      {"id":"abc123","from":{"name":"Rae Example","address":"rae@example.com"},
       "to":"operator@example.com","cc":"","date":"2026-12-29T11:00:00+01:00","mine":false,
       "snippet":"Here is the list.","html":"<p>Here is the list.</p>","text":null,"styled":true,
       "remote_images":true,"cut":false,"attachments":[{"name":"List.pdf","type":"application/pdf","size":1536}]},
      {"id":"abc124","from":{"name":"","address":"operator@example.com"},
       "to":"rae@example.com","cc":"","date":"2026-12-29T12:00:00+01:00","mine":true,
       "snippet":"Thanks.","html":null,"text":null,"styled":false,"remote_images":false,"cut":true,"attachments":[]}]}
    """

    @Test func decodesBodyMetadataAndNullBodies() throws {
        let mail = try SHAFTJSON.decoder().decode(MailPreview.self, from: Data(Self.payload.utf8))
        #expect(mail.target == "abc124")
        #expect(mail.omitted == 1)
        let first = try #require(mail.messages.first)
        #expect(first.date == SHAFTJSON.parseStamp("2026-12-29T10:00:00Z"))
        #expect(first.from.name == "Rae Example")
        #expect(first.styled && first.remoteImages)
        #expect(first.html == "<p>Here is the list.</p>")
        #expect(first.attachments.first?.size == 1536)
        let target = try #require(mail.messages.last)
        #expect(target.mine && target.cut)
        #expect(target.text == nil && target.html == nil)
    }

    @Test func decodesAPlainTextBody() throws {
        let json = Self.payload.replacingOccurrences(of: #""text":null,"styled":false"#,
                                                       with: #""text":"Thanks.","styled":false"#)
        let mail = try SHAFTJSON.decoder().decode(MailPreview.self, from: Data(json.utf8))
        #expect(mail.messages.last?.text == "Thanks.")
        #expect(mail.messages.last?.html == nil)
    }

    @Test(arguments: [false, true])
    func postsTheOriginalURLAndBriefFlag(brief: Bool) async throws {
        let server = StubServer { _ in .json(200, "{\"mail_preview\":\(Self.payload)}") }
        let url = try #require(URL(string: Self.gmail))
        let mail = try await server.client.mailPreview("example", url: url, brief: brief)
        let request = try #require(server.requests.first)
        #expect(request.method == "POST")
        #expect(request.path == "/app/v1/chat/example/mail-preview")
        #expect(request.header("Content-Type") == "application/json")
        #expect(request.header("Cache-Control") == "no-store")
        #expect(request.json?["url"] as? String == Self.gmail)
        #expect(request.json?["brief"] as? Bool == brief)
        #expect(mail.url == url)
    }

    @Test func distinguishesAnOlderServerFromAMissingEmail() {
        #expect(APIError.http(status: 405, body: "").lacksMailPreview)
        #expect(APIError.http(status: 404, body: "").lacksMailPreview)
    }

    @Test func aMissingEmailDoesNotFallBackToGmail() async throws {
        let server = StubServer { _ in
            .json(404, #"{"error":{"code":"not_found","message":"Email unavailable."}}"#)
        }
        let url = try #require(URL(string: Self.gmail))
        do {
            _ = try await server.client.mailPreview("example", url: url, brief: true)
            Issue.record("Expected an unavailable email")
        } catch let error as APIError {
            #expect(error.code == "not_found")
            #expect(!error.lacksMailPreview)
        }
    }

    /// A subject with a colon was taken for an address, and a box that could not be read was titled only "Email".
    @Test func aBoxKeepsANameWithAColon() throws {
        let url = "https://mail.google.com/mail/?authuser=reader%40example.com#all/abcdef123456"
        for name in ["Re: hello", "Invoice: March", "Invoice:March", "https rollout"] {
            let box = try #require(MailLinks.split("- [\(name)](\(url))").boxes.first)
            #expect(box.name == name)
        }
        for line in [url, "<\(url)>", "[\(url)](\(url))"] {
            let box = try #require(MailLinks.split(line).boxes.first)
            #expect(box.name == nil)
        }
    }

    /// Mail access removed: the boxes on screen are asked for again, whichever device removed it.
    @MainActor @Test func previewsAreForgottenWhenTheMailAccessChanges() {
        let cache = MailPreviewCache.shared
        let instance = "access-\(UUID().uuidString)"
        let start = cache.generation(instance)
        cache.access(instance, "a")
        #expect(cache.generation(instance) == start, "the first word is no change")
        cache.access(instance, "a")
        #expect(cache.generation(instance) == start)
        cache.access(instance, nil)
        #expect(cache.generation(instance) != start)
        let other = "access-\(UUID().uuidString)"
        #expect(cache.generation(other) == [start[0], 0], "another instance keeps its own")
    }
}
