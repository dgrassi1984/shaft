import Foundation
import Testing
@testable import SHAFTKit

@MainActor
struct GroupContextTests {
    nonisolated static let path = "/app/v1/threads/example/groups/grp-a/context"

    nonisolated static func answer(rev: Int = 1, instructions: String = "Original") -> String {
        """
        {"group":{"id":"grp-a","name":"A"},"rev":\(rev),"instructions":"\(instructions)",
        "sources":[{"id":"src-a","kind":"link","ref":"https://example.com","title":"Example",
        "added":"2026-12-18T10:00:00Z","available":false,"why":"Unavailable"}],
        "decisions":[{"id":"dec-a","text":"Use V3","confirmed":"2026-12-18T10:00:00Z",
        "from":{"cid":"web-a","title":"A thread"}}]}
        """
    }

    @Test func contextCapabilityRoundTrips() throws {
        let old = #"{"id":"grp-a","name":"A"}"#
        let empty = #"{"id":"grp-a","name":"A","context":null}"#
        let full = #"{"id":"grp-a","name":"A","context":{"instructions":true,"sources":2,"unavailable":1,"decisions":3}}"#
        let groups = try [old, empty, full].map { try SHAFTJSON.decoder().decode(CustomThreadGroup.self, from: Data($0.utf8)) }
        #expect(groups[0] == CustomThreadGroup(id: "grp-a", name: "A"))
        #expect(groups.map(\.takesContext) == [false, true, true])
        #expect(groups[0].context == nil)
        #expect(groups[1].context == nil)
        #expect(groups[2].context == GroupContextSummary(instructions: true, sources: 2, unavailable: 1, decisions: 3))
        #expect(groups[2].context?.people == nil && groups[2].context?.questions == nil && groups[2].context?.proposals == nil)
        #expect(Set(groups).count == 3)
        for group in groups {
            let encoded = try SHAFTJSON.encoder().encode(group)
            let json = try #require(JSONSerialization.jsonObject(with: encoded) as? [String: Any])
            #expect((json["context"] != nil) == group.takesContext)
            if group.takesContext && group.context == nil { #expect(json["context"] is NSNull) }
            #expect(try SHAFTJSON.decoder().decode(CustomThreadGroup.self, from: encoded) == group)
        }
    }

    @Test func contextRequestBodies() async throws {
        let server = StubServer { _ in .json(200, Self.answer()) }
        let store = GroupContextStore(client: server.client, instance: "example", group: "grp-a")
        await store.load()
        let content = try #require(store.content)
        #expect(content.sources.first?.added == SHAFTJSON.parseStamp("2026-12-18T10:00:00Z"))
        #expect(content.sources.first?.available == false)
        #expect(content.sources.first?.why == "Unavailable")
        #expect(content.decisions.first?.from?.cid == "web-a")
        #expect(content.decisions.first?.confirmed == SHAFTJSON.parseStamp("2026-12-18T10:00:00Z"))
        #expect(await store.setInstructions("New"))
        #expect(await store.addSource(kind: "link", ref: "https://example.com", title: "Link"))
        #expect(await store.addFile(name: "plan.txt", data: Data("plan bytes".utf8), type: "text/plain"))
        #expect(await store.removeSource("src-a"))
        #expect(await store.addDecision("Use V4", cid: "web-a"))
        #expect(await store.addDecision("No origin"))
        #expect(await store.editDecision("dec-a", "Edited"))
        #expect(await store.removeDecision("dec-a"))
        let requests = server.requests
        #expect(requests.map(\.path) == ["", "/instructions", "/source", "/file", "/source-remove",
                                         "/decision", "/decision", "/decision-edit", "/decision-remove"].map { Self.path + $0 })
        #expect(requests.first?.method == "GET")
        #expect(requests.dropFirst().allSatisfy { $0.method == "POST" })
        try #require(requests.count == 9)
        #expect(requests[1].json?["text"] as? String == "New")
        #expect(requests[1].json?["rev"] as? Int == 1)
        #expect(requests[2].json as? [String: String] == ["kind": "link", "ref": "https://example.com", "title": "Link"])
        let file = String(decoding: requests[3].body, as: UTF8.self)
        #expect(requests[3].header("Content-Type")?.hasPrefix("multipart/form-data; boundary=") == true)
        #expect(file.contains(#"name="file"; filename="plan.txt""#))
        #expect(file.contains("Content-Type: text/plain\r\n\r\nplan bytes\r\n"))
        #expect(requests[4].json as? [String: String] == ["id": "src-a"])
        #expect(requests[5].json as? [String: String] == ["text": "Use V4", "cid": "web-a"])
        #expect(requests[6].json as? [String: String] == ["text": "No origin"])
        #expect(requests[7].json as? [String: String] == ["id": "dec-a", "text": "Edited"])
        #expect(requests[8].json as? [String: String] == ["id": "dec-a"])
        #expect(store.error == nil)
        #expect(!store.saving)
    }

    @Test func memoryFieldsDecodeWithOlderServerFallback() throws {
        let old = try SHAFTJSON.decoder().decode(GroupContext.self, from: Data(Self.answer().utf8))
        #expect(old.people == nil && old.questions == nil && old.replaced == nil && old.proposals == nil)
        #expect(old.decisions.first?.answers == nil)
        let json = """
        {"group":{"id":"grp-a","name":"A","context":{"instructions":false,"sources":0,"unavailable":0,
        "decisions":1,"people":1,"questions":1,"proposals":1}},"rev":1,"instructions":"","sources":[],
        "decisions":[{"id":"dec-a","text":"In March","confirmed":"2026-12-18T10:00:00Z","from":null,"answers":"When?"}],
        "people":[{"id":"per-a","name":"Alex","note":"Coordinates the pilot","added":"2026-12-18T10:00:00Z","from":null}],
        "questions":[{"id":"que-a","text":"Who?","asked":"2026-12-18T10:00:00Z","from":{"cid":"web-a","title":"A thread"}}],
        "replaced":[{"id":"dec-old","text":"In May","confirmed":"2026-12-17T10:00:00Z","from":null,
        "answers":null,"replaced":"2026-12-18T10:00:00Z","by":"dec-a"}],
        "proposals":[{"id":"pro-a","kind":"decision","text":"Invite five teams","name":"","about":"que-a",
        "proposed":"2026-12-18T10:00:00Z","from":{"cid":"web-a","title":"A thread"}}]}
        """
        let current = try SHAFTJSON.decoder().decode(GroupContext.self, from: Data(json.utf8))
        let stamp = SHAFTJSON.parseStamp("2026-12-18T10:00:00Z")
        #expect(current.group.context?.people == 1 && current.group.context?.questions == 1 && current.group.context?.proposals == 1)
        #expect(current.decisions.first?.answers == "When?")
        #expect(current.people?.first?.name == "Alex")
        #expect(current.people?.first?.added == stamp)
        #expect(current.questions?.first?.asked == stamp)
        #expect(current.questions?.first?.from?.cid == "web-a")
        #expect(current.replaced?.first?.replaced == stamp)
        #expect(current.replaced?.first?.by == "dec-a")
        #expect(current.proposals?.first?.proposed == stamp)
        #expect(current.proposals?.first?.about == "que-a")
        #expect(current.proposals?.first?.from?.title == "A thread")
        #expect(try SHAFTJSON.decoder().decode(GroupContext.self, from: SHAFTJSON.encoder().encode(current)) == current)
    }

    @Test func memoryRequestBodies() async throws {
        let server = StubServer { _ in .json(200, String(Self.answer().dropLast()) + #","questions":[]}"#) }
        let store = GroupContextStore(client: server.client, instance: "example", group: "grp-a")
        #expect(await store.addDecision("New", cid: "web-a", about: "dec-a"))
        #expect(await store.addDecision("In March", about: "que-a"))
        #expect(await store.addPerson(name: "Alex", note: "Coordinator", cid: "web-a"))
        #expect(await store.editPerson("per-a", name: "Alex Morgan"))
        #expect(await store.removePerson("per-a"))
        #expect(await store.addQuestion("When?", cid: "web-a"))
        #expect(await store.editQuestion("que-a", "Who?"))
        #expect(await store.removeQuestion("que-a"))
        #expect(await store.removeReplaced("dec-a"))
        #expect(await store.acceptProposal("pro-a", text: "Edited", name: "Alex"))
        #expect(await store.acceptProposal("pro-b"))
        #expect(await store.dismissProposal("pro-c"))
        let requests = server.requests
        #expect(requests.map(\.path) == ["/decision", "/decision", "/person", "/person-edit", "/person-remove",
                                        "/question", "/question-edit", "/question-remove", "/replaced-remove",
                                        "/proposal-accept", "/proposal-accept", "/proposal-dismiss"].map { Self.path + $0 })
        #expect(requests.allSatisfy { $0.method == "POST" })
        let bodies: [[String: String]] = [
            ["text": "New", "cid": "web-a", "about": "dec-a"], ["text": "In March", "about": "que-a"],
            ["name": "Alex", "note": "Coordinator", "cid": "web-a"], ["id": "per-a", "name": "Alex Morgan", "note": ""],
            ["id": "per-a"], ["text": "When?", "cid": "web-a"], ["id": "que-a", "text": "Who?"], ["id": "que-a"],
            ["id": "dec-a"], ["id": "pro-a", "text": "Edited", "name": "Alex"], ["id": "pro-b"], ["id": "pro-c"]
        ]
        #expect(requests.compactMap { $0.json as? [String: String] } == bodies)
    }

    @Test func aServerWithoutQuestionsIsNotTakenForASavedOne() async throws {
        let server = StubServer { _ in .json(200, Self.answer()) }
        let store = GroupContextStore(client: server.client, instance: "example", group: "grp-a")
        #expect(!(await store.addQuestion("When?", cid: "web-a")))
        #expect(store.error?.message.contains("Update it") == true)
    }

    @Test func staleInstructionsRefreshAndReturnFalse() async throws {
        let server = StubServer { _ in .json(200, Self.answer()) }
        let store = GroupContextStore(client: server.client, instance: "example", group: "grp-a")
        await store.load()
        server.setAnswer { request in
            if request.method == "POST" { return .json(409, #"{"error":{"code":"stale","message":"Changed","rev":2}}"#) }
            return .json(200, Self.answer(rev: 2, instructions: "Other device"))
        }
        let typed = "My draft"
        #expect(!(await store.setInstructions(typed)))
        #expect(store.content?.rev == 2)
        #expect(store.content?.instructions == "Other device")
        #expect(store.error?.status == 409)
        #expect(store.error?.code == "stale")
        try #require(server.requests.map(\.method) == ["GET", "POST", "GET"])
        #expect(server.requests[1].json?["text"] as? String == typed)
        #expect(server.requests[1].json?["rev"] as? Int == 1)
        server.setAnswer { _ in .json(200, Self.answer(rev: 3, instructions: "My draft")) }
        #expect(await store.setInstructions(typed))
        #expect(server.requests.last?.json?["rev"] as? Int == 2)
        #expect(store.error == nil)
        #expect(store.content?.instructions == typed)
    }

    @Test func concurrentChangesWaitAndUseLatestRevision() async throws {
        let release = AsyncStream<Void>.makeStream()
        defer { release.continuation.finish() }
        let server = StubServer { request in
            if request.method == "GET" { return .json(200, Self.answer()) }
            if request.path.hasSuffix("/decision") {
                var response = StubServer.Response.json(200, Self.answer(rev: 2))
                response.beforeReply = { for await _ in release.stream { break } }
                return response
            }
            return .json(200, Self.answer(rev: 3, instructions: "Second"))
        }
        let store = GroupContextStore(client: server.client, instance: "example", group: "grp-a")
        await store.load()
        let first = Task { await store.addDecision("First") }
        defer { first.cancel() }
        try #require(await eventually(within: .seconds(2)) { server.requests.count == 2 })
        let second = Task { await store.setInstructions("Second") }
        defer { second.cancel() }
        try await Task.sleep(for: .milliseconds(100))
        #expect(server.requests.count == 2)
        #expect(store.saving)
        release.continuation.finish()
        #expect(await first.value)
        #expect(await second.value)
        #expect(server.requests.map(\.path) == [Self.path, Self.path + "/decision", Self.path + "/instructions"])
        #expect(server.requests.last?.json?["rev"] as? Int == 2)
        #expect(store.content?.rev == 3)
        #expect(!store.saving)
    }

    private func demoClient(_ run: (id: String, session: URLSession)) -> APIClient {
        APIClient(credential: .init(baseURL: DemoServer.baseURL, device: "demo", secret: "demo", name: "demo", login: "demo"),
                  session: run.session)
    }

    private func expectError(_ status: Int, _ code: String, _ action: () async throws -> Void) async {
        do {
            try await action()
            Issue.record("Expected HTTP \(status) \(code)")
        } catch {
            #expect((error as? APIError)?.status == status)
            #expect((error as? APIError)?.code == code)
        }
    }

    @Test func demoContextChangesAndDeletion() async throws {
        let run = DemoServer.start(replyNow: { Date() })
        defer { DemoServer.finish(run.id) }
        let client = demoClient(run)
        let sample = try #require(try await client.threads("tundra").groups?.first)
        #expect(sample.takesContext)
        #expect(sample.context == .init(instructions: true, sources: 1, unavailable: 0, decisions: 1,
                                        people: 1, questions: 1, proposals: 1))
        let made = try await client.createGroup("ada", name: "Project", cid: "ada-ideas")
        let group = made.group.id
        #expect(made.group.takesContext)
        #expect(made.group.context == nil)
        let empty = try await client.groupContext("ada", group: group)
        #expect(empty.instructions.isEmpty && empty.sources.isEmpty && empty.decisions.isEmpty)
        #expect(empty.people == [] && empty.questions == [] && empty.replaced == [] && empty.proposals == [])
        let instructions = try await client.setGroupInstructions("ada", group: group, text: "One\nTwo  ", rev: empty.rev)
        #expect(instructions.instructions == "One\nTwo")
        await expectError(409, "stale") {
            _ = try await client.setGroupInstructions("ada", group: group, text: "Stale", rev: empty.rev)
        }
        await expectError(409, "refused") {
            _ = try await client.setGroupInstructions("ada", group: group, text: String(repeating: "x", count: 8001), rev: instructions.rev)
        }
        let link = try await client.addGroupSource("ada", group: group, kind: "link", ref: "https://example.com")
        #expect(link.sources.first?.title == "example.com")
        await expectError(409, "refused") {
            _ = try await client.addGroupSource("ada", group: group, kind: "link", ref: "https://example.com")
        }
        await expectError(409, "refused") {
            _ = try await client.addGroupSource("ada", group: group, kind: "link", ref: "https://user:password@example.com")
        }
        await expectError(409, "refused") {
            _ = try await client.addGroupSource("ada", group: group, kind: "document", ref: "missing.md")
        }
        let doc = try await client.addGroupSource("ada", group: group, kind: "document", ref: "field-notes.md")
        #expect(doc.sources.last?.available == true)
        let file = try await client.addGroupFile("ada", group: group, name: "plan.txt", data: Data([0, 255]), type: "application/octet-stream")
        #expect(file.sources.last?.kind == "file")
        #expect(file.sources.last?.title == "plan.txt")
        let decision = try await client.addGroupDecision("ada", group: group, text: "First", cid: "ada-ideas")
        let added = try #require(decision.decisions.first)
        #expect(added.from?.cid == "ada-ideas")
        let edited = try await client.editGroupDecision("ada", group: group, id: added.id, text: "Edited")
        #expect(edited.decisions.first?.text == "Edited")
        #expect(edited.decisions.first?.from == added.from)
        let removed = try await client.removeGroupDecision("ada", group: group, id: added.id)
        #expect(removed.decisions.isEmpty)
        let sid = try #require(removed.sources.first?.id)
        _ = try await client.removeGroupSource("ada", group: group, id: sid)
        let threads = try await client.threads("ada")
        #expect(threads.groups?.first?.context == .init(instructions: true, sources: 2, unavailable: 0, decisions: 0,
                                                       people: 0, questions: 0, proposals: 0))
        #expect(threads.threadsRev != made.threads.threadsRev)
        _ = try await client.deleteGroup("ada", id: group)
        await expectError(404, "not_found") { _ = try await client.groupContext("ada", group: group) }
        await expectError(404, "not_found") { _ = try await client.addGroupDecision("ada", group: group, text: "Gone") }
        let replacement = try await client.createGroup("ada", name: "Project")
        #expect(replacement.group.id != group)
        #expect(replacement.group.takesContext && replacement.group.context == nil)
        let fresh = try await client.groupContext("ada", group: replacement.group.id)
        #expect(fresh.instructions.isEmpty && fresh.sources.isEmpty && fresh.decisions.isEmpty)
    }

    @Test func demoGroupMemoryChanges() async throws {
        let run = DemoServer.start(replyNow: { Date() })
        defer { DemoServer.finish(run.id) }
        let client = demoClient(run)
        let group = try #require(try await client.threads("tundra").groups?.first)
        let store = GroupContextStore(client: client, instance: "tundra", group: group.id)
        await store.load()
        let original = try #require(store.content)
        let decision = try #require(original.decisions.first)
        let question = try #require(original.questions?.first)
        let proposal = try #require(original.proposals?.first)
        #expect(original.people?.count == 1 && original.replaced?.count == 1)
        #expect(await store.addDecision("Start with medium teams.", about: decision.id))
        let replacement = try #require(store.content?.decisions.first)
        #expect(replacement.id != decision.id)
        #expect(store.content?.decisions.count == 1)
        #expect(store.content?.replaced?.last?.id == decision.id)
        #expect(store.content?.replaced?.last?.by == replacement.id)
        #expect(await store.addDecision("In March.", about: question.id))
        #expect(store.content?.questions?.isEmpty == true)
        #expect(store.content?.decisions.last?.answers == question.text)
        #expect(await store.acceptProposal(proposal.id, text: "Begin the pilot in March."))
        #expect(store.content?.proposals?.isEmpty == true)
        #expect(store.content?.decisions.last?.text == "Begin the pilot in March.")
        #expect(store.content?.decisions.last?.answers == nil)
        #expect(store.content?.decisions.last?.from == proposal.from)
        #expect(await store.addPerson(name: "Pat", note: "Pilot lead", cid: "tundra-chat"))
        let person = try #require(store.content?.people?.last)
        #expect(person.from?.cid == "tundra-chat")
        #expect(await store.editPerson(person.id, name: "Pat Lee", note: "Launch lead"))
        #expect(store.content?.people?.last?.name == "Pat Lee")
        #expect(store.content?.people?.last?.note == "Launch lead")
        #expect(store.content?.people?.last?.from == person.from)
        #expect(!(await store.addPerson(name: "pat  lee")))
        #expect(await store.removePerson(person.id))
        #expect(store.content?.people?.count == 1)
        #expect(await store.addQuestion("Who will lead?", cid: "tundra-chat"))
        let asked = try #require(store.content?.questions?.first)
        #expect(asked.from?.cid == "tundra-chat")
        #expect(await store.editQuestion(asked.id, "Who will lead the pilot?"))
        #expect(store.content?.questions?.first?.text == "Who will lead the pilot?")
        #expect(store.content?.questions?.first?.from == asked.from)
        #expect(await store.removeQuestion(asked.id))
        #expect(store.content?.questions?.isEmpty == true)
        #expect(await store.removeDecision(replacement.id))
        #expect(store.content?.replaced?.count == 2)
        #expect(await store.removeReplaced(decision.id))
        #expect(store.content?.replaced?.count == 1)
        #expect(store.content?.rev == original.rev)
        let summary = try #require(try await client.threads("tundra").groups?.first?.context)
        #expect(summary.people == 1 && summary.questions == 0 && summary.proposals == 0)
    }

    @Test func demoDismissProposal() async throws {
        let run = DemoServer.start(replyNow: { Date() })
        defer { DemoServer.finish(run.id) }
        let client = demoClient(run)
        let group = try #require(try await client.threads("tundra").groups?.first)
        let original = try await client.groupContext("tundra", group: group.id)
        let proposal = try #require(original.proposals?.first)
        let dismissed = try await client.dismissGroupProposal("tundra", group: group.id, id: proposal.id)
        #expect(dismissed.proposals?.isEmpty == true)
        #expect(dismissed.decisions == original.decisions)
        #expect(dismissed.people == original.people)
        #expect(dismissed.questions == original.questions)
        await expectError(404, "not_found") {
            _ = try await client.acceptGroupProposal("tundra", group: group.id, id: proposal.id)
        }
    }

    @Test func demoLimitsAndUnavailableArtifact() async throws {
        let run = DemoServer.start(replyNow: { Date() })
        defer { DemoServer.finish(run.id) }
        let client = demoClient(run)
        let sample = try #require(try await client.threads("tundra").groups?.first)
        let group = sample.id
        let artifact = try #require(try await client.artifacts("tundra").artifacts.first)
        let added = try await client.addGroupSource("tundra", group: group, kind: "artifact", ref: artifact.slug)
        #expect(added.sources.last?.available == true)
        let before = try await client.threads("tundra")
        _ = try await client.deleteArtifact("tundra", slug: artifact.slug)
        let after = try await client.threads("tundra")
        #expect(before.threadsRev != after.threadsRev)
        #expect(after.groups?.first?.context?.unavailable == 1)
        let unavailable = try await client.groupContext("tundra", group: group)
        #expect(unavailable.sources.last?.available == false)
        #expect(unavailable.sources.last?.why != nil)
        for i in 0..<28 {
            _ = try await client.addGroupSource("tundra", group: group, kind: "link", ref: "https://example.com/\(i)")
        }
        await expectError(409, "refused") {
            _ = try await client.addGroupSource("tundra", group: group, kind: "link", ref: "https://example.org")
        }
        await expectError(409, "refused") {
            _ = try await client.addGroupDecision("tundra", group: group, text: String(repeating: "x", count: 1001))
        }
        for i in 0..<49 {
            _ = try await client.addGroupDecision("tundra", group: group, text: "Decision \(i)")
        }
        await expectError(409, "refused") {
            _ = try await client.addGroupDecision("tundra", group: group, text: "Too many")
        }
        let final = try await client.groupContext("tundra", group: group)
        #expect(final.sources.count == 30)
        #expect(final.decisions.count == 50)
    }
}
