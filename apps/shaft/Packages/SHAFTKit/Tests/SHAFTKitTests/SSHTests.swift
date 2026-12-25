import Foundation
import Testing
@testable import SHAFTKit

@MainActor
struct SSHTests {
    nonisolated private static let scan = """
        {"host":"box.example.com","port":2222,"host_key":"ssh-ed25519 ExampleNewKey",
         "key_type":"ssh-ed25519","fingerprint":"SHA256:New"}
        """
    nonisolated private static let runs = """
        {"runs":[{"id":"run-example","at":"2026-12-25T10:00:00+01:00","what":"[example](https://example.com)",
         "how":"approved","state":"done","exit":0,"seconds":0.25}]}
        """

    nonisolated private static func hosts(label: String = "Example box", mode: String = "ask",
                                          state: String = "host_key_changed") -> String {
        """
        {"hosts":[{"id":"h-example","label":"\(label)","host":"box.example.com","port":2222,"user":"example",
          "mode":"\(mode)","state":"\(state)","key_type":"ssh-ed25519","fingerprint":"SHA256:Old",
          "public_key":"restrict ssh-ed25519 ExamplePublicKey","tested":null,"problem":null}],"added":"h-example"}
        """
    }

    @Test func decodesKnownAndUnknownValues() throws {
        let decoder = SHAFTJSON.decoder()
        let known = try decoder.decode(SSHHosts.self, from: Data(Self.hosts().utf8))
        #expect(known.added == "h-example")
        #expect(known.hosts.first?.mode == .ask)
        #expect(known.hosts.first?.state == .hostKeyChanged)
        #expect(known.hosts.first?.keyType == "ssh-ed25519")
        #expect(known.hosts.first?.publicKey == "restrict ssh-ed25519 ExamplePublicKey")
        #expect(known.hosts.first?.tested == nil)
        #expect(known.hosts.first?.problem == nil)
        let future = try decoder.decode(SSHHosts.self, from: Data(Self.hosts(mode: "future", state: "future").utf8))
        #expect(future.hosts.count == 1)
        #expect(future.hosts.first?.mode == .unknown)
        #expect(future.hosts.first?.state == .unknown)
        let log = try decoder.decode(SSHRunLog.self, from: Data(Self.runs.utf8))
        #expect(log.runs.first?.what == "[example](https://example.com)")
        #expect(log.runs.first?.state == .done)
        #expect(log.runs.first?.exit == 0)
        #expect(log.runs.first?.seconds == 0.25)
        #expect(log.runs.first?.at == SHAFTJSON.parseStamp("2026-12-25T09:00:00Z"))
        let futureLog = Self.runs.replacingOccurrences(of: "\"done\"", with: "\"future\"")
        #expect(try decoder.decode(SSHRunLog.self, from: Data(futureLog.utf8)).runs.first?.state == .unknown)
    }

