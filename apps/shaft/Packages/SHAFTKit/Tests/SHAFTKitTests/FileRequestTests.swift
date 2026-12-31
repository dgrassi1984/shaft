import Foundation
import Testing
@testable import SHAFTKit

struct FileRequestTests {
    private let origin = URL(string: "https://server.example")!

    private func sent(_ extra: String = "") throws -> SentItem {
        try SHAFTJSON.decoder().decode(SentItem.self, from: Data(("""
            {"key":"s1","file":"q.md","ts":"2026-12-30T11:00:00+01:00","kind":"question","read":false,
             "text":"Sign contract.pdf","attachments":[{"name":"contract.pdf","bytes":1024,"image":false,"text":false,
             "url":"/app/v1/file/message/q.md/0"}]\(extra)}
            """).utf8))
    }

    @Test func pendingReturnedAndDeclinedCardsDecodeAndEncode() throws {
        let pendingJSON = """
            ,"open":true,"file_request":{"state":"pending","kind":"marks","purpose":"signature",
             "note":"Sign at the bottom of page 3","name":"contract.pdf","page_count":5,"pages":[3,5],
             "sha256":"abc123","url_index":0,"returned":null,"signed":null,"said":null}
            """
        let pendingItem = try sent(pendingJSON)
        let pending = try #require(pendingItem.fileRequest)
        #expect(pending.state == "pending")
        #expect(pending.kind == "marks")
        #expect(pending.purpose == "signature")
        #expect(pending.note == "Sign at the bottom of page 3")
        #expect(pending.name == "contract.pdf")
        #expect(pending.pageCount == 5)
        #expect(pending.pages == [3, 5])
        #expect(pending.sha256 == "abc123")
        #expect(pending.urlIndex == 0)
        #expect(pending.returned == nil)
        #expect(pending.signed == nil)
        #expect(pending.said == nil)

        let roundTripped = try SHAFTJSON.decoder().decode(SentItem.self, from: SHAFTJSON.encoder().encode(pendingItem))
        #expect(roundTripped.fileRequest == pending)

        let returnedJSON = """
            ,"open":false,"file_request":{"state":"returned","kind":"marks","purpose":"signature",
             "note":"Sign at the bottom of page 3","name":"contract.pdf","page_count":5,"pages":[3],
             "sha256":"abc123","url_index":0,"returned":"2026-12-30T11:05:00","signed":true,
             "said":"Signed copy sent back."}
            """
        let returned = try #require(try sent(returnedJSON).fileRequest)
        #expect(returned.state == "returned")
        #expect(returned.returned == "2026-12-30T11:05:00")
        #expect(returned.signed == true)
        #expect(returned.said == "Signed copy sent back.")
        #expect(try SHAFTJSON.decoder().decode(FileRequest.self, from: SHAFTJSON.encoder().encode(returned)) == returned)

        let declinedJSON = """
            ,"open":false,"file_request":{"state":"declined","kind":"marks","purpose":"notes",
             "note":"Add comments","name":"draft.pdf","page_count":2,"pages":null,
             "sha256":"def456","url_index":0,"returned":null,"signed":null,"said":"Not now."}
            """
        let declined = try #require(try sent(declinedJSON).fileRequest)
        #expect(declined.state == "declined")
        #expect(declined.purpose == "notes")
        #expect(declined.pages == nil)
        #expect(declined.said == "Not now.")
        #expect(try SHAFTJSON.decoder().decode(FileRequest.self, from: SHAFTJSON.encoder().encode(declined)) == declined)

        // Older servers omit file_request completely.
        #expect(try sent().fileRequest == nil)
    }

    @Test func photoRequestDecodesWithoutPDFFieldsAndIsVisibleOnlyWhilePending() throws {
        let json = """
            ,"open":true,"file_request":{"state":"pending","kind":"photo","aloud":true,"purpose":"Frame the box label",
             "note":"It identifies the box.","name":"","returned":null,"said":null}
            """
        let item = try sent(json)
        let request = try #require(item.fileRequest)
        #expect(request.kind == "photo")
        #expect(request.purpose == "Frame the box label")
        #expect(request.note == "It identifies the box.")
        #expect(request.name == "")
        #expect(request.pages == nil)
        #expect(request.urlIndex == nil)
        let visible = try #require(TalkPhotoRequest(item: .sent(item), since: item.ts.addingTimeInterval(-1)))
        #expect(visible.file == "q.md")
        #expect(visible.instruction == request.purpose)
        #expect(TalkPhotoRequest(item: .sent(item), since: item.ts.addingTimeInterval(1)) == nil)
        var settled = item
        settled.answer = ChoiceAnswer(picked: [0], other: nil, ts: item.ts)
        #expect(TalkPhotoRequest(item: .sent(settled), since: item.ts) == nil)
        settled = item
        for state in ["returned", "declined", "withdrawn", "failed"] {
            settled.fileRequest?.state = state
            #expect(TalkPhotoRequest(item: .sent(settled), since: item.ts) == nil)
        }
        var written = item
        for aloud in [false, nil] {        // from a cycle, or from the reply to a typed message: only its card
            written.fileRequest?.aloud = aloud
            #expect(TalkPhotoRequest(item: .sent(written), since: item.ts) == nil)
            #expect(TalkPhotoRequest(answerable: .sent(written))?.file == "q.md")      // which can be answered
        }
        var closed = item
        closed.open = false
        #expect(TalkPhotoRequest(item: .sent(closed), since: item.ts) == nil)
    }

