import Foundation
import SHAFTKit
import Testing

@MainActor
struct InstanceUrgentAlertsTests {
    private nonisolated static let sampleJSON = #"""
    {
      "alerts": [
        {
          "id": "u4",
          "event": "Parcel courier announces delivery window for the studio equipment",
          "words": ["courier", "delivery window", "tracking #4091"],
          "asked": "Tell me at once when the courier sends the delivery window.",
          "created_at": "2026-12-23T08:00:00+01:00",
          "expires_at": "2026-12-25T08:00:00+01:00",
          "ended_at": null,
          "ended_by": null,
          "sent_count": 1,
          "last_sent_at": "2026-12-23T12:00:00+01:00"
        },
        {
          "id": "u5",
          "event": "Greenhouse workshop confirms Saturday booking",
          "words": ["greenhouse", "saturday booking"],
          "asked": "Let me know urgently when the greenhouse workshop confirms Saturday.",
          "created_at": "2026-12-23T13:00:00+01:00",
          "expires_at": "2026-12-26T13:00:00+01:00",
          "ended_at": null,
          "ended_by": null,
          "sent_count": 0,
          "last_sent_at": null
        }
      ],
      "ended": [
        {
          "id": "u3",
          "event": "Train line disruption between Bologna and Porretta",
          "words": ["bologna", "porretta"],
          "asked": "Tell me at once if there is any disruption on the Porretta line.",
          "created_at": "2026-12-21T08:00:00+01:00",
          "expires_at": "2026-12-22T08:00:00+01:00",
          "ended_at": "2026-12-22T08:00:00+01:00",
          "ended_by": "expired",
          "sent_count": 0,
          "last_sent_at": null
        }
      ],
      "devices": [
        {"device": "d1", "name": "iphone-app", "platform": "ios", "time_sensitive": "enabled"}
      ]
    }
    """#

    private nonisolated static let afterCancelJSON = #"""
    {
      "alerts": [
        {
          "id": "u5",
          "event": "Greenhouse workshop confirms Saturday booking",
          "words": ["greenhouse", "saturday booking"],
          "asked": "Let me know urgently when the greenhouse workshop confirms Saturday.",
          "created_at": "2026-12-23T13:00:00+01:00",
          "expires_at": "2026-12-26T13:00:00+01:00",
          "ended_at": null,
          "ended_by": null,
          "sent_count": 0,
          "last_sent_at": null
        }
      ],
      "ended": [
        {
          "id": "u4",
          "event": "Parcel courier announces delivery window for the studio equipment",
          "words": ["courier", "delivery window", "tracking #4091"],
          "asked": "Tell me at once when the courier sends the delivery window.",
          "created_at": "2026-12-23T08:00:00+01:00",
          "expires_at": "2026-12-25T08:00:00+01:00",
          "ended_at": "2026-12-23T14:00:00+01:00",
          "ended_by": "operator",
          "sent_count": 1,
          "last_sent_at": "2026-12-23T12:00:00+01:00"
        }
      ],
      "devices": [
        {"device": "d1", "name": "iphone-app", "platform": "ios", "time_sensitive": "enabled"}
      ]
    }
    """#

    private func makeStore(_ server: SetupStub, instance: String = "tundra") -> InstanceUrgentAlertsStore {
        let client = APIClient(credential: server.credential, session: server.session)
        return InstanceUrgentAlertsStore(client: client, instance: instance)
    }

    @Test func olderServer404SaysToUpdateServer() async {
        let server = SetupStub()
        server.answer { _ in
            .init(404, #"{"error":{"code":"not_found","message":"Nothing at /app/v1/urgent-alerts/tundra."}}"#)
        }
        let store = makeStore(server)

        await store.load()

        #expect(store.unsupported)
        #expect(store.loadError == InstanceUrgentAlertsStore.newerServerMessage)
        #expect(store.loadError?.contains("Update the server") == true)
        #expect(store.alerts == nil)
        #expect(store.deviceNote == nil)
    }

    @Test func deviceNoteWarnsAboutFocusUnlessAnIPhoneReportsEnabled() async {
        let cases: [(devicesJSON: String, hasNote: Bool, expectedSubstring: String?)] = [
            (#"[{"device":"d1","name":"iphone","platform":"ios","time_sensitive":"enabled"}]"#, false, nil),
            (#"[{"device":"d1","name":"iphone","platform":"ios","time_sensitive":"disabled"}]"#, true, "Focus"),
            (#"[{"device":"d1","name":"iphone","platform":"ios","time_sensitive":"unknown"}]"#, true, "update the iPhone app"),
            (#"[{"device":"d2","name":"mac","platform":"macos","time_sensitive":"unsupported"}]"#, true, "No paired iPhone"),
            (#"[]"#, true, "No paired iPhone"),
        ]
        for entry in cases {
            let server = SetupStub()
            let json = #"{"alerts":[],"ended":[],"devices":\#(entry.devicesJSON)}"#
            server.answer { _ in .init(200, json) }
            let store = makeStore(server)
            await store.load()
            #expect((store.deviceNote != nil) == entry.hasNote)
            if let expected = entry.expectedSubstring {
                #expect(store.deviceNote?.contains(expected) == true)
                #expect(store.deviceNote?.contains("Focus") == true)
            }
        }
    }

    @Test func cancel409And404RefetchListSoStaleRowGoesAway() async {
        for status in [409, 404] {
            let server = SetupStub()
            server.answer { _ in .init(200, Self.sampleJSON) }
            let store = makeStore(server)
            await store.load()
            #expect(store.alerts?.map(\.id) == ["u4", "u5"])

            server.answer { request in
                if request.method == "GET" { return .init(200, Self.afterCancelJSON) }
                return .init(status, #"{"error":{"code":"refused","message":"Already ended."}}"#)
            }
            let ok = await store.cancel(id: "u4")
            #expect(!ok)
            #expect(server.requests.map(\.method) == ["GET", "POST", "GET"])
            #expect(store.alerts?.map(\.id) == ["u5"])
            #expect(store.cancelError == nil)
        }
    }

    @Test func cancelErrorAttachesToRowAndSurvivesIfRowDisappears() async {
        let server = SetupStub()
        server.answer { request in
            if request.method == "GET" { return .init(200, Self.sampleJSON) }
            return .init(500, #"{"error":{"code":"internal","message":"Disk full."}}"#)
        }
        let store = makeStore(server)
        await store.load()

        let cancelled = await store.cancel(id: "u4")
        #expect(!cancelled)
        #expect(store.cancelError == .init(id: "u4", message: "Disk full."))
        #expect(store.unlistedCancelError == nil)

        server.answer { _ in .init(200, Self.afterCancelJSON) }
        await store.load()
        #expect(store.unlistedCancelError == .init(id: "u4", message: "Disk full."))
    }

    @Test func refreshRequestedDuringCancelRunsOnceCancelEnds() async {
        let server = SetupStub()
        server.answer { _ in .init(200, Self.sampleJSON) }
        let store = makeStore(server)
        await store.load()

        let gate = UrgentAlertsHoldGate()
        server.answer { request in
            if request.method == "POST" {
                return .init(200, Self.afterCancelJSON, hold: { await gate.wait() })
            }
            return .init(200, Self.afterCancelJSON)
        }

        let mutation = Task { await store.cancel(id: "u4") }
        while server.requests.count < 2 { await Task.yield() }
        #expect(store.busy)

        await store.load()
        #expect(server.requests.map(\.method) == ["GET", "POST"])

        await gate.release()
        let ok = await mutation.value
        #expect(ok)
        #expect(!store.busy)
        #expect(server.requests.map(\.method) == ["GET", "POST", "GET"])
    }

    @Test func metadataWatchingAskedAndAccessibilityLabelsMatchContract() {
        let server = SetupStub()
        let store = makeStore(server, instance: "tundra")
        let expires = SHAFTJSON.parseStamp("2026-12-25T08:00:00+01:00")
        let ended = SHAFTJSON.parseStamp("2026-12-23T14:00:00+01:00")
        let sentAt = SHAFTJSON.parseStamp("2026-12-23T12:00:00+01:00")

        let active = UrgentAlert(
            id: "u4",
            event: "Parcel courier announces delivery window",
            words: ["courier", "delivery window"],
            asked: "Tell me at once when the courier writes.",
            expiresAt: expires,
            sentCount: 1,
            lastSentAt: sentAt
        )
        #expect(store.watchingLine(for: active) == "Watches for: courier, delivery window")
        #expect(store.askedLine(for: active) == "You asked: “Tell me at once when the courier writes.”")
        let activeMeta = store.activeMetadata(for: active)
        #expect(activeMeta.contains("u4"))
        #expect(activeMeta.contains("ends "))
        #expect(activeMeta.contains("1 sent (last "))

        let operatorEnded = UrgentAlert(id: "u1", event: "Hut replies", endedAt: ended, endedBy: "operator", sentCount: 0)
        #expect(store.endedMetadata(for: operatorEnded).contains("cancelled by you"))
        #expect(store.endedMetadata(for: operatorEnded).contains("0 sent"))

        let instanceEnded = UrgentAlert(id: "u2", event: "Technician confirms", endedAt: ended, endedBy: "instance", sentCount: 1)
        #expect(store.endedMetadata(for: instanceEnded).contains("ended by tundra"))

        let expiredAlert = UrgentAlert(id: "u3", event: "Train disruption", expiresAt: ended, endedAt: ended, endedBy: "expired", sentCount: 0)
        #expect(store.endedMetadata(for: expiredAlert).contains("expired"))

        #expect(InstanceUrgentAlertsStore.cancelAccessibilityLabel(for: active)
                == "Cancel urgent alert u4: Parcel courier announces delivery window")
    }
}

private actor UrgentAlertsHoldGate {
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
