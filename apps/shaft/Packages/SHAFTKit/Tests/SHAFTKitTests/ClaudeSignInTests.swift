import Foundation
@testable import SHAFTKit
import Testing

@MainActor
struct ClaudeSignInTests {
    nonisolated private static let plan = "/app/v1/plans/claude"
    nonisolated private static let login = plan + "/login"
    nonisolated private static let authorize = "https://claude.ai/oauth/authorize?state=example"
    nonisolated private static let startResponse = StubServer.Response.json(200, #"{"url":"\#(authorize)"}"#)
    nonisolated private static let missing = StubServer.Response.json(200, #"{"login":"missing","long_lived":false}"#)
    nonisolated private static let signedIn = StubServer.Response.json(200, #"{"login":"ok","long_lived":true,"expires":"2027-12-28"}"#)
    nonisolated private static let notFound = StubServer.Response.json(404, #"{"error":{"code":"not_found","message":"Not found."}}"#)

    @Test func followsCheckingToDoneAndRefreshesThePlan() async {
        let server = StubServer { request in
            if request.path == Self.plan { return Self.missing }
            if request.method == "GET" { return .json(200, #"{"state":"none"}"#) }
            return Self.startResponse
        }
        let signIn = ClaudeSignIn(client: server.client)
        await signIn.refresh()
        #expect(signIn.plan?.login == .missing)
        #expect(await signIn.start()?.absoluteString == Self.authorize)

        server.setAnswer { _ in .json(200, #"{"state":"checking"}"#) }
        let following = Task { await signIn.follow() }
        defer { following.cancel() }
        let checking = await eventually { signIn.phase == .checking }
        #expect(checking)
        guard checking else { return }
        server.setAnswer { request in
            request.path == Self.plan ? Self.signedIn : .json(200, #"{"state":"done"}"#)
        }
        #expect(await eventually { signIn.phase == .idle })
        #expect(signIn.plan?.login == .ok)
        #expect(signIn.plan?.longLived == true)
        #expect(signIn.plan?.expires == "2027-12-28")
    }

    @Test func adoptsWaitingAndSubmitsTrimmedCodeOnce() async throws {
        let server = StubServer { request in
            switch (request.method, request.path) {
            case ("POST", Self.login + "/code"): .json(200, #"{"state":"waiting"}"#)
            case ("GET", Self.login): .json(200, #"{"state":"waiting","url":"\#(Self.authorize)"}"#)
            case ("GET", Self.plan): Self.missing
            default: Self.notFound
            }
        }
        let signIn = ClaudeSignIn(client: server.client)
        await signIn.refresh()
        #expect(signIn.phase == .waiting(URL(string: Self.authorize)!))
        #expect(signIn.isPolling)
        #expect(server.requests.map(\.method) == ["GET", "GET"])
        await signIn.submit(code: " example-code\n")
        #expect(signIn.codeSubmitted)
        await signIn.submit(code: "example-code")
        let requests = server.requests.filter { $0.path == Self.login + "/code" }
        let request = try #require(requests.first)
        #expect(requests.count == 1)
        #expect(request.json?["code"] as? String == "example-code")
        #expect(request.url.query == nil)
        server.setAnswer { request in
            request.path == Self.plan ? Self.signedIn : .json(200, #"{"state":"done"}"#)
        }
        await signIn.poll()
        #expect(signIn.plan?.login == .ok)
    }

    @Test func adoptsCheckingAndPollsToDone() async {
        let server = StubServer { request in
            request.path == Self.plan ? Self.missing : .json(200, #"{"state":"checking"}"#)
        }
        let signIn = ClaudeSignIn(client: server.client)
        await signIn.refresh()
        #expect(signIn.phase == .checking)
        #expect(signIn.isPolling)
        server.setAnswer { request in
            request.path == Self.plan ? Self.signedIn : .json(200, #"{"state":"done"}"#)
        }
        await signIn.poll()
        #expect(signIn.phase == .idle)
        #expect(signIn.plan?.login == .ok)
    }

    @Test(arguments: [
        #"{"state":"none"}"#, #"{"state":"done"}"#, #"{"state":"failed","error":"Code refused."}"#,
        #"{"state":"waiting","url":"https://claude.ai.example/authorize"}"#,
    ])
    func ignoresInactiveOrUntrustedAttempts(_ body: String) async {
        let server = StubServer { request in
            request.path == Self.plan ? Self.missing : .json(200, body)
        }
        let signIn = ClaudeSignIn(client: server.client)
        await signIn.refresh()
        #expect(signIn.phase == .idle)
        #expect(signIn.problem == nil)
        #expect(signIn.plan?.login == .missing)
    }

    @Test(arguments: [404, 503])
    func loginLookupFailureKeepsThePlanVisible(_ status: Int) async {
        let server = StubServer { request in
            request.path == Self.plan ? Self.missing : .json(status, "{}")
        }
        let signIn = ClaudeSignIn(client: server.client)
        await signIn.refresh()
        #expect(signIn.phase == .idle)
        #expect(signIn.problem == nil)
        #expect(signIn.showsPanel)
        #expect(signIn.plan?.login == .missing)
    }

    @Test func startWinsAgainstAnInFlightRefresh() async throws {
        let release = AsyncStream<Void>.makeStream()
        defer { release.continuation.finish() }
        var held = StubServer.Response.json(200, #"{"state":"checking"}"#)
        held.beforeReply = { for await _ in release.stream { break } }
        let checking = held
        let server = StubServer { request in
            if request.path == Self.plan { return Self.missing }
            return request.method == "POST" ? Self.startResponse : checking
        }
        let signIn = ClaudeSignIn(client: server.client)
        let refresh = Task { await signIn.refresh() }
        try #require(await eventually(within: .seconds(3)) { server.requests.contains { $0.path == Self.login } })
        #expect(await signIn.start()?.absoluteString == Self.authorize)
        release.continuation.yield(())
        await refresh.value
        #expect(signIn.phase == .waiting(URL(string: Self.authorize)!))
    }

    @Test func refusedCodeShowsTheServerFailureAndAllowsTryingAgain() async {
        let server = StubServer { request in
            if request.path == Self.login + "/code" { return .json(200, #"{"state":"waiting"}"#) }
            if request.method == "POST" { return Self.startResponse }
            return .json(200, #"{"state":"failed","error":"Claude did not accept the code."}"#)
        }
        let signIn = ClaudeSignIn(client: server.client)
        _ = await signIn.start()
        await signIn.submit(code: "example-code")
        await signIn.poll()
        #expect(signIn.phase == .failed)
        #expect(signIn.problem == .server("Claude did not accept the code."))
        #expect(await signIn.start() != nil)
        #expect(!signIn.codeSubmitted)
        #expect(signIn.problem == nil)
    }

    @Test func conflictRequiresExplicitRestart() async {
        let server = StubServer { request in
            if request.json?["restart"] as? Bool == true { return Self.startResponse }
            return .json(409, #"{"error":{"code":"refused","message":"Claude sign-in is already in progress."}}"#)
        }
        let signIn = ClaudeSignIn(client: server.client)
        #expect(await signIn.start(restart: true) == nil)
        #expect(server.requests.isEmpty)
        #expect(await signIn.start() == nil)
        #expect(signIn.phase == .confirmRestart)
        #expect(await signIn.start() == nil)
        #expect(server.requests.count == 1)
        #expect(await signIn.start(restart: true)?.absoluteString == Self.authorize)
        #expect(server.requests.count == 2)
    }

    @Test func cancelDeletesTheAttemptAndStopsPolling() async {
        let server = StubServer { request in
            switch (request.method, request.path) {
            case ("POST", Self.login): Self.startResponse
            case ("DELETE", Self.login): .json(200, #"{"state":"none"}"#)
            case ("GET", Self.plan): Self.missing
            default: Self.notFound
            }
        }
        let signIn = ClaudeSignIn(client: server.client)
        _ = await signIn.start()
        await signIn.cancel()
        #expect(signIn.phase == .idle)
        #expect(!signIn.isPolling)
        await signIn.poll()
        #expect(server.requests.map(\.method) == ["POST", "DELETE", "GET"])
    }

    @Test(arguments: ["https://claude.ai.example/authorize", "http://claude.ai/authorize"])
    func rejectsUntrustedBrowserURL(_ url: String) async {
        let server = StubServer { _ in .json(200, #"{"url":"\#(url)"}"#) }
        let signIn = ClaudeSignIn(client: server.client)
        #expect(await signIn.start() == nil)
        #expect(signIn.phase == .failed)
        #expect(signIn.problem == .invalidPage)
    }

    @Test func rejectsUntrustedURLFromPolling() async {
        let server = StubServer { request in
            if request.method == "POST" { return Self.startResponse }
            return .json(200, #"{"state":"waiting","url":"https://example.com/authorize"}"#)
        }
        let signIn = ClaudeSignIn(client: server.client)
        _ = await signIn.start()
        await signIn.poll()
        #expect(signIn.phase == .failed)
        #expect(signIn.problem == .invalidPage)
    }

    @Test func olderServerHidesThePanel() async {
        let server = StubServer { _ in Self.notFound }
        let signIn = ClaudeSignIn(client: server.client)
        await signIn.refresh()
        #expect(!signIn.available)
        #expect(!signIn.showsPanel)
        #expect(signIn.problem == nil)
        #expect(await signIn.start() == nil)
        #expect(server.requests.map(\.path) == [Self.plan])
        server.setAnswer { _ in Self.missing }
        await signIn.refresh()
        #expect(signIn.showsPanel)
    }
}