    /// The device's clock may be off: a talk's requests begin after what the chat showed, on the server's clock.
    @Test func aTalksRequestsBeginAfterWhatTheChatShowed() throws {
        #expect(TalkPhotoRequest.start(in: nil) == nil)
        var feed = try SHAFTJSON.decoder().decode(Feed.self, from: DecodingTests.fixture("idle"))
        let newest = try #require(feed.content?.items.compactMap(\.ts).max())
        let start = try #require(TalkPhotoRequest.start(in: feed))
        #expect(start > newest && start < newest.addingTimeInterval(1))
        feed.content?.items = []
        #expect(TalkPhotoRequest.start(in: feed) == .distantPast)
    }

    @Test func unknownKindAndStateDecodeWithoutFailing() throws {
        let unknownJSON = """
            ,"open":true,"file_request":{"state":"waiting_upload","kind":"photo","note":"Take a picture of the receipt"}
            """
        let request = try #require(try sent(unknownJSON).fileRequest)
        #expect(request.state == "waiting_upload")
        #expect(request.kind == "photo")
        #expect(request.purpose == nil)
        #expect(request.note == "Take a picture of the receipt")
        #expect(request.name == "")
        #expect(request.pageCount == nil)
        #expect(request.pages == nil)
        #expect(request.sha256 == nil)
        #expect(request.urlIndex == nil)
        #expect(request.returned == nil)
        #expect(request.signed == nil)
        #expect(request.said == nil)
        #expect(try SHAFTJSON.decoder().decode(FileRequest.self, from: SHAFTJSON.encoder().encode(request)) == request)
    }

