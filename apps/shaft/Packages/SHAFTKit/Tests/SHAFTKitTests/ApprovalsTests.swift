import Foundation
import Testing
import UserNotifications
@testable import SHAFTKit

struct ApprovalsTests {
    private static let id = "0123456789abcdef0123456789abcdef"
    private static let row = #"""
    {"id":"\#(id)","instance":"my_agent","state":"pending","action":"move","headline":"Invite guest@example.com",
     "title":"Planning call","when":"2026-12-12 16:00–17:00 CET","was_when":null,
     "changes":["Description: Agenda\nReview the schedule"],"calendar":"example/Primary",
     "notified":["guest@example.com"],"warnings":["Google omitted attendees"],"can_overreach":true,
     "created_at":"2026-12-10T16:00:00.123456+01:00","expires_at":"2026-12-11T16:00:00+01:00",
     "decided_at":null,"result":""}
    """#
    private static let list = #"{"approvals":[\#(row)],"pending":1}"#

    @Test func instanceCountsPreserveInstanceNamesAndAreOptional() throws {
        let response = #"{"instances":[],"badge":0,"approvals":{"pending":2,"by_instance":{"my_agent":1,"other-example":1}}}"#
        let counts = try #require(SHAFTJSON.decoder().decode(InstancesResponse.self, from: Data(response.utf8)).approvals)
        #expect(counts.pending == 2)
        #expect(counts.byInstance == ["my_agent": 1, "other-example": 1])

        let old = try SHAFTJSON.decoder().decode(InstancesResponse.self, from: Data(#"{"instances":[],"badge":0}"#.utf8))
        #expect(old.approvals == nil)
    }

    @Test func aPendingApprovalDecodesWithItsDetails() throws {
        let answer = try SHAFTJSON.decoder().decode(ApprovalsResponse.self, from: Data(Self.list.utf8))
        let approval = try #require(answer.approvals.first)
        #expect(answer.pending == 1)
        #expect(approval.id == Self.id)
        #expect(approval.state == .pending && approval.action == "move")
        #expect(approval.wasWhen == nil && approval.decidedAt == nil)
        #expect(approval.expiresAt == SHAFTJSON.parseStamp("2026-12-11T16:00:00+01:00"))
        #expect(approval.changes == ["Description: Agenda\nReview the schedule"])
        #expect(approval.notified == ["guest@example.com"])
        #expect(approval.warnings == ["Google omitted attendees"])
        #expect(approval.canOverreach)
    }

    @MainActor
    @Test(arguments: [
        (Approval.Decision.approve, Approval.State.approved),
        (.decline, .declined),
        (.overreach, .declined),
    ])
    func aDecisionPostsAnEmptyObjectAndMovesTheCardToRecent(decision: Approval.Decision, state: Approval.State) async throws {
        let server = StubServer { request in
            if request.method == "POST" { return .json(200, Self.decided(state)) }
            return request.header("If-None-Match") == "\"approvals\"" ? .notModified
                : .json(200, Self.list, headers: ["ETag": "\"approvals\""])
        }
        let store = ApprovalsStore(client: server.client)
        await store.refresh()
        await store.refresh()
        #expect(server.requests.map(\.path) == ["/app/v1/approvals", "/app/v1/approvals"])
        #expect(server.requests.last?.header("If-None-Match") == "\"approvals\"")
        let approval = try #require(store.pending.first)
        #expect(await store.act(approval, decision))
        #expect(store.pending.isEmpty)
        #expect(store.recent.map(\.state) == [state])
        #expect(store.working.isEmpty)
        let request = try #require(server.requests.last)
        #expect(request.method == "POST")
        #expect(request.path == "/app/v1/approvals/\(Self.id)/\(decision.rawValue)")
        #expect(request.json?.isEmpty == true)
    }

    @MainActor
    @Test func aRefusalRefreshesTheRowAndStaysVisibleAfterPolling() async throws {
        let server = StubServer { _ in .json(200, Self.list) }
        let store = ApprovalsStore(client: server.client)
        await store.refresh()
        let approval = try #require(store.pending.first)
        let declined = Self.changedRow(.declined)
        server.setAnswer { request in
            if request.method == "POST" {
                return .json(409, #"{"error":{"code":"refused","message":"This approval was already declined."}}"#)
            }
            return .json(200, #"{"approvals":[\#(declined)],"pending":0}"#)
        }
        #expect(await !store.act(approval, .approve))
        #expect(server.requests.map(\.method) == ["GET", "POST", "GET"])
        #expect(store.recent.map(\.state) == [.declined])
        await store.refresh()
        #expect(store.actionError == "This approval was already declined.")
    }

    @MainActor
    @Test func aDecisionAndItsRefreshCanFailIndependently() async throws {
        let server = StubServer { _ in .json(200, Self.list) }
        let store = ApprovalsStore(client: server.client)
        await store.refresh()
        let approval = try #require(store.pending.first)
        server.setAnswer { request in
            if request.method == "POST" {
                return .json(409, #"{"error":{"code":"refused","message":"Decision refused."}}"#)
            }
            return .json(500, #"{"error":{"code":"internal","message":"Read failed."}}"#)
        }
        #expect(await !store.act(approval, .approve))
        #expect(store.actionError == "Decision refused.")
        #expect(store.listRead.failure == "Read failed.")
        #expect(store.pending == [approval])

        server.setAnswer { _ in .json(200, Self.list) }
        await store.refresh()
        #expect(store.listRead.confirmed)
        #expect(store.actionError == "Decision refused.")
    }

    @MainActor
    @Test func aFailedSubmissionKeepsTheReturnedReason() async throws {
        let server = StubServer { request in
            request.method == "POST" ? .json(200, Self.decided(.failed, result: "The event changed in Google Calendar."))
                : .json(200, Self.list)
        }
        let store = ApprovalsStore(client: server.client)
        await store.refresh()
        let approval = try #require(store.pending.first)
        #expect(await !store.act(approval, .approve))
        #expect(store.pending.isEmpty)
        #expect(store.recent.first?.state == .failed)
        #expect(store.recent.first?.result == "The event changed in Google Calendar.")
        #expect(store.actionError == "The event changed in Google Calendar.")
    }

    @Test func theExtensionFetchesAndShowsOnlyTheNamedApproval() async throws {
        let server = StubServer { _ in
            .json(200, #"""
            {"events":[{"title":"Approval","body":"Invite guest@example.com to Planning call",
                        "url":"/calendar/proposals?proposal=\#(Self.id)","tag":"approval","instance":"my_agent",
                        "approval":"\#(Self.id)"},
                       {"title":"Chat","body":"A newer chat message","url":"/i/my_agent/chat","tag":"chat",
                        "instance":"my_agent"}],"badge":1}
            """#)
        }
        let filled = try #require(await NotificationContent.fetch(instance: "my_agent", approval: Self.id,
            store: MemoryCredentialStore(server.credential), session: server.session))
        let request = try #require(server.requests.first)
        #expect(request.path == "/app/v1/push/latest")
        #expect(request.query("approval") == Self.id)
        #expect(request.query("instance") == nil)
        let content = UNMutableNotificationContent()
        filled.apply(to: content)
        #expect(content.title == "Approval")
        #expect(content.body == "Invite guest@example.com to Planning call")
        #expect(content.categoryIdentifier == "shaft.approval")
        #expect(NotificationContent.approval(from: content.userInfo) == Self.id)
    }

    @Test func titleOnlyDeliveryHasNoApprovalActions() {
        let latest = PushLatest(events: [
            PushEvent(title: "Approval", body: "", url: "/calendar/proposals?proposal=\(Self.id)",
                      tag: "approval", instance: "my_agent", approval: Self.id)
        ], badge: 1)
        #expect(NotificationContent.choose(latest, instance: "my_agent", approval: Self.id) == nil)
        #expect(NotificationContent.choose(latest, instance: "my_agent", approval: "missing") == nil)

        let titleOnly = UNMutableNotificationContent()
        titleOnly.title = "Approval"
        titleOnly.userInfo["approval"] = Self.id
        var filled = NotificationContent.Filled(title: titleOnly.title, body: "", badge: 1, instance: nil)
        filled.approval = Self.id
        filled.apply(to: titleOnly)
        #expect(titleOnly.categoryIdentifier.isEmpty)
        #expect(NotificationContent.approval(from: titleOnly.userInfo) == Self.id)
    }

    /// Bug (2027-01-01): a notification the system cuts still offered Approve, for a change not all on screen.
    @Test(arguments: [String(repeating: "a", count: 301), Array(repeating: "line", count: 9).joined(separator: "\n")])
    func anApprovalTooLongForItsNotificationIsApprovedInTheApp(body: String) {
        var filled = NotificationContent.Filled(title: "Approval", body: body, badge: 1, instance: "my_agent")
        filled.approval = Self.id
        let content = UNMutableNotificationContent()
        filled.apply(to: content)
        #expect(content.categoryIdentifier.isEmpty)
        #expect(NotificationContent.approval(from: content.userInfo) == Self.id)     // a tap opens its card
    }

    @Test func notificationCategoriesKeepRemindersAndRequireAuthenticationForApprovals() throws {
        let question = UNNotificationCategory(identifier: "shaft.question.example", actions: [],
                                              intentIdentifiers: [], options: [])
        let categories = QuestionCategoryRegistry.withFixedCategories([question])
        #expect(Set(categories.map(\.identifier)) == [
            "shaft.question.example", "shaft.reminder", "shaft.approval", "shaft.meeting.end", "shaft.meeting.longest"
        ])
        let approval = try #require(categories.first { $0.identifier == "shaft.approval" })
        #expect(approval.actions.map(\.title) == ["Approve", "Decline"])
        #expect(approval.actions.allSatisfy { $0.options.contains(.authenticationRequired) })
        #expect(approval.actions.compactMap { ApprovalNotification.action($0.identifier) } == [.approve, .decline])
        #expect(ApprovalNotification.action("approval.overreach") == nil)
    }

    @MainActor
    @Test func tappingAnApprovalOpensItInsteadOfItsChat() {
        let model = AppModel(start: { throw StubServer.NetworkDown() })
        model.notificationTapped(instance: "my_agent", approval: Self.id)
        #expect(model.openApproval == Self.id)
        #expect(model.openChat == nil)
    }

    private static func changedRow(_ state: Approval.State, result: String = "") -> String {
        row.replacingOccurrences(of: #""state":"pending""#, with: #""state":"\#(state.rawValue)""#)
            .replacingOccurrences(of: #""decided_at":null"#, with: #""decided_at":"2026-12-10T16:05:00+01:00""#)
            .replacingOccurrences(of: #""result":"""#, with: #""result":"\#(result)""#)
    }

    private static func decided(_ state: Approval.State, result: String = "") -> String {
        #"{"approval":\#(changedRow(state, result: result))}"#
    }
}
