import Foundation
import Testing
@testable import SHAFTKit

@MainActor
struct CommitmentsTests {
    nonisolated static let page = #"""
    {"jobs_off": false, "jobs_error": "", "commitments_error": "", "not_run": ["plugins/x: schedule not run — no main.py"],
     "changing": ["drafts"],
     "jobs": [
      {"plugin": "refresh", "description": "Daily refresh of the dashboard data.", "every_minutes": 1440,
       "now_every_minutes": 2880, "can_wake": false, "long": false, "publishes": ["notes/x.md"],
       "last_run": "2026-12-21T06:00:00+01:00", "last_ok": "2026-12-19T06:00:04+01:00",
       "next_run": "2026-12-23T06:00:00+01:00", "running_since": null, "fails": 2,
       "last_error": "Traceback: KeyError 'rows'", "state": "failing", "recent": {"runs": 12, "failed": 2},
       "runs": [{"at": "2026-12-21T06:00:00+01:00", "outcome": "failed", "seconds": 3.5, "delivered": false,
                 "woke": false, "published": [], "error": "KeyError 'rows'"}]},
      {"plugin": "watcher", "description": "", "every_minutes": 10, "now_every_minutes": 10, "can_wake": true,
       "long": false, "publishes": [], "last_run": "2026-12-21T18:16:41+01:00", "last_ok": "2026-12-21T18:06:32+01:00",
       "next_run": "2026-12-21T18:26:41+01:00", "running_since": "2026-12-21T18:16:41+01:00", "fails": 0,
       "last_error": null, "state": "running", "recent": {"runs": 50, "failed": 0}, "runs": []},
      {"plugin": "brief", "description": "Morning brief", "every_minutes": 15, "now_every_minutes": 15,
       "can_wake": true, "long": false, "publishes": [], "last_run": null, "last_ok": null, "next_run": null,
       "running_since": null, "fails": 0, "last_error": null, "state": "not run yet",
       "recent": {"runs": 0, "failed": 0}, "runs": []}],
     "commitments": [
      {"id": "c1221-0845-1", "promise": "Remind about the museum visit", "due": "2026-12-20T09:00:00+01:00",
       "status": "overdue", "made_to": "operator", "criterion": "a message sent", "self": false},
      {"id": "c1216-1930-1", "promise": "Weekly check of the paper", "due": "2026-12-23",
       "status": "open", "made_to": "self", "criterion": "the check is in notes", "self": true}]}
    """#

    private func decoded() throws -> InstanceCommitments {
        try SHAFTJSON.decoder().decode(InstanceCommitments.self, from: Data(Self.page.utf8))
    }

    @Test func decodesTheServersShape() throws {
        let page = try decoded()
        #expect(page.jobs.count == 3)
        let refresh = try #require(page.jobs.first)
        #expect(refresh.nowEveryMinutes == 2880)
        #expect(refresh.lastOk == SHAFTJSON.parseStamp("2026-12-19T06:00:04+01:00"))
        #expect(refresh.runs.first?.outcome == "failed")
        #expect(refresh.recent == .init(runs: 12, failed: 2))
        #expect(page.jobs[2].lastRun == nil)
        // `self` on the wire: a promise the instance made to itself, not to the operator.
        #expect(page.commitments.map(\.isSelf) == [false, true])
        #expect(page.commitments[1].due == "2026-12-23")
        #expect(page.notRun.count == 1 && page.changing == ["drafts"])
    }

    @Test func jobsFailingFirstThenMostFrequentThenPromisesOverdueFirst() throws {
        let items = CommitmentsPage.items(instance: "wisp", try decoded())
        #expect(items.map(\.kind) == [.job, .job, .job, .promise, .promise])
        #expect(items.compactMap(\.job?.plugin) == ["refresh", "watcher", "brief"])
        #expect(items.compactMap(\.promise?.id) == ["c1221-0845-1", "c1216-1930-1"])
        #expect(Set(items.map(\.id)).count == items.count)
    }

    @Test func filtersByKindInstanceAndText() throws {
        let items = CommitmentsPage.items(instance: "wisp", try decoded())
            + CommitmentsPage.items(instance: "tundra", try decoded())
        #expect(CommitmentsPage.filtered(items, filter: .recurring, instance: nil, query: "").count == 6)
        #expect(CommitmentsPage.filtered(items, filter: .promises, instance: "tundra", query: "").count == 2)
        #expect(CommitmentsPage.filtered(items, filter: .all, instance: "wisp", query: "dashboard").map(\.id)
                == ["wisp/job:refresh"])
        #expect(CommitmentsPage.filtered(items, filter: .all, instance: "wisp", query: "MUSÉUM").map(\.id)
                == ["wisp/promise:c1221-0845-1"])
    }

    @Test func refreshKeepsAFailedInstancesRowsAndSaysWhy() async throws {
        let failure = #"{"error":{"code":"internal","message":"Commitments unavailable."}}"#
        let inner = Self.page.replacingOccurrences(of: #""jobs_off": false, "jobs_error": """#,
                                                   with: #""jobs_off": true, "jobs_error": "OSError: denied""#)
        let server = StubServer { _ in .json(200, Self.page) }
        let store = CommitmentsStore(client: server.client)
        await store.refresh(instances: ["second", "first"])
        #expect(store.loaded && store.failures.isEmpty)
        // Instances in the order named, each one's rows together.
        #expect(store.items.map(\.instance) == Array(repeating: "second", count: 5) + Array(repeating: "first", count: 5))
        #expect(store.notices["first"]?.count == 2)   // the schedule not run and the plugin being changed
        #expect(Set(server.requests.map(\.path)) == ["/app/v1/commitments/first", "/app/v1/commitments/second"])
        let before = store.items
        server.setAnswer { request in
            request.path.hasSuffix("/first") ? .json(500, failure) : .json(200, inner)
        }
        await store.refresh(instances: ["second", "first"])
        #expect(store.items == before)
        #expect(store.failures == ["first": "Commitments unavailable.", "second": "scheduled jobs: OSError: denied"])
        #expect(store.notices["second"]?.first == "Scheduled jobs are switched off: none of them runs.")
    }

    @Test func frequencyInWords() {
        #expect(CommitmentsPage.frequency(minutes: 5) == "every 5 min")
        #expect(CommitmentsPage.frequency(minutes: 60) == "every hour")
        #expect(CommitmentsPage.frequency(minutes: 360) == "every 6 h")
        #expect(CommitmentsPage.frequency(minutes: 90) == "every 90 min")
        #expect(CommitmentsPage.frequency(minutes: 1440) == "daily")
        #expect(CommitmentsPage.frequency(minutes: 2880) == "every 2 days")
        #expect(CommitmentsPage.frequency(minutes: 10080) == "weekly")
        #expect(CommitmentsPage.frequency(minutes: 20160) == "every 2 weeks")
    }
}
