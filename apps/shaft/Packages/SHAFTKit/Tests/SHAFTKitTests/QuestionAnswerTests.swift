import Foundation
import Testing
@testable import SHAFTKit

struct QuestionAnswerTests {
    static let answerJSON = #"{"picked":[0],"other":"Later","ts":"2026-11-03T14:02:11+01:00"}"#
    static let responseJSON = #"{"said":"answered","answer":\#(answerJSON)}"#
    static let choices = Choices(options: [ChoiceOption(label: "Now", detail: "Today"),
                                          ChoiceOption(label: "Wait", detail: nil)], multiple: false)

    private func sentObject() throws -> [String: Any] {
        let feed = try #require(JSONSerialization.jsonObject(with: DecodingTests.fixture("sent")) as? [String: Any])
        let items = try #require(feed["items"] as? [[String: Any]])
        return try #require(items.first { $0["type"] as? String == "sent" })
    }

    /// Bug (#689), seen on the simulator: in Main the feed showed the card answered before the request had returned, and
    /// Talk never spoke the reply. It follows once the request returns, not before: the reply may not exist yet.
    @Test func anAnswerGivenInTalkStartsAReplyWhenItsRequestReturns() {
        func starts(_ entry: QuestionAnswers.Pending?) -> [Bool] {
            [true, false].map { QuestionAnswers.startsReply(entry, main: $0) }
        }
        var request = ChoiceAnswerRequest(cid: "from", file: "q.md", picked: [0], other: nil)
        #expect(starts(nil) == [false, true])                                       // answered on another device
        #expect(starts(.init(request: request, sending: false)) == [false, true])   // from the chat, Talk closed
        request.voice = true
        var entry = QuestionAnswers.Pending(request: request, sending: true)
        #expect(starts(entry) == [false, false])
        entry.sending = false
        entry.said = "sent"
        #expect(starts(entry) == [true, true])
        entry.said = nil
        entry.error = .transport(code: -1, message: "lost")
        #expect(starts(entry) == [true, true])                                      // it got there all the same
        entry.error = .server(status: 409, error: ServerError(code: "answered", message: "Already answered."))
        #expect(starts(entry) == [false, false])
        entry.error = nil
        entry.elsewhere = true                                                      // told so by a success
        #expect(starts(entry) == [false, false])
    }

    @Test func choicesAnswerAndOpenDecodeWithStampedDates() throws {
        var object = try sentObject()
        object["choices"] = try JSONSerialization.jsonObject(with: SHAFTJSON.encoder().encode(Self.choices))
        object["answer"] = try JSONSerialization.jsonObject(with: Data(Self.answerJSON.utf8))
        object["open"] = true
        let item = try SHAFTJSON.decoder().decode(SentItem.self, from: JSONSerialization.data(withJSONObject: object))
        #expect(item.choices == Self.choices)
        #expect(item.answer?.picked == [0])
        #expect(item.answer?.other == "Later")
        #expect(item.answer?.text == nil)
        #expect(item.answer?.ts == SHAFTJSON.parseStamp("2026-11-03T13:02:11Z"))
        #expect(item.open)
        #expect(item.answer?.summary(in: Self.choices) == "Now; Other: Later")
    }

    @Test func anOlderServerAndNullFieldsStillDecode() throws {
        var object = try sentObject()
        for key in ["choices", "answer", "open", "draft", "mail_draft"] { object.removeValue(forKey: key) }
        let old = try SHAFTJSON.decoder().decode(SentItem.self, from: JSONSerialization.data(withJSONObject: object))
        #expect(old.choices == nil && old.answer == nil && !old.open && old.draft == nil && old.mailDraft == nil)
        object["choices"] = NSNull()
        object["answer"] = NSNull()
        object["draft"] = NSNull()
        object["mail_draft"] = NSNull()
        object["open"] = false
        let current = try SHAFTJSON.decoder().decode(SentItem.self, from: JSONSerialization.data(withJSONObject: object))
        #expect(current.choices == nil && current.answer == nil && !current.open && current.draft == nil && current.mailDraft == nil)
    }

