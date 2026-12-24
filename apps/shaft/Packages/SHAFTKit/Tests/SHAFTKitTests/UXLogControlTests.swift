import Foundation
import Testing
@testable import SHAFTKit

@MainActor
struct UXLogControlTests {
    @Test func serverDefaultOverrideAndUnpair() async throws {
        let fixture = UXFixture()
        let log = fixture.makeLog(controlled: true)
        let control = UXLogControl(log: log, defaults: fixture.defaults)
        let server = StubServer { _ in .json(200, #"{"default":true}"#) }
        #expect(control.followsServer)
        #expect(!control.isOn)
        control.attach(client: server.client)
        #expect(await eventually(within: .seconds(5)) { control.isOn })
        #expect(fixture.defaults.bool(forKey: "uxlog.serverDefault"))
        await control.sendNow()
        try checkPosts(server)
        server.setAnswer { _ in .json(404, "{}") }
        await control.refresh()
        #expect(control.isOn)
        #expect(fixture.defaults.bool(forKey: "uxlog.serverDefault"))

        log.record(.control, "button")
        log.flush()
        #expect(try fixture.rows().contains { $0["n"] as? String == "button" })
        control.isOn = false
        #expect(!control.followsServer)
        #expect(!log.isOn)
        #expect(try fixture.files().isEmpty)
        await control.refresh()
        #expect(!control.isOn)
        #expect(fixture.defaults.object(forKey: "uxlog.override") as? Bool == false)

        server.setAnswer { _ in .json(200, #"{"default":false}"#) }
        await control.refresh()
        control.isOn = true
        #expect(log.isOn)
        #expect(!fixture.defaults.bool(forKey: "uxlog.serverDefault"))
        log.record(.control, "button")
        log.flush()
        _ = try fixture.rows()
        control.attach(client: nil)
        #expect(!control.isOn)
        #expect(!log.isOn)
        #expect(fixture.defaults.object(forKey: "uxlog.serverDefault") == nil)
        #expect(fixture.defaults.object(forKey: "uxlog.override") as? Bool == true)
        #expect(try fixture.files().isEmpty)
    }

    @Test func originChangePurgesBatchesAndForgetsDefault() async throws {
        let fixture = UXFixture()
        let log = fixture.makeLog(controlled: true)
        let control = UXLogControl(log: log, defaults: fixture.defaults)
        let old = StubServer { request in
            request.method == "GET" ? .json(200, #"{"default":true}"#) : .json(503, "{}")
        }
        let fresh = StubServer { _ in .json(404, "{}") }
        control.attach(client: old.client)
        #expect(await eventually(within: .seconds(5)) { control.isOn })
        await control.sendNow()
        try checkPosts(old)
        log.record(.control, "button")
        log.flush()
        #expect(!(try fixture.rows()).isEmpty)

        control.attach(client: fresh.client)
        #expect(!control.isOn)
        #expect(control.followsServer)
        #expect(control.waiting == 0)
        #expect(fixture.defaults.object(forKey: "uxlog.serverDefault") == nil)
        #expect(try fixture.files().isEmpty)
        await control.sendNow()
        #expect(posts(fresh).isEmpty)
    }

    @Test func backlogRetainsOrderAcrossNetworkErrorsAndHTTPResponses() async throws {
        let fixture = UXFixture()
        let log = fixture.makeLog(controlled: true)
        let control = UXLogControl(log: log, defaults: fixture.defaults, clock: fixture.time.read)
        let steps = Steps()
        let server = StubServer { request in
            if request.method == "GET" { return .json(200, #"{"default":true}"#) }
            switch steps.next() {
            case 1: throw StubServer.NetworkDown()
            case 2: return .json(503, "{}")
            case 3: return .json(404, "{}")
            case 4: return .json(400, "{}")
            case 5: return .json(401, "{}")
            default: return .json(200, #"{"kept":1,"dropped":0}"#)
            }
        }
        let client = server.client
        control.attach(client: client)
        #expect(await eventually(within: .seconds(5)) { control.isOn })
        await control.sendNow()
        #expect(posts(server).count == 1)
        log.record(.control, "button")
        _ = log.closeSegment()
        log.record(.control, "link")
        _ = log.closeSegment()
        _ = try fixture.rows()
        let batches = try fixture.files().map { String($0.deletingPathExtension().lastPathComponent.prefix { $0 != "_" }) }
        #expect(batches.count == 3)

        await control.sendNow()
        #expect(posts(server).count == 1)
        fixture.time.set(5)
        await control.sendNow()
        #expect(posts(server).count == 2)
        fixture.time.set(14)
        await control.sendNow()
        #expect(posts(server).count == 2)
        fixture.time.set(15)
        await control.sendNow()
        #expect(posts(server).count == 3)
        await control.sendNow()
        #expect(posts(server).count == 3)
        #expect(try fixture.files().count == 3)

        await control.refresh()
        #expect(posts(server).count == 5)
        #expect(try fixture.files().count == 2)
        await control.sendNow()
        await control.refresh()
        #expect(posts(server).count == 5)

        control.attach(client: client)
        #expect(await eventually(within: .seconds(5)) { posts(server).count == 7 && control.waiting == 0 })
        #expect(try fixture.files().isEmpty)
        #expect(control.lastSent != nil)
        let sent = posts(server).compactMap { $0.json?["batch"] as? String }
        #expect(sent == [batches[0], batches[0], batches[0], batches[0], batches[1], batches[1], batches[2]])
        try checkPosts(server)
    }

    @Test func aReattachedProcessUploadsPersistedBatchesOldestFirst() async throws {
        let fixture = UXFixture()
        let server = StubServer { request in
            request.method == "GET" ? .json(200, #"{"default":true}"#) : .json(503, "{}")
        }
        let client = server.client
        do {
            let log = fixture.makeLog(controlled: true)
            let control = UXLogControl(log: log, defaults: fixture.defaults)
            control.attach(client: client)
            #expect(await eventually(within: .seconds(5)) { control.isOn })
            await control.sendNow()
            log.record(.control, "button")
            _ = log.closeSegment()
            _ = try fixture.rows()
        }
        let files = try fixture.files()
        try #require(files.count == 2)
        let version = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "0.0.0"
        let build = Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String ?? "0"
        let suffix = "_\(version)_\(build).jsonl"
        #expect(files.allSatisfy { $0.lastPathComponent.hasSuffix(suffix) })
        let saved = files.map { String($0.deletingPathExtension().lastPathComponent.prefix { $0 != "_" }) }
        try FileManager.default.moveItem(at: files[0], to: fixture.directory.appending(path: saved[0] + "_1.2.3_42.jsonl"))
        try FileManager.default.moveItem(at: files[1], to: fixture.directory.appending(path: saved[1] + ".jsonl"))
        let attempted = posts(server).count
        fixture.time.set(3 * 86_400)
        server.setAnswer { request in
            request.method == "GET" ? .json(404, "{}") : .json(200, "{}")
        }
        let log = fixture.makeLog(controlled: true)
        let control = UXLogControl(log: log, defaults: fixture.defaults)
        control.attach(client: client)
        #expect(control.isOn)
        #expect(await eventually(within: .seconds(5)) {
            posts(server).count == attempted + 3 && control.waiting == 0
        })
        let sent = posts(server).dropFirst(attempted).prefix(saved.count)
        #expect(sent.compactMap { $0.json?["batch"] as? String } == saved)
        let apps = sent.compactMap { $0.json?["app"] as? [String: String] }
        #expect(apps.compactMap { $0["version"] } == ["1.2.3", version])
        #expect(apps.compactMap { $0["build"] } == ["42", build])
        try checkPosts(server)
    }

    @Test func concurrentSendsShareOneUploadAndForegroundSends() async throws {
        let fixture = UXFixture()
        let log = fixture.makeLog(controlled: true)
        let control = UXLogControl(log: log, defaults: fixture.defaults)
        let server = StubServer { request in
            request.method == "GET" ? .json(200, #"{"default":true}"#) : .json(200, "{}")
        }
        control.attach(client: server.client)
        #expect(await eventually(within: .seconds(5)) { control.isOn })
        await control.sendNow()
        let initial = posts(server).count
        let gate = AsyncStream<Void>.makeStream()
        server.setAnswer { request in
            if request.method == "GET" { return .json(200, #"{"default":true}"#) }
            var answer = StubServer.Response.json(200, "{}")
            answer.beforeReply = {
                var iterator = gate.stream.makeAsyncIterator()
                _ = await iterator.next()
            }
            return answer
        }
        log.record(.control, "button")
        let first = Task { await control.sendNow() }
        #expect(await eventually(within: .seconds(5)) { posts(server).count == initial + 1 })
        let second = Task { await control.sendNow() }
        await Task.yield()
        gate.continuation.finish()
        await first.value
        await second.value
        #expect(posts(server).count == initial + 1)
        #expect(control.waiting == 0)

        log.background()
        log.foreground()
        #expect(await eventually(within: .seconds(5)) { posts(server).count > initial + 1 && control.waiting == 0 })
        try checkPosts(server)
    }

    private func posts(_ server: StubServer) -> [StubServer.Request] {
        server.requests.filter { $0.method == "POST" }
    }

    private func checkPosts(_ server: StubServer) throws {
        for request in posts(server) {
            #expect(request.path == "/app/v1/ux")
            #expect(request.header("Authorization") == server.credential.bearer)
            let json = try #require(request.json)
            #expect(Set(json.keys) == ["batch", "app", "events"])
            let app = try #require(json["app"] as? [String: String])
            #expect(Set(app.keys) == ["platform", "version", "build"])
            #expect(["macos", "ios"].contains(app["platform"] ?? ""))
            let batch = try #require(json["batch"] as? String)
            #expect(batch.range(of: #"\A[A-Za-z0-9-]{1,64}\z"#, options: .regularExpression) != nil)
            let rows = try #require(json["events"] as? [[String: Any]])
            #expect((1...200).contains(rows.count))
            for row in rows { try checkUXRow(row) }
        }
    }
}
