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

    @Test func section24ListDecodes() throws {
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
        let json = try JSONSerialization.jsonObject(with: Data(contentsOf: url))
        #expect(try FixtureShape.check(json, name: "contacts.json") > 0)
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