    @Test func mailDraftAttachmentsDecodeAndEncodeSignedStatus() throws {
        let json = """
            {"state":"pending","account":"work","from":"me@example.com","to":"you@example.com","cc":"","bcc":"",
             "subject":"Signed documents","text":"Attached.","formatted":false,
             "attachments":[
               {"name":"contract.pdf","size":1024,"signed":{"state":"signed","at":"2026-12-30T11:05:00"}},
               {"name":"amended.pdf","size":2048,"signed":{"state":"changed"}},
               {"name":"draft.pdf","size":512,"signed":{"state":"unsigned"}},
               {"name":"notes.txt","size":128,"signed":null},
               {"name":"legacy.txt","size":64}
             ],
             "version":"v1","max":50000,"url":null,"sent":null,"how":null}
            """
        let draft = try SHAFTJSON.decoder().decode(MailDraft.self, from: Data(json.utf8))
        #expect(draft.attachments == [
            MailDraftFile(name: "contract.pdf", size: 1024,
                          signed: MailDraftFile.Signed(state: "signed", at: "2026-12-30T11:05:00")),
            MailDraftFile(name: "amended.pdf", size: 2048, signed: MailDraftFile.Signed(state: "changed")),
            MailDraftFile(name: "draft.pdf", size: 512, signed: MailDraftFile.Signed(state: "unsigned")),
            MailDraftFile(name: "notes.txt", size: 128, signed: nil),
            MailDraftFile(name: "legacy.txt", size: 64, signed: nil),
        ])
        let roundTripped = try SHAFTJSON.decoder().decode(MailDraft.self, from: SHAFTJSON.encoder().encode(draft))
        #expect(roundTripped == draft)
    }

    @Test func sendMarkedIncludesCardAndSignedFieldsOnlyWhenSet() async throws {
        let server = StubServer { _ in
            .json(200, """
                {"said":"Signed copy sent back.","chat":"web-1","file":null,
                 "answer":{"picked":[0],"ts":"2026-12-30T11:05:00+01:00"}}
                """)
        }
        let source = "/app/v1/file/message/q.md/0"
        let sha = MarkedPDF.digest(Data("pdf".utf8))

        // Signed answer to a file request card.
        let signedResponse = try await server.client.sendMarked("example", MarkedPDF(
            mid: "m-signed", text: "", cid: "web-1", source: source, sha256: sha,
            pageCount: 2, pages: [1: Data([1])], card: "q.md", signed: true))
        #expect(signedResponse.said == "Signed copy sent back.")
        #expect(signedResponse.answer?.picked == [0])
        let signedRequest = try #require(server.requests.last)
        let signedForm = try ParsedMultipart(body: signedRequest.body,
                                             contentType: try #require(signedRequest.header("Content-Type")))
        #expect(signedForm.field("card") == "q.md")
        #expect(signedForm.field("signed") == "1")

        // Unsigned answer to a file request card omits signed.
        _ = try await server.client.sendMarked("example", MarkedPDF(
            mid: "m-unsigned", text: "", cid: "web-1", source: source, sha256: sha,
            pageCount: 2, pages: [1: Data([1])], card: "q.md", signed: false))
        let unsignedRequest = try #require(server.requests.last)
        let unsignedForm = try ParsedMultipart(body: unsignedRequest.body,
                                               contentType: try #require(unsignedRequest.header("Content-Type")))
        #expect(unsignedForm.field("card") == "q.md")
        #expect(unsignedForm.field("signed") == nil)

        // Ordinary marked PDF omits both card and signed.
        _ = try await server.client.sendMarked("example", MarkedPDF(
            mid: "m-plain", text: "Notes", cid: "web-1", source: "/app/v1/file/chat/web-1/1/0", sha256: sha,
            pageCount: 2, pages: [1: Data([1])]))
        let plainRequest = try #require(server.requests.last)
        let plainForm = try ParsedMultipart(body: plainRequest.body,
                                            contentType: try #require(plainRequest.header("Content-Type")))
        #expect(plainForm.field("card") == nil)
        #expect(plainForm.field("signed") == nil)
    }

    @Test func markDraftMidDiffersBetweenSignedAndUnsignedForSameInk() throws {
        let directory = FileManager.default.temporaryDirectory.appending(path: "marks-signed-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }

        let draft = try MarkDraft(origin: origin, instance: "example", cid: "web-1",
                                  source: "/app/v1/file/message/q.md/0", sha256: "aa", directory: directory)
        let ink = [1: Data([1, 2, 3])]

        let unsignedFirst = try draft.mid(text: "Done", ink: ink, signed: false)
        #expect(try draft.mid(text: "Done", ink: ink, signed: false) == unsignedFirst)

        let signedFirst = try draft.mid(text: "Done", ink: ink, signed: true)
        #expect(signedFirst != unsignedFirst)
        #expect(try draft.mid(text: "Done", ink: ink, signed: true) == signedFirst)
        #expect(try draft.mid(text: "Done", ink: ink, signed: false) != signedFirst)
    }

    /// The card's own record outlived the feed's: a return cancelled in the queue reopened the card with no buttons.
    @Test @MainActor func aSettledFeedReplacesTheLocalRecord() throws {
        let answers = QuestionAnswers()
        answers.recordAnswer(file: "q.md", cid: "web-1", mid: "m-1", said: "Sent.", answer: nil)
        #expect(answers.pending["q.md"] != nil)
        answers.forget(file: "q.md")
        #expect(answers.pending["q.md"] == nil)
        answers.forget(file: "other.md")   // nothing recorded is not an error
    }

    /// A signature kept for a card came back when the same PDF was opened from the closed card, and went out without it.
    @Test func inkForACardStaysWithThatCard() throws {
        let directory = FileManager.default.temporaryDirectory.appending(path: "marks-card-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        func draft(_ card: String?) throws -> MarkDraft {
            try MarkDraft(origin: origin, instance: "example", cid: "web-1", source: "/app/v1/file/message/q.md/0",
                          sha256: "aa", card: card, directory: directory)
        }
        try draft("q.md").save(Data([1]), page: 1)
        #expect(try draft("q.md").load() == [1: Data([1])])
        #expect(try draft(nil).load().isEmpty)
        #expect(try draft("other.md").load().isEmpty)
    }

    @Test @MainActor func recordAnswerSettlesCardWithoutWaitingForFeed() throws {
        let answers = QuestionAnswers()
        let ts = try #require(SHAFTJSON.parseStamp("2026-12-30T11:05:00+01:00"))
        let answer = ChoiceAnswer(picked: [0], other: nil, ts: ts)
        answers.recordAnswer(file: "q.md", cid: "web-1", mid: "m-1", said: "Signed copy sent back.", answer: answer)
        let settled = try #require(answers.pending["q.md"])
        #expect(!settled.sending)
        #expect(settled.error == nil)
        #expect(settled.said == "Signed copy sent back.")
        #expect(settled.answer == answer)
    }
}
