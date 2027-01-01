import Foundation
import Testing
@testable import SHAFTKit

struct APIClientTests {
    @Test func replyIdentitySurvivesPersistenceAndIsSentAsMultipart() async throws {
        var quote = Quote(quote: "Keep this?", answer: "Yes")
        quote.inReplyTo = "stable.md"
        let original = OutgoingMessage(mid: "reply-1", text: "", quotes: [quote])
        let restored = try SHAFTJSON.decoder().decode(OutgoingMessage.self,
                            from: SHAFTJSON.encoder().encode(original))
        #expect(restored.inReplyTo == "stable.md")
        let server = StubServer { _ in .json(200, #"{"said":"sent","chat":"web-1","file":null}"#) }
        _ = try await server.client.send("tundra", restored)
        let request = try #require(server.requests.first)
        let form = try ParsedMultipart(body: request.body, contentType: #require(request.header("Content-Type")))
        #expect(form.field("in_reply_to") == "stable.md")
        let old = try SHAFTJSON.decoder().decode(Quote.self, from: Data(#"{"quote":"old","answer":"","doc":""}"#.utf8))
        #expect(old.inReplyTo == nil)
        let encoded = try #require(JSONSerialization.jsonObject(with: SHAFTJSON.encoder().encode(old)) as? [String: String])
        #expect(encoded == ["quote": "old", "answer": "", "doc": ""])
    }

    @Test func photoReplyTargetSendsWithoutQuoteOrText() async throws {
        let folder = try temporaryFolder("photo-reply")
        defer { try? FileManager.default.removeItem(at: folder) }
        let url = folder.appending(path: "photo.jpg")
        try Data([1, 2, 3]).write(to: url)
        var message = OutgoingMessage(text: "", files: [OutgoingFile(name: "photo.jpg", mimeType: "image/jpeg",
                                                                     fileURL: url)])
        message.replyTarget = "photo-request.md"
        let server = StubServer { _ in
            .json(200, #"{"said":"Photo sent.","chat":"web-1","file":null,"answer":{"picked":[0],"ts":"2026-12-30T11:05:00+01:00"}}"#)
        }
        let answer = try await server.client.send("example", message)
        #expect(answer.answer?.picked == [0])
        let request = try #require(server.requests.first)
        let form = try ParsedMultipart(body: request.body, contentType: #require(request.header("Content-Type")))
        #expect(form.field("in_reply_to") == "photo-request.md")
        #expect(form.field("text") == "")
        #expect(form.field("quotes") == nil)
    }

    static let idle = try! DecodingTests.fixture("idle")
    static let live = try! DecodingTests.fixture("live")
    static let livePartial = try! DecodingTests.fixture("live-partial")

    @Test func everyRequestCarriesTheBearer() async throws {
        let server = StubServer { _ in .json(200, String(decoding: try DecodingTests.fixture("instances"), as: UTF8.self)) }
        _ = try await server.client.instances()
        let request = try #require(server.requests.first)
        #expect(request.header("Authorization") == "Bearer 8c1f4e2a9b07d3e5.s3cret")
        #expect(request.path == "/app/v1/instances")
        #expect(request.method == "GET")
    }

    @Test func addingGoogleUsesTheClientAndAccountRoutes() async throws {
        let server = StubServer { request in
            switch (request.method, request.path) {
            case ("GET", "/app/v1/google/clients"): .json(200, #"{"clients":["corp"]}"#)
            case ("POST", "/app/v1/google/clients"): .json(200, #"{"said":"The Google client is saved."}"#)
            case ("POST", "/app/v1/google/work/login"): .json(200, #"{"url":"https://accounts.google.com/"}"#)
            case ("GET", "/app/v1/google/work/login"):
                .json(200, #"{"state":"done","granted":["gmail.readonly"],"missing":["drive.file"]}"#)
            default: .json(404, "{}")
            }
        }
        let source = #"{"installed":{"client_id":"example","client_secret":"fixture"}}"#
        #expect(try await server.client.googleClients().clients == ["corp"])
        #expect(try await server.client.saveGoogleClient("example", json: source).said == "The Google client is saved.")
        let url = try await server.client.startGoogleLogin("work", address: "wisp@example.com", client: "example")
        #expect(url.host() == "accounts.google.com")
        #expect(try await server.client.googleLogin("work").missing == ["drive.file"])
        _ = try await server.client.startGoogleLogin("work")
        let requests = server.requests
        try #require(requests.count == 5)
        #expect(requests[1].json as? [String: String] == ["client": "example", "json": source])
        #expect(requests[2].json as? [String: String] == ["address": "wisp@example.com", "client": "example"])
        #expect(requests[4].json?.isEmpty == true)
    }

    @Test(arguments: ["cancelled", "done"])
    func cancellingGoogleLoginReportsTheOutcome(state: String) async throws {
        let server = StubServer { _ in
            state == "done" ? .json(200, #"{"state":"done","missing":["drive.file"]}"#)
                : .json(200, #"{"state":"cancelled"}"#)
        }
        let result = try await server.client.cancelGoogleLogin("work")
        #expect(result.state == state)
        #expect(result.missing == (state == "done" ? ["drive.file"] : nil))
        let request = try #require(server.requests.first)
        #expect(request.method == "DELETE")
        #expect(request.path == "/app/v1/google/work/login")
        #expect(request.body.isEmpty)
    }

    @Test func aConditionalListAnswers304AsNotModified() async throws {
        let server = StubServer { request in
            request.header("If-None-Match") == "\"abc\""
                ? .notModified
                : .json(200, String(decoding: try DecodingTests.fixture("instances"), as: UTF8.self),
                        headers: ["ETag": "\"abc\""])
        }
        guard case .value(let list, let etag) = try await server.client.instances() else {
            Issue.record("the first answer is not a value"); return
        }
        #expect(list.instances.map(\.name) == ["wisp"])
        #expect(etag == "\"abc\"")
        guard case .notModified = try await server.client.instances(etag: etag) else {
            Issue.record("a matching ETag did not answer 304"); return
        }
    }

    @Test func aRefusalCarriesTheServersMessage() async throws {
        let server = StubServer { _ in
            .json(409, #"{"error": {"code": "refused", "message": "it is still replying: stop the reply first"}}"#)
        }
        let error = await #expect(throws: APIError.self) { try await server.client.end("tundra", cid: "web-1") }
        #expect(error == .server(status: 409, error: ServerError(code: "refused",
                                                                 message: "it is still replying: stop the reply first")))
        #expect(error?.message == "it is still replying: stop the reply first")
        #expect(error?.isRetryable == false)
    }

    @Test func anUnsavedDocumentsRefusalCarriesTheTokenAndList() async throws {
        let server = StubServer { _ in
            .json(409, """
                {"error":{"code":"unsaved_documents","message":"Some documents would be lost.",
                "token":"0123456789abcdef","documents":[
                    {"path":"plans/a.md","why":"is not in the archive"},
                    {"path":"plans/b.md","why":"has newer edits"}
                ]}}
                """)
        }
        let error = await #expect(throws: APIError.self) { try await server.client.deleteInstance("wisp") }
        var refusal = ServerError(code: "unsaved_documents", message: "Some documents would be lost.")
        refusal.token = "0123456789abcdef"
        refusal.documents = [
            UnsavedDocument(path: "plans/a.md", why: "is not in the archive"),
            UnsavedDocument(path: "plans/b.md", why: "has newer edits"),
        ]
        #expect(error == .server(status: 409, error: refusal))
    }

    @Test func unpairedIsTypedAsUnpaired() async throws {
        let server = StubServer { _ in .json(401, #"{"error": {"code": "unpaired", "message": "Pair this device again."}}"#) }
        let error = await #expect(throws: APIError.self) { _ = try await server.client.chats("tundra") }
        #expect(error?.isUnpaired == true)
        #expect(error?.status == 401)
    }

    @Test func aStaleSaveCarriesShaAndDiff() async throws {
        let server = StubServer { _ in
            .json(409, #"{"error": {"code": "stale", "message": "the document changed", "sha": "abc", "diff": "-a\n+b"}}"#)
        }
        let error = await #expect(throws: APIError.self) {
            _ = try await server.client.saveDoc("tundra", path: "a.md", text: "x", sha: "old")
        }
        guard case .server(_, let body) = error else { Issue.record("not a server error"); return }
        #expect(body.sha == "abc")
        #expect(body.diff == "-a\n+b")
        let request = try #require(server.requests.first?.json)
        #expect(request["path"] as? String == "a.md")
        #expect(request["sha"] as? String == "old")
    }

    @Test func anErrorWithoutTheJSONBodyKeepsItsStatusAndText() async throws {
        let server = StubServer { _ in StubServer.Response(status: 502, headers: ["Content-Type": "text/html"],
                                                           body: Data("<html>Bad Gateway</html>".utf8)) }
        let error = await #expect(throws: APIError.self) { _ = try await server.client.pushStatus() }
        #expect(error == .http(status: 502, body: "<html>Bad Gateway</html>"))
        #expect(error?.isRetryable == true)
    }

    @Test func aNetworkFailureIsATransportError() async throws {
        let server = StubServer { _ in throw StubServer.NetworkDown() }
        let error = await #expect(throws: APIError.self) { _ = try await server.client.pushLatest() }
        guard case .transport = error else { Issue.record("not a transport error: \(String(describing: error))"); return }
        #expect(error?.isRetryable == true)
    }

    @Test func latestWithoutAnInstanceOmitsTheQuery() async throws {
        let server = StubServer { _ in .json(200, #"{"events": [], "badge": 0}"#) }
        _ = try await server.client.pushLatest()
        let request = try #require(server.requests.first)
        #expect(request.path == "/app/v1/push/latest")
        #expect(request.url.query == nil)
    }

    @Test func anAnswerThatBreaksTheContractIsADecodingError() async throws {
        let server = StubServer { _ in .json(200, #"{"chats": [{"id": "web-1"}]}"#) }
        let error = await #expect(throws: APIError.self) { _ = try await server.client.chats("tundra") }
        guard case .decoding(let path, _) = error else { Issue.record("not a decoding error"); return }
        #expect(path == "/app/v1/chats/tundra")
    }

    @Test func aSendIsMultipartWithItsFieldsAndFiles() async throws {
        let folder = FileManager.default.temporaryDirectory.appending(path: "shaft-send-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        let png = folder.appending(path: "ci-run.png")
        let bytes = Data([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A, 0x00, 0xFF])
        try bytes.write(to: png)

        let server = StubServer { _ in
            .json(200, #"{"said": "sent to tundra · answers its question", "chat": "web-3f9a1c0d7e2b4a65", "file": null}"#)
        }
        var photo = OutgoingFile(name: "ci-run.png", mimeType: "image/png", fileURL: png)
        photo.photoCodes = [PhotoCode(type: "QR", value: "example")]
        let first = OutgoingFile(name: "first.bin", mimeType: "application/octet-stream", fileURL: png)
        let message = OutgoingMessage(
            mid: "0b8e6c3a-5d1f-4c2e-9a7b-2f4d6e8a1c3b", text: "Rerun it", mode: .queue,
            quotes: [Quote(quote: "Should the nightly report keep the per-account lines?", answer: "Yes")],
            files: [first, photo])
        let answer = try await server.client.send("tundra", message)
        #expect(answer.said == "sent to tundra · answers its question")

        let request = try #require(server.requests.first)
        #expect(request.method == "POST")
        #expect(request.path == "/app/v1/chat/tundra/send")
        let contentType = try #require(request.header("Content-Type"))
        #expect(contentType.hasPrefix("multipart/form-data; boundary="))
        let form = try ParsedMultipart(body: request.body, contentType: contentType)
        #expect(form.field("text") == "Rerun it")
        #expect(form.field("mid") == "0b8e6c3a-5d1f-4c2e-9a7b-2f4d6e8a1c3b")
        #expect(form.field("mode") == "queue")
        #expect(form.field("retry_of") == nil)
        #expect(form.field("in_reply_to") == nil)
        let quotes = try JSONSerialization.jsonObject(with: Data(try #require(form.field("quotes")).utf8)) as? [[String: String]]
        #expect(quotes == [["quote": "Should the nightly report keep the per-account lines?", "answer": "Yes", "doc": ""]])
        struct Reading: Decodable, Equatable { let j: Int; let type: String; let value: String }
        let codes = try #require(form.field("codes"))
        #expect(try JSONDecoder().decode([Reading].self, from: Data(codes.utf8)) ==
                [Reading(j: 1, type: "QR", value: "example")])
        #expect(form.parts.compactMap(\.filename) == ["first.bin", "ci-run.png"])
        let file = try #require(form.parts.first { $0.filename == "ci-run.png" })
        #expect(file.contentType == "image/png")
        #expect(file.data == bytes)
    }

    @Test func aSendWithoutQuotesOmitsThemAndARetryCarriesRetryOf() async throws {
        let server = StubServer { _ in .json(200, #"{"said": "sent to tundra", "chat": "web-1", "file": null}"#) }
        _ = try await server.client.send("tundra", OutgoingMessage(mid: "m-1", text: "Rerun the report for October.",
                                                                    retryOf: 3))
        let request = try #require(server.requests.first)
        let form = try ParsedMultipart(body: request.body, contentType: try #require(request.header("Content-Type")))
        #expect(form.field("quotes") == nil)
        #expect(form.field("codes") == nil)
        #expect(form.field("retry_of") == "3")
        #expect(form.field("mode") == "now")
    }

    @Test func aFileDownloadKeepsItsNameAndType() async throws {
        let server = StubServer { _ in
            StubServer.Response(status: 200, headers: ["Content-Type": "application/octet-stream",
                                                       "Content-Disposition": "attachment; filename*=UTF-8''r%C3%A9sum%C3%A9.pdf"],
                                body: Data("%PDF".utf8))
        }
        let file = try await server.client.download("/app/v1/file/message/20261103-140230-118204-from-tundra.md/0")
        #expect(file.data == Data("%PDF".utf8))
        #expect(file.filename == "résumé.pdf")
        #expect(file.mimeType == "application/octet-stream")
        let request = try #require(server.requests.first)
        #expect(request.path == "/app/v1/file/message/20261103-140230-118204-from-tundra.md/0")
        #expect(request.header("Authorization") == "Bearer 8c1f4e2a9b07d3e5.s3cret")
    }

    @Test func attachmentDownloadToFileWritesTheBytesAndSendsTheBearer() async throws {
        let bytes = Data([0, 1, 2, 255])
        let server = StubServer { _ in .data(bytes) }
        let destination = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: destination) }
        try await server.client.download("/file", to: destination)
        #expect(try Data(contentsOf: destination) == bytes)
        let request = try #require(server.requests.first)
        #expect(request.path == "/file")
        #expect(request.header("Authorization") == server.credential.bearer)
        #expect(request.timeout == 300)
    }

    @Test func attachmentDownloadToFileRefusesAnotherOriginBeforeSendingARequest() async throws {
        let server = StubServer { _ in .data(Data()) }
        let foreign = StubServer { _ in .data(Data()) }
        let destination = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: destination) }
        do {
            try await server.client.download(foreign.baseURL.appending(path: "file").absoluteString, to: destination)
            Issue.record("Expected an origin refusal")
        } catch APIError.decoding(_, let message) {
            #expect(message.contains("outside the paired server origin"))
        }
        #expect(foreign.requests.isEmpty)
        #expect(server.requests.isEmpty)
        #expect(!FileManager.default.fileExists(atPath: destination.path))
    }

    @Test func attachmentDownloadToFilePreservesTheServerError() async throws {
        let server = StubServer { _ in
            .json(404, #"{"error":{"code":"not_found","message":"The attachment is gone."}}"#)
        }
        let destination = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: destination) }
        do {
            try await server.client.download("/file", to: destination)
            Issue.record("Expected a server error")
        } catch let error as APIError {
            #expect(error.status == 404)
            #expect(error.code == "not_found")
            #expect(error.message == "The attachment is gone.")
        }
        #expect(server.requests.count == 1)
        #expect(!FileManager.default.fileExists(atPath: destination.path))
    }

    @Test func anInstanceFilePathIsEncodedAsOneQueryValueAndEachOpenFetchesIt() async throws {
        let server = StubServer { _ in
            .init(status: 200, headers: ["Content-Type": "application/octet-stream"], body: Data("sample".utf8))
        }
        let path = "notes/private/café + tea & cake.txt"
        let client = server.client
        let first = try await client.instanceFile("tundra", path: path)
        let second = try await client.instanceFile("tundra", path: path)
        #expect(first.data == Data("sample".utf8))
        #expect(second == first)
        #expect(server.requests.count == 2)
        let request = try #require(server.requests.first)
        #expect(request.path == "/app/v1/file/instance/tundra")
        #expect(request.query("path") == path)
        #expect(request.url.absoluteString.contains("caf%C3%A9%20%2B%20tea%20%26%20cake.txt"))
        #expect(request.header("Authorization") == "Bearer 8c1f4e2a9b07d3e5.s3cret")
    }

    @Test func aDocumentPathWithAPlusIsEncoded() async throws {
        let server = StubServer { _ in .json(404, #"{"error": {"code": "not_found", "message": "no such document"}}"#) }
        _ = try? await server.client.doc("tundra", path: "c++ notes.md")
        let request = try #require(server.requests.first)
        #expect(request.query("path") == "c++ notes.md")
        #expect(request.url.absoluteString.contains("c%2B%2B"))
    }

    @Test func pairingPostsTheLinkToItsServerWithoutABearer() async throws {
        let server = StubServer { _ in
            .json(200, #"{"device": "8c1f4e2a9b07d3e5", "secret": "kP0v", "name": "iphone-app", "login": "operator@example.com"}"#)
        }
        let store = MemoryCredentialStore()
        let pasted = "  https://\(server.host):8444/pair?t=Zq3tok \n"
        let credential = try await PairingStore(store: store, session: server.session).pair(pasted: pasted, platform: "ios")
        #expect(credential.baseURL.absoluteString == "https://\(server.host):8444")
        #expect(credential.bearer == "Bearer 8c1f4e2a9b07d3e5.kP0v")
        #expect(try store.load() == credential)
        let request = try #require(server.requests.first)
        #expect(request.path == "/app/v1/pair")
        #expect(request.header("Authorization") == nil)
        #expect(request.json?["link"] as? String == "https://\(server.host):8444/pair?t=Zq3tok")
        #expect(request.json?["platform"] as? String == "ios")
    }
}

struct PairingLinkTests {
    @Test func theBaseIsEverythingBeforePair() throws {
        let link = try PairingLink("https://mac.tail1234.ts.net:8444/pair?t=Zq3abc")
        #expect(link.baseURL.absoluteString == "https://mac.tail1234.ts.net:8444")
        #expect(link.token == "Zq3abc")
    }

    @Test func aLinkWithoutATokenOrNotAPairingLinkIsRefused() {
        #expect(throws: APIError.self) { try PairingLink("https://mac.tail1234.ts.net:8444/pair") }
        #expect(throws: APIError.self) { try PairingLink("https://mac.tail1234.ts.net:8444/chat?t=x") }
        #expect(throws: APIError.self) { try PairingLink("tundra") }
    }
}
