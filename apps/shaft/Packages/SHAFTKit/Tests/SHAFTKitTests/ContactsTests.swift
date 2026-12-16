import Foundation
import Testing
@testable import SHAFTKit

struct ContactsTests {
    private static let example = """
        {"ready": true, "setting_up": false, "problem": null, "can_invite": true, "mailbox": "https://mailbox.example",
         "stopped": false, "contacts": [{
           "id": "c1f0a2b3c4d5e6f7", "name": "Marco", "person": "Paolo", "instance": "example", "level": "free", "never": "Private notes",
           "topics": [{"id": "3f1c9a2b", "name": "Business plan", "note": "We launch in spring.", "on": true,
                       "documents": [{"path": "plans/business-plan.md", "state": "current",
                                      "shared_at": "2026-12-10T10:00:00+01:00", "follow": false}]}],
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
        #expect(contact.person == "Paolo")
        #expect(contact.state == .compare)
        #expect(contact.state.isPairing)
        #expect(contact.code == "482913")
        #expect(contact.expiresAt == SHAFTJSON.parseStamp("2026-12-11T09:00:00Z"))
        #expect(contact.reason == nil)
        #expect(contact.level == .free)
        #expect(contact.never == "Private notes")
        let topic = try #require(contact.topics.first)
        #expect(topic.name == "Business plan")
        #expect(topic.note == "We launch in spring.")
        #expect(topic.on)
        let document = try #require(topic.documents.first)
        #expect(document.path == "plans/business-plan.md")
        #expect(document.state == .current)
        #expect(document.sharedAt == SHAFTJSON.parseStamp("2026-12-10T09:00:00Z"))
        #expect(!document.follow)
    }

    @Test func unknownStatesAndReasonsDecodeWithOtherFieldsIntact() throws {
        let text = Self.example
            .replacingOccurrences(of: #""never": "Private notes","#, with: "")
            .replacingOccurrences(of: #""person": "Paolo","#, with: "")
            .replacingOccurrences(of: #""state": "compare""#, with: #""state": "new-state""#)
            .replacingOccurrences(of: #""reason": null"#, with: #""reason": "new-reason""#)
            .replacingOccurrences(of: #""state": "current""#, with: #""state": "new-document-state""#)
        let response = try SHAFTJSON.decoder().decode(ContactsResponse.self, from: Data(text.utf8))
        let contact = try #require(response.contacts.first)
        #expect(contact.name == "Marco")
        #expect(contact.person == contact.name)
        #expect(contact.state == .unknown)
        #expect(contact.never.isEmpty)
        #expect(!contact.state.isPairing)
        #expect(contact.reason == .unknown)
        #expect(contact.topics.first?.documents.first?.state == .unknown)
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
        #expect(active.topics.contains { $0.name == "Example topic" && $0.on && !$0.note.isEmpty })
        let documents = try #require(answer.contacts.flatMap(\.topics).first { $0.name == "Example documents" }).documents
        #expect(documents.map(\.state) == [.current, .changed, .missing])
        #expect(documents.map(\.follow) == [true, false, false])
        #expect(documents[1].sharedAt == SHAFTJSON.parseStamp("2026-12-10T09:00:00Z"))
    }

    @Test func conversationFixtureDecodes() throws {
        let data = try Data(contentsOf: FixtureTests.fixtureDirectory.appending(path: "contacts-messages.json"))
        let answer = try SHAFTJSON.decoder().decode(ContactMessagesResponse.self, from: data)
        #expect(answer.contact.waiting == 4)
        #expect(answer.contact.lastAt == SHAFTJSON.parseStamp("2026-12-10T09:00:14Z"))
        #expect(answer.messages.map(\.state) == [
            .new, .drafted, .held, .answered, .dismissed, .unreadable,
            .delivered, .checking, .waiting, .sending, .sent, .received, .unconfirmed, .rejected, .failed,
        ])
        let waiting = try #require(answer.messages.first { $0.state == .waiting })
        #expect(waiting.from == .instance)
        #expect(waiting.why == "You approve every message to this contact.")
        #expect(waiting.replyTo == "0000000000000007")
        #expect(answer.messages.first { $0.state == .delivered }?.from == .them)
        #expect(answer.messages.first { $0.state == .checking }?.from == .instance)
        #expect(answer.messages.first { $0.state == .sending }?.from == .reader)
        #expect(answer.messages.first { $0.state == .sent }?.from == .operator)
        #expect(answer.messages.first { $0.state == .unreadable }?.text == nil)
        #expect(answer.messages.first { $0.state == .answered }?.passed == true)
        #expect(answer.limits.incoming == 7)
        #expect(answer.limits.outgoing == 0)
        #expect(answer.limits.autoRun == 10)
        #expect(!answer.more)
    }

    @Test func aNewReplyLevelAndMessageValuesDecodeAsUnknown() throws {
        let data = try Data(contentsOf: FixtureTests.fixtureDirectory.appending(path: "contacts-messages.json"))
        let text = String(decoding: data, as: UTF8.self)
            .replacingOccurrences(of: #""approve""#, with: #""future-level""#)
            .replacingOccurrences(of: #""from": "instance""#, with: #""from": "future-sender""#)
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

    @Test func rejectAndDismissPostToTheMessage() async throws {
        let data = try DecodingTests.fixture("contacts-messages")
        let server = StubServer { _ in .json(200, String(decoding: data, as: UTF8.self)) }
        _ = try await server.client.actOnContactMessage("c1", message: "m1", action: .reject)
        _ = try await server.client.actOnContactMessage("c1", message: "m2", action: .dismiss)
        #expect(server.requests.map(\.path) == ["/app/v1/contacts/c1/messages/m1/reject",
                                                "/app/v1/contacts/c1/messages/m2/dismiss"])
        #expect(server.requests.map(\.method) == ["POST", "POST"])
    }

    @Test func reinvitePostsToTheEndedContactWithOptionalIntroduction() async throws {
        let server = StubServer { _ in .json(200, Self.example) }
        _ = try await server.client.reinviteContact("c1")
        _ = try await server.client.reinviteContact("c1", from: "Dana")
        let requests = server.requests
        #expect(requests.map(\.path) == ["/app/v1/contacts/c1/reinvite", "/app/v1/contacts/c1/reinvite"])
        #expect(requests.map(\.method) == ["POST", "POST"])
        #expect(requests.last?.json?["from"] as? String == "Dana")
    }

    @Test func topicEditsOmitUntouchedFieldsAndSendFollow() async throws {
        let server = StubServer { _ in .json(200, Self.example) }
        let topic = ContactTopicInput(name: "Business plan", documents: [.init(path: "a/b.md")])
        _ = try await server.client.addContactTopic("c1", topic: topic)
        _ = try await server.client.editContactTopic("c1", topic: "t1", changes: .init(on: false))
        _ = try await server.client.removeContactTopic("c1", topic: "t1")
        let requests = server.requests
        #expect(requests.map(\.path) == ["/app/v1/contacts/c1/topics", "/app/v1/contacts/c1/topics/t1",
                                       "/app/v1/contacts/c1/topics/t1/remove"])
        #expect(requests.map(\.method) == ["POST", "POST", "POST"])
        let docs = try #require(requests.first?.json?["documents"] as? [[String: Any]])
        #expect(docs.first?["path"] as? String == "a/b.md")
        #expect(docs.first?["follow"] as? Bool == false)
        let patch = try #require(requests.dropFirst().first?.json)
        #expect(Set(patch.keys) == ["on"])
        #expect(patch["on"] as? Bool == false)
    }

    @Test func documentReviewEncodesPathAndShareSendsTheReviewedSHA() async throws {
        let server = StubServer { request in
            if request.method == "GET" {
                return .json(200, #"{"path":"plans/A & B.md","text":"old","state":"changed","now":"new","shared_at":"2026-12-10T10:00:00+01:00"}"#)
            }
            return .json(409, #"{"error":{"code":"changed","message":"The document changed."}}"#)
        }
        let path = "plans/A & B.md"
        let review = try await server.client.contactTopicDocument("c1", topic: "t1", path: path)
        #expect(review.text == "old")
        #expect(review.now == "new")
        #expect(review.state == .changed)
        #expect(review.sharedAt == SHAFTJSON.parseStamp("2026-12-10T09:00:00Z"))
        do {
            _ = try await server.client.shareContactTopicDocument("c1", topic: "t1", path: path, sha: "reviewed-sha")
            Issue.record("Expected a refusal")
        } catch let error as APIError {
            #expect(error.code == "changed")
        }
        let requests = server.requests
        #expect(requests.first?.path == "/app/v1/contacts/c1/topics/t1/document")
        #expect(requests.first?.query("path") == path)
        #expect(requests.last?.path == "/app/v1/contacts/c1/topics/t1/share")
        #expect(requests.last?.json?["path"] as? String == path)
        #expect(requests.last?.json?["sha"] as? String == "reviewed-sha")
    }

    @Test func neverSharePostsOnlyTheEditedField() async throws {
        let server = StubServer { _ in .json(200, Self.example) }
        let never = "Private notes\nPhone numbers"
        _ = try await server.client.editContact("c1", never: never)
        _ = try await server.client.editContact("c1", never: "")
        let requests = server.requests
        #expect(requests.map(\.path) == ["/app/v1/contacts/c1/edit", "/app/v1/contacts/c1/edit"])
        #expect(requests.map(\.method) == ["POST", "POST"])
        let patch = try #require(requests.first?.json)
        #expect(Set(patch.keys) == ["never"])
        #expect(patch["never"] as? String == never)
        #expect(requests.last?.json?["never"] as? String == "")
    }

    @Test func contactWritesIncludePersonAndKeepTopicsOptional() async throws {
        let server = StubServer { _ in .json(200, Self.example) }
        let link = try #require(ContactInvitationLink("shaft://invite#value"))
        _ = try await server.client.inviteContact(name: "Marco", instance: "example", from: nil, person: "Paolo")
        _ = try await server.client.acceptContact(link, name: "Marco", instance: "example",
                                                  topics: [.init(name: "Family", note: "Dinner is on Sunday.")], person: "Paolo")
        _ = try await server.client.editContact("c1", name: "Marco", instance: "example", person: "Paolo")
        _ = try await server.client.editContact("c1", name: "Marco", instance: "example")
        let requests = server.requests
        #expect(requests.map(\.path) == ["/app/v1/contacts/invite", "/app/v1/contacts/accept",
                                        "/app/v1/contacts/c1/edit", "/app/v1/contacts/c1/edit"])
        #expect(requests.map { $0.json?["person"] as? String } == ["Paolo", "Paolo", "Paolo", nil])
        #expect(requests.first?.json?["topics"] == nil)
        let topics = try #require(requests.dropFirst().first?.json?["topics"] as? [[String: Any]])
        #expect(topics.first?["name"] as? String == "Family")
        #expect(topics.first?["note"] as? String == "Dinner is on Sunday.")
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
