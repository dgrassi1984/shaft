import Foundation
import Testing
@testable import SHAFTKit

struct ContactsTests {
    private static let example = """
        {"ready": true, "setting_up": false, "problem": null, "can_invite": true, "mailbox": "https://mailbox.example",
         "stopped": false, "contacts": [{
           "id": "c1f0a2b3c4d5e6f7", "name": "Marco", "instance": "example", "card": "What the contact may know.",
           "side": "invited", "state": "compare", "code": "482913", "invite": null,
           "expires_at": "2026-12-11T10:00:00+01:00", "mailbox": "https://mailbox.example", "reason": null,
           "created_at": "2026-12-10T10:00:00+01:00"}]}
        """

    @Test func section25ListDecodes() throws {
        let response = try SHAFTJSON.decoder().decode(ContactsResponse.self, from: Data(Self.example.utf8))
        #expect(response.ready)
        #expect(!response.settingUp)
        #expect(response.canInvite)
        #expect(!response.stopped)
        let contact = try #require(response.contacts.first)
        #expect(contact.state == .compare)
        #expect(contact.state.isPairing)
        #expect(contact.code == "482913")
        #expect(contact.expiresAt == SHAFTJSON.parseStamp("2026-12-11T09:00:00Z"))
        #expect(contact.reason == nil)
    }