    @Test func sendsDocumentedRoutesAndBodies() async throws {
        let server = StubServer { request in
            if request.path.hasSuffix("/scan") { return .json(200, Self.scan) }
            if request.path.hasSuffix("/log") { return .json(200, Self.runs) }
            return .json(200, Self.hosts())
        }
        let client = server.client
        let instance = "example"
        let id = "h-example/part?x#y%z"
        _ = try await client.sshHosts(instance)
        let scan = try await client.scanSSHHost(instance, host: "box.example.com", port: 2222)
        _ = try await client.addSSHHost(instance, label: "Example box", host: scan.host, port: scan.port,
                                        user: "example", hostKey: scan.hostKey)
        _ = try await client.testSSHHost(instance, id: id)
        _ = try await client.setSSHHostMode(instance, id: id, mode: .free)
        _ = try await client.trustSSHHost(instance, id: id, hostKey: scan.hostKey)
        _ = try await client.removeSSHHost(instance, id: id)
        _ = try await client.sshHostLog(instance, id: id)
        let requests = server.requests
        let root = "/app/v1/ssh/example"
        let host = root + "/h-example%2Fpart%3Fx%23y%25z"
        #expect(requests.map(\.method) == ["GET", "POST", "POST", "POST", "POST", "POST", "POST", "GET"])
        #expect(requests.map { $0.url.path(percentEncoded: true) } == [
            root, root + "/scan", root, host + "/test", host + "/mode", host + "/trust", host + "/remove", host + "/log",
        ])
        #expect(requests.allSatisfy { $0.url.query() == nil && $0.url.fragment() == nil })
        try #require(requests.count == 8)
        #expect(requests[0].body.isEmpty)
        #expect(requests[7].body.isEmpty)
        expectBody(requests[1], ["host": "box.example.com", "port": 2222])
        expectBody(requests[2], ["label": "Example box", "host": "box.example.com", "port": 2222,
                                 "user": "example", "host_key": "ssh-ed25519 ExampleNewKey"])
        expectBody(requests[3], [:])
        expectBody(requests[4], ["mode": "free"])
        expectBody(requests[5], ["host_key": "ssh-ed25519 ExampleNewKey"])
        expectBody(requests[6], [:])
    }

    @Test func list404HidesTheFeature() async {
        let server = StubServer { _ in .json(404, #"{"error":{"code":"not_found","message":"Missing"}}"#) }
        let store = InstanceSSHStore(client: server.client, instance: "example")
        await store.load()
        #expect(store.unsupported)
        #expect(store.hosts == nil)
        #expect(store.loadError == nil)
    }

    @Test func oldInstanceReplyDoesNotReachTheCurrentStore() async throws {
        let entered = Flag()
        let release = AsyncStream<Void>.makeStream()
        defer { release.continuation.finish() }
        let server = StubServer { request in
            if request.path.hasSuffix("/example-old") {
                var response = StubServer.Response.json(200, Self.hosts(label: "Example old"))
                response.beforeReply = {
                    entered.value = true
                    for await _ in release.stream {}
                }
                return response
            }
            return .json(200, Self.hosts(label: "Example current"))
        }
        let client = server.client
        let old = InstanceSSHStore(client: client, instance: "example-old")
        let current = InstanceSSHStore(client: client, instance: "example-current")
        let pending = Task { await old.load() }
        try #require(await eventually(within: .seconds(3)) { entered.value })
        #expect(!old.matches(client: client, instance: current.instance))
        #expect(current.matches(client: client, instance: current.instance))
        await current.load()
        release.continuation.finish()
        await pending.value
        #expect(old.hosts?.first?.label == "Example old")
        #expect(current.hosts?.first?.label == "Example current")
    }

    @Test func trustUsesOnlyTheScannedKeyAfterConfirmation() async throws {
        let server = StubServer { request in
            if request.path.hasSuffix("/scan") { return .json(200, Self.scan) }
            if request.path.hasSuffix("/trust") { return .json(200, Self.hosts(state: "ok")) }
            return .json(200, Self.hosts())
        }
        let client = server.client
        let store = InstanceSSHStore(client: client, instance: "example")
        let other = InstanceSSHStore(client: client, instance: "example-other")
        await store.load()
        await other.load()
        let host = try #require(store.hosts?.first)
        let review = try await store.scanNewKey(for: host)
        #expect(review.host.fingerprint == "SHA256:Old")
        #expect(review.scan.fingerprint == "SHA256:New")
        await #expect(throws: APIError.self) { try await other.trust(review) }
        #expect(server.requests.map(\.path) == ["/app/v1/ssh/example", "/app/v1/ssh/example-other",
                                                "/app/v1/ssh/example/scan"])
        try await store.trust(review)
        let trust = try #require(server.requests.last)
        #expect(trust.path == "/app/v1/ssh/example/h-example/trust")
        expectBody(trust, ["host_key": "ssh-ed25519 ExampleNewKey"])
        #expect(store.hosts?.first?.state == .ok)
    }

    @Test func demoSSHFlow() async throws {
        let demo = DemoServer.start(replyNow: { Date() })
        defer { DemoServer.finish(demo.id) }
        let client = APIClient(credential: .init(baseURL: DemoServer.baseURL, device: "example", secret: "example",
                                                 name: "example", login: "example@example.com"), session: demo.session)
        let store = InstanceSSHStore(client: client, instance: "tundra")
        await store.load()
        let sample = try #require(store.hosts?.first)
        #expect(sample.state == .hostKeyChanged)
        #expect(try await store.test(id: sample.id).problem != nil)
        #expect(try await store.log(id: sample.id).first?.state == .done)
        let review = try await store.scanNewKey(for: sample)
        try await store.trust(review)
        let tested = try await store.test(id: sample.id)
        #expect(tested.tested != nil)
        #expect(tested.problem == nil)

        let scan = try await store.scan(host: "second.example.com", port: 2222)
        let added = try await store.add(label: "Example second box", user: "example", scan: scan)
        #expect(added.port == 2222)
        #expect(added.mode == .ask)
        #expect(added.publicKey.hasPrefix("restrict ssh-ed25519 "))
        try await store.setMode(id: added.id, mode: .free)
        #expect(store.hosts?.first(where: { $0.id == added.id })?.mode == .free)
        try await store.remove(id: added.id)
        #expect(store.hosts?.map(\.id) == [sample.id])
        await #expect(throws: APIError.self) { try await store.log(id: added.id) }
    }

    private func expectBody(_ request: StubServer.Request, _ expected: [String: Any]) {
        #expect(request.header("Content-Type") == "application/json")
        #expect(request.json.map { NSDictionary(dictionary: $0).isEqual(to: expected) } == true)
    }
}
