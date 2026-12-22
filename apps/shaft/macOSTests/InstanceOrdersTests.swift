import Foundation
import SHAFTKit
import Testing

@MainActor
struct InstanceOrdersTests {
    private nonisolated static let sampleJSON = #"""
    {
      "orders": [
        {
          "id": "o28",
          "text": "Never send external mail without confirmation.",
          "by": "operator",
          "added_at": "2026-12-10T09:15:00+01:00",
          "refusals": 2,
          "dropped_at": null,
          "dropped_by": null,
          "asked": "",
          "replaced_by": null
        },
        {
          "id": "o31",
          "text": "Keep weekly summaries under one page.",
          "by": "instance",
          "added_at": "2026-12-18T14:30:00+01:00",
          "refusals": 0,
          "dropped_at": null,
          "dropped_by": null,
          "asked": "",
          "replaced_by": null
        }
      ],
      "dropped": [
        {
          "id": "o30",
          "text": "Ask before opening a thread for calendar events.",
          "by": "operator",
          "added_at": "2026-12-04T11:00:00+01:00",
          "refusals": 1,
          "dropped_at": "2026-12-21T16:45:00+01:00",
          "dropped_by": "instance",
          "asked": "Stop asking me before opening threads for calendar events.",
          "replaced_by": null
        },
        {
          "id": "o29",
          "text": "Write weekly summaries on Monday morning.",
          "by": "operator",
          "added_at": "2026-11-27T08:00:00+01:00",
          "refusals": 0,
          "dropped_at": "2026-12-18T14:30:00+01:00",
          "dropped_by": "operator",
          "asked": "",
          "replaced_by": "o31"
        }
      ],
      "max_text": 1000,
      "max_orders": 40
    }
    """#

    private nonisolated static let afterDropJSON = #"""
    {
      "orders": [
        {
          "id": "o31",
          "text": "Keep weekly summaries under one page.",
          "by": "instance",
          "added_at": "2026-12-18T14:30:00+01:00",
          "refusals": 0,
          "dropped_at": null,
          "dropped_by": null,
          "asked": "",
          "replaced_by": null
        }
      ],
      "dropped": [
        {
          "id": "o28",
          "text": "Never send external mail without confirmation.",
          "by": "operator",
          "added_at": "2026-12-10T09:15:00+01:00",
          "refusals": 2,
          "dropped_at": "2026-12-22T10:00:00+01:00",
          "dropped_by": "operator",
          "asked": "",
          "replaced_by": null
        }
      ],
      "max_text": 1000,
      "max_orders": 40
    }
    """#

    private func makeStore(_ server: SetupStub, instance: String = "tundra") -> InstanceOrdersStore {
        let client = APIClient(credential: server.credential, session: server.session)
        return InstanceOrdersStore(client: client, instance: instance)
    }

    @Test func olderServer404ShowsNewerServerMessage() async {
        let server = SetupStub()
        server.answer { _ in .init(404, #"{"error":{"code":"not_found","message":"Nothing at /app/v1/orders/tundra."}}"#) }
        let store = makeStore(server)

        await store.load()

        #expect(store.unsupported)
        #expect(store.loadError == "This needs a newer SHAFT server.")
        #expect(store.orders == nil)
        #expect(!store.canAdd)
    }

    @Test func addValidatesDraftClearsOnSuccessAndKeepsDraftOnFailure() async throws {
        let server = SetupStub()
        server.answer { request in
            if request.method == "GET" { return .init(200, Self.sampleJSON) }
            if request.json?["text"] as? String == "will fail" {
                return .init(409, #"{"error":{"code":"refused","message":"Maximum standing orders reached."}}"#)
            }
            return .init(200, Self.sampleJSON)
        }
        let store = makeStore(server)

        await store.load()
        #expect(!store.canAdd)

        store.draft = "   \n  "
        #expect(!store.canAdd)

        store.draft = String(repeating: "a", count: 1001)
        #expect(store.isDraftTooLong)
        #expect(!store.canAdd)

        store.draft = "will fail"
        #expect(store.canAdd)
        let failed = await store.add()
        #expect(!failed)
        #expect(store.draft == "will fail")
        #expect(store.addError == "Maximum standing orders reached.")

        store.draft = "Always confirm before sending.\nInclude links."
        store.draftDidChange()
        #expect(store.addError == nil)
        #expect(store.canAdd)

        let ok = await store.add()
        #expect(ok)
        #expect(store.draft.isEmpty)
        #expect(store.addError == nil)
        let post = try #require(server.requests.last)
        #expect((post.method, post.path) == ("POST", "/app/v1/orders/tundra"))
        #expect(post.json as? [String: String] == ["text": "Always confirm before sending.\nInclude links."])
    }

    @Test func drop409And404RefetchListSoStaleRowGoesAway() async {
        for status in [409, 404] {
            let server = SetupStub()
            server.answer { _ in .init(200, Self.sampleJSON) }
            let store = makeStore(server)
            await store.load()
            #expect(store.orders?.map(\.id) == ["o31", "o28"])

            server.answer { request in
                if request.method == "GET" { return .init(200, Self.afterDropJSON) }
                return .init(status, #"{"error":{"code":"refused","message":"Already dropped."}}"#)
            }
            let ok = await store.drop(id: "o28")
            #expect(!ok)
            #expect(server.requests.map(\.method) == ["GET", "POST", "GET"])
            #expect(store.orders?.map(\.id) == ["o31"])
            #expect(store.dropError == nil)
        }
    }

    @Test func dropAndRestoreErrorsAttachToTheRowWithoutClearingDraft() async throws {
        let server = SetupStub()
        server.answer { request in
            if request.method == "GET" { return .init(200, Self.sampleJSON) }
            return .init(500, #"{"error":{"code":"server_error","message":"Disk full."}}"#)
        }
        let store = makeStore(server)
        await store.load()
        store.draft = "Keep this typed text"

        let dropped = await store.drop(id: "o28")
        #expect(!dropped)
        #expect(store.dropError == .init(id: "o28", message: "Disk full."))
        #expect(store.unlistedDropError == nil)
        #expect(store.orders?.map(\.id) == ["o31", "o28"])

        let droppedOrder = try #require(store.dropped.first)
        let restored = await store.restore(droppedOrder)
        #expect(!restored)
        #expect(store.restoreError == .init(id: droppedOrder.id, message: "Disk full."))
        #expect(store.unlistedRestoreError == nil)
        #expect(store.draft == "Keep this typed text")
    }

    @Test func activeOrdersReverseServerListNewestFirst() async {
        let server = SetupStub()
        let outOfNumericOrder = #"""
        {
          "orders": [
            {"id": "o10", "text": "Oldest", "by": "operator"},
            {"id": "o2", "text": "Middle", "by": "operator"},
            {"id": "o31", "text": "Newest", "by": "instance"}
          ],
          "dropped": [],
          "max_text": 1000,
          "max_orders": 40
        }
        """#
        server.answer { _ in .init(200, outOfNumericOrder) }
        let store = makeStore(server)

        await store.load()

        #expect(store.orders?.map(\.id) == ["o31", "o2", "o10"])
    }

    @Test func refreshRequestedDuringMutationRunsOnceMutationEnds() async throws {
        let refreshedJSON = #"""
        {
          "orders": [
            {"id": "o28", "text": "Never send external mail without confirmation.", "by": "operator"},
            {"id": "o31", "text": "Keep weekly summaries under one page.", "by": "instance"},
            {"id": "o32", "text": "Added elsewhere.", "by": "operator"}
          ],
          "dropped": [],
          "max_text": 1000,
          "max_orders": 40
        }
        """#
        for mutationFails in [false, true] {
            let server = SetupStub()
            server.answer { _ in .init(200, Self.sampleJSON) }
            let store = makeStore(server)
            await store.load()
            #expect(store.orders?.map(\.id) == ["o31", "o28"])

            let gate = OrdersHoldGate()
            server.answer { request in
                if request.method == "POST" {
                    if mutationFails {
                        return .init(500, #"{"error":{"code":"internal","message":"Disk full."}}"#,
                                     hold: { await gate.wait() })
                    }
                    return .init(200, Self.sampleJSON, hold: { await gate.wait() })
                }
                return .init(200, refreshedJSON)
            }

            store.draft = "New rule"
            let mutation = Task { await store.add() }
            while server.requests.count < 2 { await Task.yield() }
            #expect(store.busy)

            // Same path as pane opening and foreground activation: deferred while busy.
            await store.load()
            #expect(server.requests.map(\.method) == ["GET", "POST"])

            await gate.release()
            let ok = await mutation.value
            #expect(ok == !mutationFails)
            #expect(!store.busy)
            #expect(server.requests.map(\.method) == ["GET", "POST", "GET"])
            #expect(store.orders?.map(\.id) == ["o32", "o31", "o28"])
            if mutationFails {
                #expect(store.addError == "Disk full.")
            }
        }
    }

    @Test func dropAndRestoreErrorsStayVisibleWhenRowDisappearsFromList() async throws {
        let withoutOriginalRows = #"""
        {
          "orders": [
            {"id": "o31", "text": "Keep weekly summaries under one page.", "by": "instance"}
          ],
          "dropped": [
            {"id": "o29", "text": "Write weekly summaries on Monday morning.", "by": "operator"}
          ],
          "max_text": 1000,
          "max_orders": 40
        }
        """#
        let emptyDropped = #"""
        {
          "orders": [
            {"id": "o31", "text": "Keep weekly summaries under one page.", "by": "instance"}
          ],
          "dropped": [],
          "max_text": 1000,
          "max_orders": 40
        }
        """#

        let server = SetupStub()
        server.answer { request in
            if request.method == "GET" { return .init(200, Self.sampleJSON) }
            return .init(500, #"{"error":{"code":"internal","message":"Disk full."}}"#)
        }
        let store = makeStore(server)
        await store.load()

        #expect(!(await store.drop(id: "o28")))
        let droppedOrder = try #require(store.dropped.first { $0.id == "o30" })
        #expect(!(await store.restore(droppedOrder)))
        #expect(store.unlistedDropError == nil)
        #expect(store.unlistedRestoreError == nil)

        // Refresh removes o28 from orders and o30 from dropped while other rows remain.
        server.answer { _ in .init(200, withoutOriginalRows) }
        await store.load()
        #expect(store.dropError == .init(id: "o28", message: "Disk full."))
        #expect(store.unlistedDropError == .init(id: "o28", message: "Disk full."))
        #expect(store.restoreError == .init(id: "o30", message: "Disk full."))
        #expect(store.unlistedRestoreError == .init(id: "o30", message: "Disk full."))
        #expect(!store.dropped.isEmpty)

        // Refresh empties dropped completely: restoreError still survives for fallback display in Add.
        server.answer { _ in .init(200, emptyDropped) }
        await store.load()
        #expect(store.dropped.isEmpty)
        #expect(store.unlistedRestoreError == .init(id: "o30", message: "Disk full."))
    }

    @Test func restorePostsDroppedTextAndRefreshes() async throws {
        let server = SetupStub()
        server.answer { _ in .init(200, Self.sampleJSON) }
        let store = makeStore(server)
        await store.load()

        let droppedOrder = try #require(store.dropped.first)
        let ok = await store.restore(droppedOrder)
        #expect(ok)
        let post = try #require(server.requests.last)
        #expect((post.method, post.path) == ("POST", "/app/v1/orders/tundra"))
        #expect(post.json as? [String: String] == ["text": droppedOrder.text])
    }

    @Test func metadataAndAccessibilityLabelsMatchContract() {
        let server = SetupStub()
        let store = makeStore(server, instance: "tundra")
        let added = SHAFTJSON.parseStamp("2026-12-10T09:15:00+01:00")
        let droppedAt = SHAFTJSON.parseStamp("2026-12-21T16:45:00+01:00")

        let byOperator = StandingOrder(id: "o28", text: "Never send external mail.", by: "operator",
                                       addedAt: added, refusals: 2)
        let opMeta = store.activeMetadata(for: byOperator)
        #expect(opMeta.contains("o28"))
        #expect(opMeta.contains("yours"))
        #expect(opMeta.contains("stopped 2 messages or actions"))

        let byInstance = StandingOrder(id: "o31", text: "Keep weekly summaries short.", by: "instance",
                                       addedAt: added, refusals: 0)
        let instMeta = store.activeMetadata(for: byInstance)
        #expect(instMeta.contains("o31"))
        #expect(instMeta.contains("recorded by tundra from what you said"))
        #expect(!instMeta.contains("stopped"))

        let unknownBy = StandingOrder(id: "o32", text: "Future source.", by: "unknown", addedAt: nil, refusals: 1)
        let unknownMeta = store.activeMetadata(for: unknownBy)
        #expect(unknownMeta == "o32 · yours · stopped 1 message or action")

        let droppedByInstance = StandingOrder(id: "o30", text: "Ask before opening a thread.",
                                              by: "operator", addedAt: added, refusals: 1,
                                              droppedAt: droppedAt, droppedBy: "instance",
                                              asked: "Stop asking me before opening threads.", replacedBy: nil)
        let droppedInstMeta = store.droppedMetadata(for: droppedByInstance)
        #expect(droppedInstMeta.contains("o30"))
        #expect(droppedInstMeta.contains("dropped by tundra because you asked: “Stop asking me before opening threads.”"))
        #expect(!droppedInstMeta.contains("replaced by"))

        let replacedOrder = StandingOrder(id: "o29", text: "Write summaries Monday.",
                                          by: "operator", addedAt: added, refusals: 0,
                                          droppedAt: droppedAt, droppedBy: nil, asked: "", replacedBy: "o31")
        let replacedMeta = store.droppedMetadata(for: replacedOrder)
        #expect(replacedMeta.contains("o29"))
        #expect(replacedMeta.contains("dropped by you"))
        #expect(replacedMeta.contains("replaced by o31"))

        #expect(InstanceOrdersStore.dropAccessibilityLabel(for: byOperator) == "Drop order o28: Never send external mail.")
        #expect(InstanceOrdersStore.restoreAccessibilityLabel(for: droppedByInstance) == "Restore order o30: Ask before opening a thread.")
    }
}

private actor OrdersHoldGate {
    private var open = false
    private var waiters: [CheckedContinuation<Void, Never>] = []

    func wait() async {
        if open { return }
        await withCheckedContinuation { waiters.append($0) }
    }

    func release() {
        open = true
        let pending = waiters
        waiters.removeAll()
        for waiter in pending { waiter.resume() }
    }
}