    @Test func unknownStatesAndReasonsDecodeWithOtherFieldsIntact() throws {
        let text = Self.example
            .replacingOccurrences(of: #""state": "compare""#, with: #""state": "new-state""#)
            .replacingOccurrences(of: #""reason": null"#, with: #""reason": "new-reason""#)
        let response = try SHAFTJSON.decoder().decode(ContactsResponse.self, from: Data(text.utf8))
        let contact = try #require(response.contacts.first)
        #expect(contact.name == "Marco")
        #expect(contact.state == .unknown)
        #expect(!contact.state.isPairing)
        #expect(contact.reason == .unknown)
    }

    @Test func serverFixtureExistsAndDecodes() throws {
        let url = FixtureTests.fixtureDirectory.appending(path: "contacts.json")
        try #require(FileManager.default.fileExists(atPath: url.path),
                     "Missing server-generated contacts.json at \(url.path). The §25 example is tested separately.")
        let answer = try SHAFTJSON.decoder().decode(ContactsResponse.self, from: Data(contentsOf: url))
        let active = try #require(answer.contacts.first { $0.state == .active })
        #expect(active.level == .approve)
        #expect(active.waiting == 0)
        #expect(active.lastAt == nil)
    }

    @Test func conversationFixtureDecodes() throws {
        let data = try Data(contentsOf: FixtureTests.fixtureDirectory.appending(path: "contacts-messages.json"))
        let answer = try SHAFTJSON.decoder().decode(ContactMessagesResponse.self, from: data)
        #expect(answer.contact.waiting == 4)
        #expect(answer.contact.lastAt == SHAFTJSON.parseStamp("2026-12-10T09:00:12Z"))
        #expect(answer.messages.map(\.state) == [
            .new, .drafted, .held, .answered, .dismissed, .unreadable,
            .waiting, .sending, .sent, .received, .unconfirmed, .rejected, .failed,
        ])
        let draft = try #require(answer.messages.first { $0.state == .waiting })
        #expect(draft.from == .reader)
        #expect(draft.replyTo == "0000000000000002")
        #expect(answer.messages.first { $0.state == .unreadable }?.text == nil)
        #expect(answer.messages.first { $0.state == .answered }?.passed == true)
        #expect(answer.limits.incoming == 6)
        #expect(answer.limits.outgoing == 0)
        #expect(answer.limits.autoRun == 10)
        #expect(!answer.more)
    }

    @Test func aNewReplyLevelAndMessageValuesDecodeAsUnknown() throws {
        let data = try Data(contentsOf: FixtureTests.fixtureDirectory.appending(path: "contacts-messages.json"))
        let text = String(decoding: data, as: UTF8.self)
            .replacingOccurrences(of: #""approve""#, with: #""future-level""#)
            .replacingOccurrences(of: #""reader""#, with: #""future-sender""#)
            .replacingOccurrences(of: #""state": "waiting""#, with: #""state": "future-state""#)
        let answer = try SHAFTJSON.decoder().decode(ContactMessagesResponse.self, from: Data(text.utf8))
        #expect(answer.contact.level == .unknown)
        #expect(answer.messages.first { $0.replyTo != nil }?.from == .unknown)
        #expect(answer.messages.first { $0.replyTo != nil }?.state == .unknown)
        #expect(answer.messages.last?.state == .failed)
    }

    @Test func conversationPagingSendsTheCursorAndETag() async throws {
        let server = StubServer { _ in .notModified }
        let answer = try await server.client.contactMessages("c1", before: "m1", etag: "tag")
        guard case .notModified = answer else { Issue.record("Expected a conditional response"); return }
        let request = try #require(server.requests.first)
        #expect(request.path == "/app/v1/contacts/c1/messages")
        #expect(request.query("before") == "m1")
        #expect(request.header("If-None-Match") == "tag")
    }

    @Test func draftApprovalSendsVerbatimTextAndDecodesChanged() async throws {
        let server = StubServer { _ in
            .json(409, #"{"error":{"code":"changed","message":"The draft changed."}}"#)
        }
        let text = "  Exact draft\n"
        do {
            _ = try await server.client.approveContactDraft("c1", message: "m1", text: text)
            Issue.record("Expected a refusal")
        } catch let error as APIError {
            #expect(error.status == 409)
            #expect(error.code == "changed")
            #expect(error.cleaned == nil)
        }
        let request = try #require(server.requests.first)
        #expect(request.path == "/app/v1/contacts/c1/messages/m1/approve")
        #expect(request.method == "POST")
        #expect(request.json?["text"] as? String == text)
    }

    @Test func ownReplySendsKeyAndTargetAndDecodesCleanedText() async throws {
        let server = StubServer { _ in
            .json(409, #"{"error":{"code":"secret","message":"Review the cleaned text.","cleaned":"hello [secret removed]"}}"#)
        }
        do {
            _ = try await server.client.sendContactMessage("c1", text: "hello fixture", replyTo: "m1", key: "attempt")
            Issue.record("Expected a refusal")
        } catch let error as APIError {
            #expect(error.status == 409)
            #expect(error.code == "secret")
            #expect(error.cleaned == "hello [secret removed]")
        }
        let request = try #require(server.requests.first)
        #expect(request.path == "/app/v1/contacts/c1/send")
        #expect(request.method == "POST")
        #expect(request.json?["key"] as? String == "attempt")
        #expect(request.json?["reply_to"] as? String == "m1")
    }

    @Test func contactsPushUsesTheURLQuery() {
        #expect(NotificationContent.contacts(from: ["url": "/overview?contacts=1"]))
        #expect(!NotificationContent.contacts(from: ["url": "/overview?contacts=0"]))
        #expect(!NotificationContent.contacts(from: ["url": "/overview?message=contacts%3D1"]))
        #expect(!NotificationContent.contacts(from: [:]))
    }

    @Test func invitationLinkChecksShapeAndPreservesTheFragment() {
        #expect(ContactInvitationLink(" https://mailbox.example:443/i#a%2Fb_0\n")?.text ==
                "https://mailbox.example:443/i#a%2Fb_0")
        #expect(ContactInvitationLink("shaft://invite#anything")?.text == "shaft://invite#anything")
        for bad in ["https://mailbox.example/i#", "https:///i#value", "http://mailbox.example/i#value",
                    "https://name@mailbox.example/i#value", "https://mailbox.example/not-i#value",
                    "https://mailbox.example/i?value=x#value", "shaft://invite/#value", "shaft://invite:10#value",
                    "shaft://chat#value", "shaft://invite#a b"] {
            #expect(ContactInvitationLink(bad) == nil, "Accepted \(bad)")
        }
    }

    @Test func openingAnInvitationSendsTheOriginalLinkAndDecodesThePreview() async throws {
        let server = StubServer { _ in
            .json(200, """
                {"ready":true,"setting_up":false,"can_invite":false,"mailbox":null,"stopped":false,
                 "contacts":[],"invitation":{"from":"Marco","mailbox":"https://mailbox.example"}}
                """)
        }
        let link = try #require(ContactInvitationLink("shaft://invite#a%2Fb"))
        let response = try await server.client.openContactInvitation(link)
        #expect(!response.canInvite)
        #expect(response.invitation?.from == "Marco")
        #expect(response.invitation?.mailbox == "https://mailbox.example")
        let request = try #require(server.requests.first)
        #expect(request.path == "/app/v1/contacts/open")
        #expect(request.method == "POST")
        #expect(request.json?["link"] as? String == "shaft://invite#a%2Fb")
    }
}
