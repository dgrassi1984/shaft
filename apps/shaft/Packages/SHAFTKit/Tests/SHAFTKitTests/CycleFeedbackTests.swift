import Foundation
import Testing
@testable import SHAFTKit

struct CycleFeedbackTests {
    private func cycle() throws -> CycleDetail {
        let json = """
        {
          "id": "2026-12-10T09:00:00", "kind": "cycle",
          "planned": {"goal":"Check **totals**", "predictions":["One match"], "attention":[]},
          "did": {"tool_calls": 1, "what_happened":"Found two"},
          "result": {"judge_error":"", "surprises":["Duplicate"], "doubts":["Date range"],
                     "judge":{"reasoning":"One line counted twice","first_error":"Wrong date","error":""}},
          "left": {"next_action":{"action":"Check the dates"}, "unfinished":["Verify the result"]}
        }
        """
        return try SHAFTJSON.decoder().decode(CycleDetail.self, from: Data(json.utf8))
    }

    @Test func readableCycleFollowsThePageAndNamesTheSource() throws {
        var detail = try cycle()
        #expect(CycleWords.readable(detail) == """
        Goal
        Check totals

        What happened
        Found two

        Why, says the judge
        One line counted twice
        First error: Wrong date

        Then
        Check the dates

        Predictions
        One match

        Surprises
        Duplicate

        Doubts
        Date range

        Unfinished
        Verify the result
        """)
        let source = "From your \(CycleWords.episode(detail))"
        #expect(Quote.selectionText(" Found two ", source: source) == "From your cycle of 2026-12-10 09:00\nFound two")
        #expect(Quote.selectionText(" Found two ", source: "") == "Found two")
        #expect(Quote.selectionText("  ", source: source).isEmpty)
        detail.planned?.goal = String(repeating: "x", count: 201)
        let capped = "About your cycle of 2026-12-10 09:00: " + String(repeating: "x", count: 200)
        #expect(CycleWords.feedbackQuote(detail) == capped)
    }

    @Test(arguments: ["sleep", "reflection"])
    func otherEpisodesUseTheirContentAndKind(kind: String) throws {
        var detail = try cycle()
        detail.kind = kind
        detail.planned = nil
        detail.content = "# Review\n\n- [x] **Done**"
        #expect(CycleWords.readable(detail) == "Review\nDone")
        #expect(CycleWords.feedbackQuote(detail) == "About your \(kind) of 2026-12-10 09:00")
    }

    @Test func readablePlansIncludeCollapsedMarkdown() throws {
        let json = """
        {
          "now": {}, "check": {"next":"never", "skipped":"", "paused":false},
          "next_step": {"action":"Verify dates", "revise_if":"Totals match"},
          "unfinished": ["Verify the result"], "commitments": [], "commitments_error": "",
          "queue": {"state":"ok", "open":1, "overdue":0, "error":"",
                    "rows":[{"id":1, "task":"Compare notes", "overdue":false}]},
          "goals": "# Confirm **totals**", "goals_error": "",
          "improvement": {"text":"- [ ] Read the source"}, "improvement_error": ""
        }
        """
        let plan = try SHAFTJSON.decoder().decode(CyclePlan.self, from: Data(json.utf8))
        #expect(CycleWords.readable(plan) == """
        Left unfinished
        Verify the result

        Its next step
        Verify dates
        Revise if: Totals match

        Task queue
        Compare notes

        Goals
        Confirm totals

        Improvement plan
        Read the source
        """)
    }

    @Test @MainActor func backgroundFeedbackKeepsTheDraftAndMidUntilAccepted() async throws {
        let server = StubServer { _ in .json(409, #"{"error":{"code":"refused","message":"Try again."}}"#) }
        let store = CyclesStore(client: server.client, instance: "example")
        let detail = try cycle()
        let quote = CycleWords.feedbackQuote(detail)
        store.setFeedbackText("  Check it again.  ", for: detail.id)
        store.setFeedbackText("Keep this plan draft.", for: "plans")

        await store.sendFeedback(page: detail.id, quote: quote, cid: "web-topic")
        #expect(store.ratingError?.message == "Try again.")
        #expect(store.feedbackText(for: detail.id) == "  Check it again.  ")
        #expect(store.feedbackText(for: "plans") == "Keep this plan draft.")

        store.setFeedbackText("Check it again.\n", for: detail.id)      // only its spaces changed: the same message
        server.setAnswer { _ in .json(200, #"{"said":"Queued for the next cycle.","chat":null,"file":"note"}"#) }
        await store.sendFeedback(page: detail.id, quote: quote, cid: "web-topic")
        #expect(store.ratingError == nil)
        #expect(store.ratingSaid == "Queued for the next cycle.")
        #expect(store.feedbackText(for: detail.id).isEmpty)
        #expect(store.feedbackText(for: "plans") == "Keep this plan draft.")

        store.setFeedbackText("One more thing.", for: detail.id)
        await store.sendFeedback(page: detail.id, quote: quote, cid: "web-topic")
        let requests = server.requests
        try #require(requests.count == 3)
        let forms = try requests.map { request in
            #expect(request.method == "POST")
            #expect(request.path == "/app/v1/chat/example/send")
            let contentType = try #require(request.header("Content-Type"))
            return try ParsedMultipart(body: request.body, contentType: contentType)
        }
        let first = forms[0]
        #expect(first.field("mode") == "background")
        #expect(first.field("cid") == "web-topic")
        #expect(first.field("text") == "")
        let expected = [Quote(quote: "About your cycle of 2026-12-10 09:00: Check **totals**",
                              answer: "Check it again.")]
        for form in forms.prefix(2) {
            let quotes = Data(try #require(form.field("quotes")).utf8)
            #expect(try JSONDecoder().decode([Quote].self, from: quotes) == expected)
        }
        let mid = try #require(first.field("mid"))
        #expect(!mid.isEmpty)
        #expect(forms[1].field("mid") == mid)
        #expect(try #require(forms[2].field("mid")) != mid)
    }

    /// 2027-01-02: Disabling the feedback field on iOS accepts autocorrect after Send.
    @Test @MainActor func feedbackKeepsTheTextCapturedAtSend() async throws {
        let server = StubServer { _ in .json(409, #"{"error":{"code":"refused","message":"Try again."}}"#) }
        let store = CyclesStore(client: server.client, instance: "example")
        let quote = "About your plans"
        store.setFeedbackText("second line", for: "plans")
        let textAtSend = store.feedbackText(for: "plans")
        store.setFeedbackText("Second", for: "plans")

        await store.sendFeedback(page: "plans", quote: quote, cid: nil, text: textAtSend)
        #expect(store.ratingError?.message == "Try again.")
        #expect(store.feedbackText(for: "plans") == "second line")

        // iOS changes the field again on the retry: the same words still go under the first id.
        store.setFeedbackText("Second", for: "plans")
        await store.sendFeedback(page: "plans", quote: quote, cid: nil, text: textAtSend)
        await store.sendFeedback(page: "plans", quote: quote, cid: nil, text: "Other words")
        let forms = try server.requests.map { request in
            try ParsedMultipart(body: request.body, contentType: try #require(request.header("Content-Type")))
        }
        try #require(forms.count == 3)
        let expected = [Quote(quote: quote, answer: "second line")]
        for form in forms.prefix(2) {
            let quotes = Data(try #require(form.field("quotes")).utf8)
            #expect(try JSONDecoder().decode([Quote].self, from: quotes) == expected)
        }
        let mid = try #require(forms[0].field("mid"))
        #expect(forms[1].field("mid") == mid)
        #expect(try #require(forms[2].field("mid")) != mid)
    }

    /// Bug: words edited after a send whose answer was lost went under its id, and the server kept the old ones.
    @Test @MainActor func editedFeedbackIsANewMessage() async throws {
        let server = StubServer { _ in throw StubServer.NetworkDown() }
        let store = CyclesStore(client: server.client, instance: "example")
        store.setFeedbackText("First words", for: "plans")
        await store.sendFeedback(page: "plans", quote: "About your plans", cid: nil)
        store.setFeedbackText("Other words", for: "plans")
        server.setAnswer { _ in .json(200, #"{"said":"Queued.","chat":null,"file":"note"}"#) }
        await store.sendFeedback(page: "plans", quote: "About your plans", cid: nil)
        let mids = try server.requests.map { request in
            try ParsedMultipart(body: request.body, contentType: try #require(request.header("Content-Type"))).field("mid")
        }
        try #require(mids.count == 2)
        #expect(mids[0] != mids[1])
        #expect(!store.feedbackInFlight("plans"))
    }
}
