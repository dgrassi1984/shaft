import Foundation
import Testing
@testable import SHAFTKit

@MainActor
struct CustomGroupsTests {
    nonisolated static let groups = """
    {"threads":[
    {"id":"web-a","title":"A","created":"2026-11-10T09:00:00Z","line":"","state":"idle","unread":false,"group_id":"grp-a","kind":"topic"},
    {"id":"web-b","title":"B","created":"2026-11-10T10:00:00Z","line":"","state":"idle","unread":true,"group_id":null,"kind":"meeting"}],
    "from":{"line":"","last":null,"unread":false},"threads_rev":"content-1",
    "groups":[{"id":"grp-a","name":"A"},{"id":"grp-b","name":"B"}]}
    """

    nonisolated static let a = CustomThreadGroup(id: "grp-a", name: "A")
    nonisolated static let b = CustomThreadGroup(id: "grp-b", name: "B")

    @Test func wireDecodingAndEncoding() throws {
        let decoder = SHAFTJSON.decoder()
        let current = try decoder.decode(ThreadsResponse.self, from: Data(Self.groups.utf8))
        #expect(current.groups == [Self.a, Self.b])
        #expect(current.threads.map(\.groupID) == ["grp-a", nil])
        #expect(current.threads.map(\.kind) == [.topic, .meeting])
        let old = try decoder.decode(ThreadsResponse.self, from: Data(NavigationTests.threads.utf8))
        #expect(old.groups == nil)
        #expect(old.threads.allSatisfy { $0.groupID == nil })
        for answer in [old, current] {
            let encoded = try SHAFTJSON.encoder().encode(answer)
            let json = try #require(JSONSerialization.jsonObject(with: encoded) as? [String: Any])
            let rows = try #require(json["threads"] as? [[String: Any]])
            #expect(rows.first?["group_id"] as? String == answer.threads.first?.groupID)
            #expect((json["groups"] != nil) == (answer.groups != nil))
            #expect(try decoder.decode(ThreadsResponse.self, from: encoded) == answer)
        }
    }

    @Test func groupRequestBodies() async throws {
        let server = StubServer { request in
            if request.path.hasSuffix("/new") {
                return .json(200, #"{"chat":{"id":"new","title":"New"},"said":"created"}"#)
            }
            return .json(200, Self.groups)
        }
        let client = server.client
        _ = try await client.assignThread("example", id: "web-a", group: nil)
        _ = try await client.assignThread("example", id: "web-a", group: "grp-b")
        _ = try await client.newThread("example")
        _ = try await client.newThread("example", group: "grp-b")
        let requests = server.requests
        #expect(requests.map(\.path) == [
            "/app/v1/threads/example/groups/assign", "/app/v1/threads/example/groups/assign",
            "/app/v1/chat/example/new", "/app/v1/chat/example/new",
        ])
        #expect(requests.allSatisfy { $0.method == "POST" })
        try #require(requests.count == 4)
        let bodies = try requests.map { request in try #require(request.json) }
        #expect(bodies[0]["cid"] as? String == "web-a")
        #expect(bodies[0]["group_id"] is NSNull)
        #expect(bodies[1]["group_id"] as? String == "grp-b")
        #expect(bodies[2]["group_id"] == nil)
        #expect(bodies[3]["group_id"] as? String == "grp-b")
    }

