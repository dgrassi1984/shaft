import Foundation
import Testing
@testable import SHAFTKit

@MainActor
struct WorkGroupsTests {
    private static let group = WorkGroupRef(id: "grp-a", name: "Project")
    private static let reminder = """
    {"id":"r-a","instance":"example","title":"Review","due":false,"status":"open",
     "notify_operator":true,"created_by":"instance","rev":1}
    """

    @Test func commitmentsDecodeWithAndWithoutGroups() throws {
        let old = try SHAFTJSON.decoder().decode(InstanceCommitments.self, from: Data(CommitmentsTests.page.utf8))
        #expect(old.groups.isEmpty)
        #expect(old.jobs.allSatisfy { $0.group == nil && $0.groupBy == nil })
        #expect(old.commitments.allSatisfy { $0.group == nil && $0.groupBy == nil })
        let group = #"{"id":"grp-a","name":"Project"}"#
        let json = CommitmentsTests.page
            .replacingOccurrences(of: #""jobs_off":"#, with: #""groups":[\#(group)],"jobs_off":"#)
            .replacingOccurrences(of: #""plugin": "refresh""#,
                                  with: #""plugin":"refresh","group":\#(group),"group_by":"operator""#)
            .replacingOccurrences(of: #""id": "c1221-0845-1""#,
                                  with: #""id":"c1221-0845-1","group":\#(group),"group_by":"thread""#)
        let page = try SHAFTJSON.decoder().decode(InstanceCommitments.self, from: Data(json.utf8))
        #expect(page.groups == [Self.group])
        #expect(page.jobs.first?.group == Self.group)
        #expect(page.jobs.first?.groupBy == "operator")
        #expect(page.commitments.first?.group == Self.group)
        #expect(page.commitments.first?.groupBy == "thread")
        #expect(try SHAFTJSON.decoder().decode(InstanceCommitments.self, from: SHAFTJSON.encoder().encode(page)) == page)
    }

    @Test func remindersDecodeWithAndWithoutGroups() throws {
        let old = """
        {"reminders":[\(Self.reminder)],"due":0,"open":1,"enabled":["example"]}
        """
        let oldPage = try SHAFTJSON.decoder().decode(RemindersResponse.self, from: Data(old.utf8))
        #expect(oldPage.groups.isEmpty)
        #expect(oldPage.reminders.first?.group == nil)
        #expect(oldPage.reminders.first?.groupBy == nil)
        let group = #"{"id":"grp-a","name":"Project"}"#
        let row = Self.reminder.replacingOccurrences(of: #""rev":1"#,
                    with: #""rev":1,"group":\#(group),"group_by":"instance""#)
        let json = """
        {"reminders":[\(row)],"due":0,"open":1,"enabled":["example"],"groups":{"example":[\(group)]}}
        """
        let page = try SHAFTJSON.decoder().decode(RemindersResponse.self, from: Data(json.utf8))
        #expect(page.groups == ["example": [Self.group]])
        #expect(page.reminders.first?.group == Self.group)
        #expect(page.reminders.first?.groupBy == "instance")
        let answer = try SHAFTJSON.decoder().decode(ReminderResponse.self, from: Data("{\"reminder\":\(row)}".utf8))
        #expect(answer.reminder == page.reminders.first)
        #expect(try SHAFTJSON.decoder().decode(RemindersResponse.self, from: SHAFTJSON.encoder().encode(page)) == page)
    }

    @Test func requestEncodesPathAndExplicitNone() async throws {
        let server = StubServer { _ in
            .json(200, #"{"work":"job:refresh","group":null,"group_by":"operator"}"#)
        }
        let answer = try await server.client.setWorkGroup("name #/%", work: "job:refresh", group: nil)
        #expect(answer.work == "job:refresh")
        #expect(answer.group == nil && answer.groupBy == "operator")
        _ = try await server.client.setWorkGroup("example", work: "job:refresh", group: "grp-a")
        let requests = server.requests
        try #require(requests.count == 2)
        #expect(requests[0].method == "POST")
        #expect(URLComponents(url: requests[0].url, resolvingAgainstBaseURL: false)?.percentEncodedPath
                == "/app/v1/work-group/name%20%23%2F%25")
        #expect(requests[0].json?["work"] as? String == "job:refresh")
        #expect(requests[0].json?["group_id"] is NSNull)
        #expect(requests[1].json as? [String: String] == ["work": "job:refresh", "group_id": "grp-a"])
    }

    @Test func demoAssignmentRefreshAndRemoval() async throws {
        let run = DemoServer.start(replyNow: { Date() })
        defer { DemoServer.finish(run.id) }
        let client = APIClient(credential: .init(baseURL: DemoServer.baseURL, device: "demo", secret: "demo",
                                                 name: "demo", login: "demo"), session: run.session)
        let page = try await client.commitments("tundra")
        let group = try #require(page.groups.first)
        let job = try #require(page.jobs.first)
        let promise = try #require(page.commitments.first)
        #expect(job.group == group)
        #expect(try await client.commitments("ada").groups.isEmpty)
        guard case .value(let reminders, _) = try await client.reminders() else {
            Issue.record("Expected reminders")
            return
        }
        let reminder = try #require(reminders.reminders.first { $0.instance == "tundra" })
        #expect(reminders.groups["tundra"] == [group])
        #expect(reminders.reminders.first { $0.instance == nil }?.group == nil)
        let linked = try await client.setWorkGroup("tundra", work: "promise:\(promise.id)", group: group.id)
        #expect(linked.group == group && linked.groupBy == "operator")
        #expect(try await client.commitments("tundra").commitments.first?.group == group)
        _ = try await client.setWorkGroup("tundra", work: "reminder:\(reminder.id)", group: group.id)
        guard case .value(let changed, _) = try await client.reminders() else {
            Issue.record("Expected changed reminders")
            return
        }
        #expect(changed.reminders.first { $0.id == reminder.id }?.group == group)
        let removed = try await client.setWorkGroup("tundra", work: "job:\(job.plugin)", group: nil)
        #expect(removed.group == nil && removed.groupBy == "operator")
        let refreshed = try await client.commitments("tundra")
        #expect(refreshed.jobs.first?.group == nil && refreshed.jobs.first?.groupBy == "operator")
        _ = try await client.deleteGroup("tundra", id: group.id)
        let afterDeletion = try await client.commitments("tundra")
        #expect(afterDeletion.groups.isEmpty)
        #expect(afterDeletion.commitments.first?.group == nil)
    }
}