    @Test func messageDraftAndEditedAnswerDecode() throws {
        var object = try sentObject()
        object["draft"] = ["app": "gchat", "label": "Project room", "text": "Draft\nmessage",
                           "signature": "[Sent by Wisp]", "max": 4000]
        object["answer"] = try JSONSerialization.jsonObject(with: Data(
            #"{"picked":[0],"text":"Edited\nmessage","ts":"2026-11-03T14:02:11+01:00"}"#.utf8))
        let item = try SHAFTJSON.decoder().decode(SentItem.self, from: JSONSerialization.data(withJSONObject: object))
        #expect(item.draft == MessageDraft(app: "gchat", label: "Project room", text: "Draft\nmessage",
                                           signature: "[Sent by Wisp]", max: 4000))
        #expect(item.answer?.text == "Edited\nmessage")
        var draft = try #require(object["draft"] as? [String: Any])
        draft["signature"] = NSNull()
        object["draft"] = draft
        let unsigned = try SHAFTJSON.decoder().decode(SentItem.self, from: JSONSerialization.data(withJSONObject: object))
        #expect(unsigned.draft?.signature == nil)
    }

    private static let mailJSON = """
        {"state":"pending","account":"work","from":"me@example.com","to":"you@example.com","cc":"","bcc":"",
         "subject":"Hello","text":"Draft","formatted":true,"attachments":[{"name":"note.txt","size":12}],
         "version":"v1","max":50000,"url":"https://mail.google.com/","sent":null,"how":null}
        """

    private func mailDraft() throws -> MailDraft {
        try SHAFTJSON.decoder().decode(MailDraft.self, from: Data(Self.mailJSON.utf8))
    }

    @Test func mailDraftReplySignalsSaveSupport() throws {
        let legacy = try mailDraft()
        #expect(legacy.reply == nil && !legacy.savesEdits)
        var object = try #require(JSONSerialization.jsonObject(with: Data(Self.mailJSON.utf8)) as? [String: Any])
        for reply in [false, true] {
            object["reply"] = reply
            let draft = try SHAFTJSON.decoder().decode(MailDraft.self, from: JSONSerialization.data(withJSONObject: object))
            #expect(draft.reply == reply && draft.savesEdits)
        }
    }

    @Test func mailDraftDecodesAndRefreshPostsFile() async throws {
        var object = try sentObject()
        object["mail_draft"] = try JSONSerialization.jsonObject(with: Data(Self.mailJSON.utf8))
        let item = try SHAFTJSON.decoder().decode(SentItem.self, from: JSONSerialization.data(withJSONObject: object))
        let draft = try #require(item.mailDraft)
        let expected = try mailDraft()
        #expect(draft == expected)
        #expect(draft.from == "me@example.com")
        #expect(draft.to == "you@example.com")
        #expect(draft.version == "v1")
        #expect(draft.attachments == [MailDraftFile(name: "note.txt", size: 12)])
        #expect(draft.formatted && draft.sent == nil && draft.how == nil)

        let server = StubServer { _ in .json(200, "{\"mail_draft\":\(Self.mailJSON)}") }
        let refreshed = try await server.client.refreshMailDraft("tundra", file: "q.md")
        #expect(refreshed == draft)
        let request = try #require(server.requests.first)
        #expect(request.path == "/app/v1/chat/tundra/mail-draft")
        #expect(request.method == "POST")
        #expect(request.json?["file"] as? String == "q.md")
    }

    /// 2027-01-02: Send waited for dictation and then read the whole edit again, so an address or a subject that iOS
    /// corrected after the tap went out.
    @Test func aMailGoesWithTheAddressesAndSubjectReadAtSend() throws {
        var atSend = MailEdit(from: try mailDraft())
        atSend.to = "teh@example.com"
        atSend.cc = "copy@example.com"
        atSend.bcc = "blind@example.com"
        atSend.subject = "Teh plan"
        atSend.text = "See you"

        var later = atSend
        later.version = "v2"
        later.to = "the@example.com"
        later.cc = "Copy@example.com"
        later.bcc = "Blind@example.com"
        later.subject = "The plan"
        later.text = "See you on Monday"

        var expected = atSend
        expected.text = "See you on Monday"
        #expect(atSend.finished(by: later) == expected)
        #expect(atSend.finished(by: atSend) == atSend)
    }