    @Test func optimisticAssignmentRollsBackBeforeReadingAgain() async throws {
        let folder = try temporaryFolder("group-assign")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { _ in .json(200, Self.groups) }
        let store = try NavigationTests().makeStore(server, folder: folder)
        await store.refreshThreads("example")
        let previous = try #require(store.threads("example"))
        let release = AsyncStream<Void>.makeStream()
        let finishRead = AsyncStream<Void>.makeStream()
        defer {
            release.continuation.finish()
            finishRead.continuation.finish()
        }
        var refused = StubServer.Response.json(409, #"{"error":{"code":"refused","message":"Group gone"}}"#)
        refused.beforeReply = {
            for await _ in release.stream { break }
        }
        var reread = StubServer.Response.json(200, Self.groups)
        reread.beforeReply = {
            for await _ in finishRead.stream { break }
        }
        let refusal = refused
        let read = reread
        server.setAnswer { request in
            if request.path.hasSuffix("/groups/assign") { return refusal }
            if request.path == "/app/v1/threads/example" { return read }
            return .json(404, NavigationTests.absent)
        }
        let assigning = Task { await store.assignThread("example", id: "web-a", group: "grp-b") }
        defer { assigning.cancel() }
        try #require(await eventually { server.requests.contains { $0.path.hasSuffix("/groups/assign") } })
        #expect(store.threads("example")?.threads.first?.groupID == "grp-b")
        release.continuation.finish()
        try #require(await eventually {
            server.requests.filter { $0.method == "GET" && $0.path == "/app/v1/threads/example" }.count == 2
        })
        #expect(store.threads("example") == previous)
        #expect(store.error == nil)
        finishRead.continuation.finish()
        let why = await assigning.value
        #expect(why?.status == 409)
        #expect(why?.message == "Group gone")
        #expect(store.threads("example") == previous)
        #expect(why?.code == "refused")
        #expect(store.error == nil)
        #expect(server.requests.filter { $0.method == "GET" && $0.path == "/app/v1/threads/example" }.count == 2)
    }

    @Test func createAndDeleteGroupThroughStore() async throws {
        let folder = try temporaryFolder("group-create-delete")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { _ in .json(200, Self.groups) }
        let store = try NavigationTests().makeStore(server, folder: folder)
        await store.refreshThreads("example")
        let previous = try #require(store.threads("example"))
        let created = Self.groups.replacingOccurrences(of: #"{"id":"grp-b","name":"B"}]"#, with:
            #"{"id":"grp-b","name":"B"},{"id":"grp-c","name":"C"}],"group":{"id":"grp-c","name":"C"}"#)
        server.setAnswer { _ in .json(200, created) }
        let made = CustomThreadGroup(id: "grp-c", name: "C")
        #expect(await store.createGroup("example", title: "C") == nil)
        #expect(store.threads("example")?.groups == [Self.a, Self.b, made])

        let deleted = created.replacingOccurrences(of: #""group_id":"grp-a""#, with: #""group_id":null"#)
            .replacingOccurrences(of: #"{"id":"grp-a","name":"A"},"#, with: "")
        server.setAnswer { _ in .json(200, deleted) }
        await store.deleteGroup("example", id: "grp-a")
        #expect(store.threads("example")?.groups == [Self.b, made])
        var expected = previous.threads
        expected[0].groupID = nil
        #expect(store.threads("example")?.threads == expected)
        let posts = server.requests.filter { $0.method == "POST" }
        #expect(posts.map(\.path) == ["/app/v1/threads/example/groups/create", "/app/v1/threads/example/groups/delete"])
        #expect(posts.first?.json?["name"] as? String == "C")
        #expect(posts.last?.json?["id"] as? String == "grp-a")
    }

    /// Bug (review, 2026-12-18): a group named while another change of the list was under way was dropped without a word.
    @Test func aChangeUnderWayIsWaitedFor() async throws {
        let folder = try temporaryFolder("group-waits")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { _ in .json(200, Self.groups) }
        let store = try NavigationTests().makeStore(server, folder: folder)
        await store.refreshThreads("example")
        async let first = store.renameGroup("example", id: "grp-a", title: "A2")
        async let second = store.createGroup("example", title: "C")
        _ = await (first, second)
        let posts = server.requests.filter { $0.method == "POST" }.map(\.path)
        #expect(Set(posts) == ["/app/v1/threads/example/groups/rename", "/app/v1/threads/example/groups/create"])
    }

    @Test func moveGroupUsesTheAnchorAtBothEnds() async throws {
        let folder = try temporaryFolder("group-move")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { _ in .json(200, Self.groups) }
        let store = try NavigationTests().makeStore(server, folder: folder)
        await store.refreshThreads("example")

        let reversed = Self.groups.replacingOccurrences(of: #"{"id":"grp-a","name":"A"},{"id":"grp-b","name":"B"}"#,
                                                       with: #"{"id":"grp-b","name":"B"},{"id":"grp-a","name":"A"}"#)
        server.setAnswer { _ in .json(200, reversed) }
        await store.moveGroup("example", id: "grp-a", by: 1)
        #expect(store.threads("example")?.groups == [Self.b, Self.a])
        await store.moveGroup("example", id: "grp-a", by: 1)
        server.setAnswer { _ in .json(200, Self.groups) }
        await store.moveGroup("example", id: "grp-a", by: -1)
        #expect(store.threads("example")?.groups == [Self.a, Self.b])
        await store.moveGroup("example", id: "grp-a", by: -1)
        let posts = server.requests.filter { $0.method == "POST" }
        #expect(posts.map(\.path) == Array(repeating: "/app/v1/threads/example/groups/move", count: 2))
        #expect(posts.first?.json?["after"] as? String == "grp-b")
        #expect(posts.last?.json?["after"] is NSNull)
        #expect(posts.allSatisfy { $0.json?["id"] as? String == "grp-a" })
    }

    private func demoClient(_ run: (id: String, session: URLSession)) -> APIClient {
        APIClient(credential: ServerCredential(baseURL: DemoServer.baseURL, device: "demo", secret: "demo",
                                              name: "demo", login: "demo"), session: run.session)
    }

    private func expectStatus(_ status: Int, _ action: () async throws -> Void) async {
        do {
            try await action()
            Issue.record("Expected HTTP \(status)")
        } catch {
            #expect((error as? APIError)?.status == status)
            #expect((error as? APIError)?.code == (status == 409 ? "refused" : "not_found"))
        }
    }

    @Test func demoGroupNamesOrderAndRefusals() async throws {
        let run = DemoServer.start(replyNow: { Date() })
        defer { DemoServer.finish(run.id) }
        let client = demoClient(run)
        let initial = try await client.threads("tundra")
        #expect(initial.groups?.map(\.name) == ["Business plan"])
        #expect(initial.threads.first?.groupID == initial.groups?.first?.id)
        #expect(initial.threads.first?.kindName == "topic")
        let a = try await client.createGroup("ada", name: "  Project\n\t plan  ")
        #expect(a.group.name == "Project plan")
        let b = try await client.createGroup("ada", name: "Straße")
        #expect(b.threads.groups == [a.group, b.group])
        for name in [" ", String(repeating: "a", count: 61), "Main", "  pInNeD ", "Topics", "Meetings",
                     "Reminders", "Older", "Archive", "Archived", "Archived\nthreads", "PROJECT PLAN", "STRASSE"] {
            await expectStatus(409) { _ = try await client.createGroup("ada", name: name) }
        }
        let renamed = try await client.renameGroup("ada", id: a.group.id, name: " PROJECT plan ")
        #expect(renamed.groups?.first?.name == "PROJECT plan")
        let moved = try await client.moveGroup("ada", id: b.group.id, after: nil)
        #expect(moved.groups?.map(\.id) == [b.group.id, a.group.id])
        let back = try await client.moveGroup("ada", id: b.group.id, after: a.group.id)
        #expect(back.groups?.map(\.id) == [a.group.id, b.group.id])
        await expectStatus(409) { _ = try await client.moveGroup("ada", id: a.group.id, after: "missing") }
        await expectStatus(404) { _ = try await client.renameGroup("ada", id: "missing", name: "New") }
        await expectStatus(404) { _ = try await client.deleteGroup("ada", id: "missing") }
        await expectStatus(404) { _ = try await client.createGroup("ada", name: "Other", cid: "tundra-chat") }
        await expectStatus(404) { _ = try await client.assignThread("ada", id: "from", group: a.group.id) }
        await expectStatus(404) { _ = try await client.assignThread("ada", id: "missing", group: a.group.id) }
        await expectStatus(409) { _ = try await client.assignThread("ada", id: "ada-ideas", group: "missing") }
        #expect(try await client.threads("ada") == back)
        let same = try await client.moveGroup("ada", id: a.group.id, after: a.group.id)
        #expect(same == back)
        let accent = try await client.createGroup("ada", name: "Café")
        await expectStatus(409) { _ = try await client.createGroup("ada", name: "CAFE\u{301}") }
        let max = try await client.createGroup("ada", name: String(repeating: "x", count: 60))
        #expect(max.threads.groups?.suffix(2).map(\.id) == [accent.group.id, max.group.id])
        #expect(try await client.threads("wisp").groups == [])
    }

    @Test func demoMembershipSurvivesArchiveAndDeletionClearsIt() async throws {
        let run = DemoServer.start(replyNow: { Date() })
        defer { DemoServer.finish(run.id) }
        let client = demoClient(run)
        let cid = "ada-ideas"
        let first = try await client.createGroup("ada", name: "First", cid: cid)
        #expect(first.threads.threads.first { $0.id == cid }?.groupID == first.group.id)
        #expect(first.threads.threads.contains { $0.kindName == "meeting" })
        let second = try await client.createGroup("ada", name: "Second")
        let assigned = try await client.assignThread("ada", id: cid, group: second.group.id)
        var expected = second.threads.threads
        expected[try #require(expected.firstIndex { $0.id == cid })].groupID = second.group.id
        #expect(assigned.threads == expected)
        let unassigned = try await client.assignThread("ada", id: cid, group: nil)
        #expect(unassigned.threads.first { $0.id == cid }?.groupID == nil)
        _ = try await client.assignThread("ada", id: cid, group: second.group.id)
        _ = try await client.end("ada", cid: cid)
        #expect(try await client.threads("ada").threads.allSatisfy { $0.id != cid })
        _ = try await client.reopen("ada", cid: cid)
        #expect(try await client.threads("ada").threads.first { $0.id == cid }?.groupID == second.group.id)
        let new = try await client.newThread("ada", title: "New", group: second.group.id)
        let before = try await client.threads("ada")
        #expect(before.threads.first { $0.id == new.chat.id }?.groupID == second.group.id)
        await expectStatus(409) { _ = try await client.newThread("ada", group: "missing") }
        #expect(try await client.threads("ada") == before)
        _ = try await client.end("ada", cid: cid)
        _ = try await client.assignThread("ada", id: cid, group: first.group.id)
        _ = try await client.assignThread("ada", id: cid, group: second.group.id)
        let deleted = try await client.deleteGroup("ada", id: second.group.id)
        #expect(deleted.threads.first { $0.id == new.chat.id }?.groupID == nil)
        #expect(deleted.threads.map(\.id) == before.threads.filter { $0.id != cid }.map(\.id))
        #expect(try await client.chats("ada").chats.contains { $0.id == cid })
        let replacement = try await client.createGroup("ada", name: "Second")
        #expect(replacement.group.id != second.group.id)
        _ = try await client.reopen("ada", cid: cid)
        #expect(try await client.threads("ada").threads.first { $0.id == cid }?.groupID == nil)
    }

    @Test func demoForkIntoGroupAndRejectMalformedAssignment() async throws {
        let run = DemoServer.start(replyNow: { Date() })
        defer { DemoServer.finish(run.id) }
        let client = demoClient(run)
        let group = try await client.createGroup("wisp", name: "Ideas").group
        guard case .value(let feed, _) = try await client.feed("wisp", cid: "from") else {
            Issue.record("Expected a full Main feed")
            return
        }
        let item = try #require(feed.content?.items.first)
        let fork = try await client.newThread("wisp", fork: ThreadFork(cid: "from", key: item.key), group: group.id)
        let answer = try await client.threads("wisp")
        #expect(answer.threads.first { $0.id == fork.chat.id }?.groupID == group.id)
        do {
            let _: ThreadsResponse = try await client.post("/app/v1/threads/wisp/groups/assign", json: ["cid": fork.chat.id])
            Issue.record("Expected HTTP 400 for missing group_id")
        } catch {
            #expect((error as? APIError)?.status == 400)
            #expect((error as? APIError)?.code == "bad_request")
        }
        #expect(try await client.threads("wisp") == answer)
    }
}
