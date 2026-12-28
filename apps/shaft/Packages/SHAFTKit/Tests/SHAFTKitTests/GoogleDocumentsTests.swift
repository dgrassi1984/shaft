import Foundation
import Testing
@testable import SHAFTKit

struct GoogleDocumentsTests {
    private static let doc = #"{"account":"work","file":"example-doc","name":"Agenda"}"#
    private static let access = """
        {"instance":"example","browser":{"run":false},"web_search":false,"telegram":false,
         "mail":[],"calendar":[],"drive":[],"chat":[],"google_accounts":[{"alias":"home","address":"op@example.com","scopes":[]}]}
        """

    @Test func feedDecodesPendingAndSettledEditsAndAcceptsOlderServers() throws {
        func sent(_ extra: String = "") throws -> SentItem {
            try SHAFTJSON.decoder().decode(SentItem.self, from: Data(("""
                {"key":"s1","file":"q.md","ts":"2026-12-24T11:00:00+01:00","kind":"question","read":false,
                 "text":"Markdown fallback","attachments":[]\(extra)}
                """).utf8))
        }
        let fields = #""account":"work","title":"Agenda","note":"Fix a date","url":"https://docs.google.com/document/d/example-doc/edit","changes":[{"tab":"Main","before":"Monday","after":"Tuesday"}]"#
        let pending = try #require(try sent("""
            ,"doc_edit":{\(fields),"state":"pending","applied":null,"said":null}
            """).docEdit)
        #expect(pending.state == "pending")
        #expect(pending.account == "work")
        #expect(pending.title == "Agenda")
        #expect(pending.note == "Fix a date")
        #expect(pending.url.host() == "docs.google.com")
        #expect(pending.changes == [.init(tab: "Main", before: "Monday", after: "Tuesday")])
        #expect(pending.applied == nil)
        #expect(pending.said == nil)
        let applied = try #require(try sent("""
            ,"doc_edit":{\(fields),"state":"applied","applied":"2026-12-24T11:01:00","said":"The change is in the document."}
            """).docEdit)
        #expect(applied.state == "applied")
        #expect(applied.applied == "2026-12-24T11:01:00")
        #expect(applied.said == "The change is in the document.")
        #expect(try sent().docEdit == nil)
    }

    @Test func documentsStayVisibleAfterSignOutAndAreCountedByAccount() throws {
        let older = try SHAFTJSON.decoder().decode(AccessResponse.self, from: Data(Self.access.utf8))
        #expect(older.docs == nil)
        #expect(AccessChanges.docs(alias: "work", current: older).isEmpty)
        let new = String(Self.access.dropLast()) + """
            ,"docs":[\(Self.doc),{"account":"work","file":"example-two","name":"Notes"},
            {"account":"home","file":"example-three","name":"List"}]}
            """
        let current = try SHAFTJSON.decoder().decode(AccessResponse.self, from: Data(new.utf8))
        #expect(AccessChanges.docs(alias: "work", current: current).map(\.name) == ["Agenda", "Notes"])
        #expect(AccessChanges.accounts(current: current).map(\.alias) == ["home", "work"])
        #expect(AccessChanges.accounts(current: current).last?.address == "")
        #expect(AccessChanges.summary(alias: "work", current: current) == ["changes to 2 documents"])
        #expect(AccessChanges.summary(alias: "home", current: current) == ["changes to 1 document"])
    }

    @Test func grantRevokeAndPickerUseTheSpecifiedRequests() async throws {
        let url = "https://accounts.google.com/o/oauth2/v2/auth"
        let server = StubServer { request in
            if request.path.hasSuffix("/access/example") { return .json(200, Self.access) }
            if request.method == "POST" { return .json(200, #"{"url":"\#(url)"}"#) }
            return .json(200, #"{"state":"done","granted":[\#(Self.doc)],"refused":["Another document was refused."],"error":""}"#)
        }
        let client = server.client
        let link = "https://docs.google.com/document/d/example-doc/edit"
        _ = try await client.grantAccess("example", AccessChanges.document(alias: "work", linkOrID: link, on: true))
        _ = try await client.grantAccess("example", AccessChanges.document(alias: "work", linkOrID: "example-doc", on: false))
        let page = try await client.startGoogleDocuments("work", instance: "example")
        #expect(page.absoluteString == url)
        let result = try await client.googleDocuments("work")
        #expect(result.state == "done")
        #expect(result.granted == [.init(account: "work", file: "example-doc", name: "Agenda")])
        #expect(result.refused == ["Another document was refused."])
        #expect(result.error == "")

        let requests = server.requests
        try #require(requests.count == 4)
        #expect(requests.map { "\($0.method) \($0.path)" } == [
            "POST /app/v1/access/example", "POST /app/v1/access/example",
            "POST /app/v1/google/work/documents", "GET /app/v1/google/work/documents",
        ])
        #expect(requests[0].json as? [String: String] == ["grant": "docs", "action": "grant", "alias": "work", "what": link])
        #expect(requests[1].json as? [String: String] == ["grant": "docs", "action": "revoke", "alias": "work", "what": "example-doc"])
        #expect(requests[2].json as? [String: String] == ["name": "example"])
        #expect(requests[3].body.isEmpty)
    }

    @Test @MainActor func failedApplyCanRetryWithTheSameOrdinaryAnswer() async throws {
        let server = StubServer { _ in .json(502, #"{"error":{"code":"not_applied","message":"Try again."}}"#) }
        let answers = QuestionAnswers()
        await answers.send(file: "q.md", cid: "thread", picked: [0], other: nil, isDraft: true,
                           instance: "example", client: server.client)
        #expect(answers.pending["q.md"]?.error?.code == "not_applied")
        #expect(answers.pending["q.md"]?.answer == nil)
        server.setAnswer { request in
            if request.json?["picked"] as? [Int] == [1] {
                return .json(200, #"{"said":"Not applied.","answer":{"picked":[1],"ts":"2026-12-24T11:01:00+01:00"}}"#)
            }
            return .json(200, #"{"said":"The change is in the document.","answer":{"picked":[0],"ts":"2026-12-24T11:01:00+01:00"}}"#)
        }
        await answers.retry(file: "q.md", instance: "example", client: server.client)
        #expect(answers.pending["q.md"]?.said == "The change is in the document.")
        #expect(answers.pending["q.md"]?.answer?.picked == [0])

        await answers.send(file: "other.md", cid: "thread", picked: [1], other: nil, isDraft: true,
                           instance: "example", client: server.client)
        #expect(answers.pending["other.md"]?.answer?.picked == [1])
        let requests = server.requests
        try #require(requests.count == 3)
        #expect(requests.allSatisfy { $0.method == "POST" && $0.path == "/app/v1/chat/example/answer" })
        #expect(requests[0].body == requests[1].body)
        for (request, index) in zip(requests, [0, 0, 1]) {
            let body = try #require(request.json)
            #expect(body["picked"] as? [Int] == [index])
            #expect(Set(body.keys) == ["cid", "file", "mid", "picked", "surface"])
        }
    }

    @Test func wordDiffPreservesTextAndFallsBackForRewrites() {
        #expect(WordDiff.runs(before: "Meet  Monday.", after: "Meet  Tuesday.") == [
            .init(.same, "Meet  "), .init(.removed, "Monday"), .init(.added, "Tuesday"), .init(.same, "."),
        ])
        #expect(WordDiff.runs(before: "Meet, Monday.", after: "Meet, Monday!") == [
            .init(.same, "Meet, Monday"), .init(.removed, "."), .init(.added, "!"),
        ])
        #expect(WordDiff.runs(before: "We bake bread.", after: "They grow flowers.") == [
            .init(.removed, "We bake bread."), .init(.added, "They grow flowers."),
        ])
        #expect(WordDiff.runs(before: "Remove it.", after: "") == [.init(.removed, "Remove it.")])
        #expect(WordDiff.runs(before: "", after: "Insert it.") == [.init(.added, "Insert it.")])
        #expect(WordDiff.runs(before: "Unchanged", after: "Unchanged") == [.init(.same, "Unchanged")])
        let before = "Café\nBooked\tBooked 🎟"
        let after = "Cafe\u{301}\nBooked\tPostponed 🎟"
        let runs = WordDiff.runs(before: before, after: after)
        #expect(Array(runs.filter { $0.kind != .added }.map(\.text).joined().utf8) == Array(before.utf8))
        #expect(Array(runs.filter { $0.kind != .removed }.map(\.text).joined().utf8) == Array(after.utf8))
    }
}