    @Test @MainActor func failedMailSendCanBeEditedAndSentAgain() async throws {
        let server = StubServer { _ in .json(409, #"{"error":{"code":"changed","message":"Changed in Gmail"}}"#) }
        let model = QuestionAnswers()
        var draft = try mailDraft()
        var edit = MailEdit(from: draft)
        edit.text = "My edit"
        edit.cc = "copy@example.com"
        model.mailEdits["q.md"] = edit
        await model.send(file: "q.md", cid: "from", picked: [0], other: nil, mail: edit,
                         instance: "tundra", client: server.client)
        let failed = try #require(model.pending["q.md"])
        #expect(failed.error?.code == "changed")
        #expect(failed.error?.message == "Changed in Gmail")
        #expect(model.mailEdits["q.md"] == edit)
        let body = try #require(server.requests.first?.json?["mail"] as? [String: String])
        #expect(body == ["version": "v1", "to": draft.to, "cc": edit.cc, "bcc": "", "subject": draft.subject, "text": edit.text])

        draft.version = "v2"
        model.reconcileMail(file: "q.md", draft: draft)
        #expect(QuestionAnswers.mailConflict(model.mailEdits["q.md"], draft: draft) == .conflict)
        model.keepMine(file: "q.md", draft: draft)
        var again = try #require(model.mailEdits["q.md"])
        #expect(again.version == "v2")
        #expect(again.text == edit.text)
        again.subject = "Changed subject"
        model.mailEdits["q.md"] = again
        server.setAnswer { _ in .json(200, Self.responseJSON) }
        await model.send(file: "q.md", cid: "from", picked: [0], other: nil, mail: again,
                         instance: "tundra", client: server.client)
        #expect(server.requests.count == 2)
        #expect(model.pending["q.md"]?.request.mid != failed.request.mid)
        #expect(model.pending["q.md"]?.request.mail == again)
        #expect(server.requests.last?.json?["mail"] as? [String: String] ==
                ["version": "v2", "to": draft.to, "cc": edit.cc, "bcc": "", "subject": again.subject, "text": edit.text])
        #expect(model.mailEdits["q.md"] == nil)
    }

    @Test @MainActor func mailConflictResolution() throws {
        let model = QuestionAnswers()
        var draft = try mailDraft()
        var edit = MailEdit(from: draft)
        #expect(QuestionAnswers.mailConflict(nil, draft: draft) == .none)
        #expect(QuestionAnswers.mailConflict(edit, draft: draft) == .none)
        edit.subject = "Mine"
        model.mailEdits["q.md"] = edit
        draft.version = "v2"
        #expect(QuestionAnswers.mailConflict(edit, draft: draft) == .conflict)
        model.useGmailVersion(file: "q.md")
        #expect(model.mailEdits["q.md"] == nil)

        draft.subject = edit.subject
        model.mailEdits["q.md"] = edit
        #expect(QuestionAnswers.mailConflict(edit, draft: draft) == .none)
        model.reconcileMail(file: "q.md", draft: draft)
        #expect(model.mailEdits["q.md"] == nil)
    }

    @Test @MainActor func feedReconcilesMailEditsWithoutOtherPendingAnswers() throws {
        let folder = try temporaryFolder("mail-edits")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { _ in .notModified }
        let store = try StoresTests().makeStore(server, folder: folder)
        let chat = store.chat("tundra")
        var draft = try mailDraft()
        var edit = MailEdit(from: draft)
        edit.text = "My edit"
        chat.questionAnswers.mailEdits["q.md"] = edit
        draft.version = "v2"

        var feed = try SHAFTJSON.decoder().decode(Feed.self, from: DecodingTests.fixture("sent"))
        var item = try SHAFTJSON.decoder().decode(SentItem.self, from: JSONSerialization.data(withJSONObject: sentObject()))
        item.file = "q.md"
        item.answer = nil
        item.mailDraft = draft
        feed.content?.items = [.sent(item)]
        chat.apply(.feed(feed))
        #expect(chat.questionAnswers.mailEdits["q.md"] == edit)

        draft.text = edit.text
        item.mailDraft = draft
        feed.content?.items = [.sent(item)]
        chat.apply(.feed(feed))
        #expect(chat.questionAnswers.mailEdits["q.md"] == nil)
    }

    @Test func mailValidityRequiresARecipientAndCountsUnicodeScalars() throws {
        var edit = MailEdit(from: try mailDraft())
        edit.text = ""
        #expect(QuestionAnswers.validMail(edit, max: 0))
        edit.to = " \n"
        #expect(!QuestionAnswers.validMail(edit, max: 0))
        edit.to = ", ;"
        #expect(!QuestionAnswers.validMail(edit, max: 0))
        edit.cc = "copy@example.com"
        #expect(QuestionAnswers.validMail(edit, max: 0))
        edit.cc = ""
        edit.bcc = "blind@example.com"
        edit.text = "🇮🇹"
        #expect(QuestionAnswers.validMail(edit, max: 2))
        #expect(!QuestionAnswers.validMail(edit, max: 1))
    }

    @Test func mailAddressesFollowTheServerParser() {
        let valid = #"""
             anna@example.com,, Bea Cole <bea@example.com>;
            "Doe, Jane; \"JJ\"" <jane@example.com>
            """#
        #expect(QuestionAnswers.invalidMailAddress(valid) == nil)
        #expect(QuestionAnswers.invalidMailAddress(" ,;\n ") == nil)
        #expect(QuestionAnswers.invalidMailAddress("anna@example.com; <bad,inside@example.com>, last") == "<bad,inside@example.com>")
        #expect(QuestionAnswers.invalidMailAddress("anna@example.com; anna\nlast") == "anna")
    }

    @Test(arguments: [
        "anna", "anna@example", "anna@example.com bea@example.com", "<anna@example.com",
        "Anna <anna@example.com> Bea", "è@example.com", "undisclosed-recipients:;", "anna..b@example.com",
        "\"Anna\tB\" <anna@example.com>"
    ])
    func mailAddressesRejectTheFirstInvalidPiece(input: String) {
        let expected = input == "undisclosed-recipients:;" ? "undisclosed-recipients:" : input
        #expect(QuestionAnswers.invalidMailAddress(input) == expected)
    }

    @Test func mailAddressErrorsOnlyReportChangedRecipientFields() throws {
        var draft = try mailDraft()
        draft.to = "undisclosed-recipients:;"
        var edit = MailEdit(from: draft)
        edit.subject = "Updated subject"
        edit.cc = "anna"
        edit.bcc = "bea"
        #expect(QuestionAnswers.mailAddressErrors(edit, draft: draft) == [\.cc: "anna", \.bcc: "bea"])
        edit.cc = ""
        edit.bcc = "bea@example.com"
        #expect(QuestionAnswers.mailAddressErrors(edit, draft: draft).isEmpty)
    }

    /// Bug, 2026-12-30: Return after an address on the iPhone added nothing, and the next address joined the last one.
    @Test func returnAfterAnAddressEndsItOnce() {
        #expect(QuestionAnswers.endingAddress("a@example.com") == "a@example.com, ")
        #expect(QuestionAnswers.endingAddress("a@example.com\n") == "a@example.com, ")
        #expect(QuestionAnswers.endingAddress("a@example.com, ") == "a@example.com, ")
        #expect(QuestionAnswers.endingAddress("a@example.com;") == "a@example.com;")
        #expect(QuestionAnswers.endingAddress("") == "")
    }

    @Test func mailSubjectComparisonIgnoresCaseWhitespaceAndLeadingPrefixes() {
        #expect(QuestionAnswers.mailSubjectsMatch(" \tRe: fWd: FW : Project\n  Update ", "project update"))
        #expect(QuestionAnswers.mailSubjectsMatch("Fwd: Re:", "  "))
        #expect(!QuestionAnswers.mailSubjectsMatch("Re: Project Status", "Project Update"))
        #expect(!QuestionAnswers.mailSubjectsMatch("Project Re: Update", "Project Update"))
    }

    @Test @MainActor func dontSendWithMailEditsPostsTheWholeDraft() async throws {
        let server = StubServer { _ in
            .json(200, #"{"said":"answered","answer":{"picked":[1],"ts":"2026-11-03T14:02:11+01:00"}}"#)
        }
        let model = QuestionAnswers()
        var edit = MailEdit(from: try mailDraft())
        edit.to = ""
        edit.subject = "New subject"
        edit.text = "My edit"
        await model.send(file: "q.md", cid: "from", picked: [1], other: nil, mail: edit, isDraft: true,
                         instance: "example", client: server.client)
        let body = try #require(server.requests.first?.json)
        #expect(body["picked"] as? [Int] == [1])
        let mail = try #require(body["mail"])
        let sent = try SHAFTJSON.decoder().decode(MailEdit.self, from: JSONSerialization.data(withJSONObject: mail))
        #expect(sent == edit)
    }

    @Test func answerPostsJSONToTheInstanceWithTheDisplayedCID() async throws {
        let server = StubServer { _ in .json(200, Self.responseJSON) }
        let response = try await server.client.answer("tundra", ChoiceAnswerRequest(
            cid: "from", file: "question one.md", picked: [1, 0], other: "Later", mid: "answer-1"))
        #expect(response.said == "answered")
        #expect(response.answer.picked == [0])
        let request = try #require(server.requests.first)
        #expect(request.path == "/app/v1/chat/tundra/answer")
        #expect(request.method == "POST")
        #expect(request.header("Content-Type") == "application/json")
        let body = try #require(request.json)
        #expect(body.count == 6)
        #expect(body["text"] == nil)
        #expect(body["mail"] == nil)
        #expect(body["cid"] as? String == "from")
        #expect(body["file"] as? String == "question one.md")
        #expect(body["picked"] as? [Int] == [0, 1])
        #expect(body["other"] as? String == "Later")
        #expect(body["mid"] as? String == "answer-1")
        let surfaceData = try JSONSerialization.data(withJSONObject: try #require(body["surface"]))
        #expect(try SHAFTJSON.decoder().decode(MessageSurface.self, from: surfaceData) == .device)
    }

    @Test func draftAnswerPostsText() async throws {
        let server = StubServer { _ in .json(200, Self.responseJSON) }
        _ = try await server.client.answer("tundra", ChoiceAnswerRequest(
            cid: "from", file: "q.md", picked: [0], other: nil, text: "My edit\n", mid: "answer-1"))
        let body = try #require(server.requests.first?.json)
        #expect(body["text"] as? String == "My edit\n")
        #expect(body["picked"] as? [Int] == [0])
    }

    @Test(arguments: [(409, "answered"), (400, "bad_answer"), (404, "not_found")])
    func refusalsRetainStatusCodeMessageAndExistingAnswer(status: Int, code: String) async throws {
        let server = StubServer { _ in
            .json(status, #"{"error":{"code":"\#(code)","message":"Cannot answer","answer":\#(status == 409 ? Self.answerJSON : "null")}}"#)
        }
        let error = await #expect(throws: APIError.self) {
            try await server.client.answer("tundra", ChoiceAnswerRequest(cid: "web-1", file: "q.md", picked: [0], other: nil))
        }
        #expect(error?.status == status)
        #expect(error?.code == code)
        #expect(error?.message == "Cannot answer")
        guard case .server(_, let body) = error else { Issue.record("Missing server error"); return }
        #expect(body.answer?.picked == (status == 409 ? [0] : nil))
    }

    @Test @MainActor func failedSubmissionRetriesItsFrozenBodyAndMid() async throws {
        let server = StubServer { _ in throw StubServer.NetworkDown() }
        let model = QuestionAnswers()
        await model.send(file: "q.md", cid: "web-1", picked: [0], other: nil, instance: "tundra", client: server.client)
        let failed = try #require(model.pending["q.md"])
        #expect(!failed.sending)
        #expect(failed.error != nil)
        #expect(!failed.request.mid.isEmpty)
        await model.send(file: "q.md", cid: "web-1", picked: [1], other: "Changed", instance: "tundra", client: server.client)
        #expect(server.requests.count == 1)
        #expect(model.pending["q.md"] == failed)
        server.setAnswer { _ in .json(200, Self.responseJSON) }
        await model.retry(file: "q.md", instance: "tundra", client: server.client)
        #expect(server.requests.count == 2)
        #expect(server.requests.first?.body == server.requests.last?.body)
        #expect(model.pending["q.md"]?.answer?.picked == [0])
        #expect(model.pending["q.md"]?.error == nil)
        #expect(model.pending["q.md"]?.sending == false)
        await model.retry(file: "q.md", instance: "tundra", client: server.client)
        #expect(server.requests.count == 2)
    }

    @Test(arguments: [true, false])
    @MainActor func failedDraftCanBeSentAgainWithEditedText(firstSend: Bool) async throws {
        let server = StubServer { _ in throw StubServer.NetworkDown() }
        let model = QuestionAnswers()
        model.edits["q.md"] = "First edit"
        await model.send(file: "q.md", cid: "from", picked: [firstSend ? 0 : 1], other: nil,
                         text: firstSend ? "First edit" : nil, isDraft: true, instance: "tundra", client: server.client)
        let failed = try #require(model.pending["q.md"])
        #expect(failed.error != nil)
        #expect(model.edits["q.md"] == "First edit")
        #expect(server.requests.first?.json?["text"] as? String == (firstSend ? "First edit" : nil))

        let gate = AnswerGate()
        server.setAnswer { _ in
            var response = StubServer.Response.json(200, #"{"said":"answered","answer":{"picked":[0],"text":"Second edit","ts":"2026-11-03T14:02:11+01:00"}}"#)
            response.beforeReply = { await gate.wait() }
            return response
        }
        model.edits["q.md"] = "Second edit"
        var finished = false
        let task = Task {
            await model.send(file: "q.md", cid: "from", picked: [0], other: nil,
                             text: "Second edit", instance: "tundra", client: server.client)
            finished = true
        }
        while model.pending["q.md"]?.sending != true && !finished { await Task.yield() }
        let sending = try #require(model.pending["q.md"])
        #expect(sending.sending)
        #expect(sending.request.mid != failed.request.mid)
        #expect(sending.request.text == "Second edit")

        await model.send(file: "q.md", cid: "from", picked: [1], other: nil,
                         isDraft: true, instance: "tundra", client: server.client)
        #expect(model.pending["q.md"]?.request == sending.request)
        await gate.release()
        await task.value
        #expect(server.requests.count == 2)
        #expect(server.requests.last?.json?["text"] as? String == "Second edit")
        #expect(model.pending["q.md"]?.answer?.text == "Second edit")
        #expect(model.edits["q.md"] == nil)
        await model.send(file: "q.md", cid: "from", picked: [0], other: nil,
                         text: "Third edit", instance: "tundra", client: server.client)
        #expect(server.requests.count == 2)
    }

    @Test @MainActor func answerFromFeedClearsEdits() throws {
        let folder = try temporaryFolder("question-edits")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { _ in .notModified }
        let store = try StoresTests().makeStore(server, folder: folder)
        let chat = store.chat("tundra")
        chat.questionAnswers.edits = ["q.md": "An edit", "other.md": "Keep this"]
        let mail = MailEdit(from: try mailDraft())
        chat.questionAnswers.mailEdits = ["q.md": mail, "other.md": mail]
        var feed = try SHAFTJSON.decoder().decode(Feed.self, from: DecodingTests.fixture("sent"))
        var item = try SHAFTJSON.decoder().decode(SentItem.self, from: JSONSerialization.data(withJSONObject: sentObject()))
        item.file = "q.md"
        item.answer = try SHAFTJSON.decoder().decode(ChoiceAnswer.self, from: Data(Self.answerJSON.utf8))
        feed.content?.items = [.sent(item)]
        chat.apply(.feed(feed))
        #expect(chat.questionAnswers.edits == ["other.md": "Keep this"])
        #expect(chat.questionAnswers.mailEdits == ["other.md": mail])
    }

    @Test func draftValidityCountsUnicodeScalars() {
        #expect(!QuestionAnswers.validDraft(text: " \n", max: 4000))
        #expect(QuestionAnswers.validDraft(text: " 🇮🇹 ", max: 4))
        #expect(!QuestionAnswers.validDraft(text: "🇮🇹", max: 1))
        #expect(QuestionAnswers.validDraft(text: "🇮🇹", max: 2))
        #expect(QuestionAnswers.validDraft(text: String(repeating: "a", count: 4000), max: 4000))
        #expect(!QuestionAnswers.validDraft(text: String(repeating: "a", count: 4001), max: 4000))
    }

    @Test @MainActor func pendingShowsSendingAndPreventsDuplicateSubmissions() async throws {
        let gate = AnswerGate()
        let server = StubServer { _ in
            var response = StubServer.Response.json(200, Self.responseJSON)
            response.beforeReply = { await gate.wait() }
            return response
        }
        let model = QuestionAnswers()
        let task = Task { await model.send(file: "q.md", cid: "from", picked: [0], other: nil,
                                          instance: "tundra", client: server.client) }
        while model.pending["q.md"] == nil { await Task.yield() }
        let pending = try #require(model.pending["q.md"])
        #expect(pending.sending)
        #expect(pending.error == nil)
        await model.send(file: "q.md", cid: "from", picked: [1], other: nil, instance: "tundra", client: server.client)
        await model.retry(file: "q.md", instance: "tundra", client: server.client)
        #expect(model.pending["q.md"]?.request.mid == pending.request.mid)
        await gate.release()
        await task.value
        #expect(server.requests.count == 1)
        #expect(model.pending["q.md"]?.sending == false)
    }

    @Test @MainActor func alreadyAnsweredBecomesReadOnlyWithTheExistingAnswer() async throws {
        let server = StubServer { _ in .json(409, #"{"error":{"code":"answered","message":"Answered elsewhere","answer":\#(Self.answerJSON)}}"#) }
        let model = QuestionAnswers()
        await model.send(file: "q.md", cid: "from", picked: [1], other: nil, instance: "tundra", client: server.client)
        #expect(model.pending["q.md"]?.answer?.picked == [0])
        #expect(model.pending["q.md"]?.error?.message == "Answered elsewhere")
        await model.retry(file: "q.md", instance: "tundra", client: server.client)
        #expect(server.requests.count == 1)
    }

    @Test func validSelectionsRequireAPickOrNonblankOtherAndRespectLimits() {
        #expect(!QuestionAnswers.valid(picked: [], other: " \n", choices: Self.choices))
        #expect(QuestionAnswers.valid(picked: [], other: "Another plan", choices: Self.choices))
        #expect(QuestionAnswers.valid(picked: [0], other: "", choices: Self.choices))
        #expect(!QuestionAnswers.valid(picked: [0, 1], other: "", choices: Self.choices))
        #expect(!QuestionAnswers.valid(picked: [2], other: "", choices: Self.choices))
        #expect(!QuestionAnswers.valid(picked: [-1], other: "", choices: Self.choices))
        #expect(!QuestionAnswers.valid(picked: [0], other: String(repeating: "a", count: 2001), choices: Self.choices))
        var multiple = Self.choices
        multiple.multiple = true
        #expect(QuestionAnswers.valid(picked: [0, 1], other: "Also", choices: multiple))
    }

    @Test func waitingQuestionsCountOnlyOpenQuestionsAndChooseTheOldest() throws {
        var feed = try SHAFTJSON.decoder().decode(Feed.self, from: DecodingTests.fixture("sent"))
        var item = try SHAFTJSON.decoder().decode(SentItem.self, from: JSONSerialization.data(withJSONObject: sentObject()))
        item.kind = "question"
        item.open = true
        item.key = "newer"
        item.ts = Date(timeIntervalSince1970: 200)
        var oldest = item
        oldest.key = "oldest"
        oldest.ts = Date(timeIntervalSince1970: 100)
        oldest.choices = nil
        var closed = item
        closed.open = false
        var message = item
        message.kind = "message"
        feed.content?.items = [.sent(item), .sent(closed), .sent(message), .sent(oldest)]
        #expect(FeedRows.waitingQuestions(feed).map(\.key) == ["oldest", "newer"])
        feed.content?.items = []
        #expect(FeedRows.waitingQuestions(feed).isEmpty)
    }
}

private actor AnswerGate {
    private var continuation: CheckedContinuation<Void, Never>?
    private var released = false
    func wait() async {
        if released { return }
        await withCheckedContinuation { continuation = $0 }
    }
    func release() {
        released = true
        continuation?.resume()
        continuation = nil
    }
}
