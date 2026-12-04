import Foundation
import Testing
@testable import SHAFTKit

struct LocationTests {
    private let time = Date(timeIntervalSince1970: 0)

    @Test func movementUsesDistanceOrTimeSinceTheLastSend() {
        let first = moved(latitude: 0)
        let last = LocationFilter.SentPoint(report: first, sentAt: time)
        #expect(LocationFilter.shouldSend(first, lastSent: nil, now: time))
        #expect(!LocationFilter.shouldSend(moved(latitude: 0.0017), lastSent: last, now: time))
        #expect(LocationFilter.shouldSend(moved(latitude: 0.0019), lastSent: last, now: time))
        #expect(!LocationFilter.shouldSend(first, lastSent: last, now: time.addingTimeInterval(1_799)))
        #expect(LocationFilter.shouldSend(first, lastSent: last, now: time.addingTimeInterval(1_800)))
    }

    @Test func accuracyAppliesEvenToVisits() {
        let last = LocationFilter.SentPoint(report: moved(latitude: 0), sentAt: time)
        for kind in [LocationReport.Kind.arrived, .left] {
            for accuracy in [-1.0, 0, 1_000, 1_001] {
                let report = LocationReport(latitude: 0, longitude: 0, accuracyM: accuracy, at: time, kind: kind)
                #expect(LocationFilter.shouldSend(report, lastSent: last, now: time) == (accuracy == 0 || accuracy == 1_000))
            }
        }
        #expect(!LocationFilter.shouldSend(moved(latitude: 0, accuracy: 1_001), lastSent: nil, now: time))
    }

    @Test func cachedMovementBeforeOptInIsDiscarded() {
        let report = moved(latitude: 0)
        #expect(LocationFilter.observedSinceOptIn(report, optInAt: time.addingTimeInterval(1)) == nil)
        #expect(LocationFilter.observedSinceOptIn(report, optInAt: time) == report)
        #expect(LocationFilter.observedSinceOptIn(report, optInAt: time.addingTimeInterval(-1)) == report)
    }

    @Test func theFixRequestedAtOptInMayBeARecentCachedOne() {
        // Seen in the simulator: requestLocation answered at once with a fix stamped seconds before the switch,
        // and the strict cutoff dropped it, so turning sharing on sent nothing.
        let report = LocationReport(latitude: 1, longitude: 2, accuracyM: 25, at: time, kind: .moved)
        let optIn = time.addingTimeInterval(20)
        #expect(LocationFilter.observedSinceOptIn(report, optInAt: optIn) == nil)
        #expect(LocationFilter.observedSinceOptIn(report, optInAt: optIn, requested: true) == report)
        let stale = time.addingTimeInterval(LocationFilter.requestedFixGrace + 1)
        #expect(LocationFilter.observedSinceOptIn(report, optInAt: stale, requested: true) == nil)
    }

    @Test func visitsDoNotSharePreOptInTimes() {
        let optIn = time.addingTimeInterval(1)
        let departure = time.addingTimeInterval(60)
        let arrived = LocationReport(latitude: 1, longitude: 2, accuracyM: 25, at: time, kind: .arrived)
        let left = LocationReport(latitude: 1, longitude: 2, accuracyM: 25,
                                  at: departure, kind: .left, arrivedAt: time)
        let fresh = LocationReport(latitude: 1, longitude: 2, accuracyM: 25,
                                   at: departure, kind: .left, arrivedAt: optIn)
        #expect(LocationFilter.observedSinceOptIn(arrived, optInAt: optIn) == nil)
        #expect(LocationFilter.observedSinceOptIn(left, optInAt: optIn) ==
                LocationReport(latitude: 1, longitude: 2, accuracyM: 25, at: departure, kind: .left))
        #expect(LocationFilter.observedSinceOptIn(fresh, optInAt: optIn) == fresh)
    }

    @Test func visitsUseTheObservedArrivalOrDeparture() throws {
        let departure = time.addingTimeInterval(60)
        let arrived = try #require(LocationFilter.visit(latitude: 1, longitude: 2, accuracyM: 25,
                                                        arrival: time, departure: .distantFuture))
        #expect(arrived.kind == .arrived)
        #expect(arrived.at == time)
        #expect(arrived.arrivedAt == nil)

        let left = try #require(LocationFilter.visit(latitude: 1, longitude: 2, accuracyM: 25,
                                                     arrival: time, departure: departure))
        #expect(left.kind == .left)
        #expect(left.at == departure)
        #expect(left.arrivedAt == time)

        let noArrival = try #require(LocationFilter.visit(latitude: 1, longitude: 2, accuracyM: 25,
                                                          arrival: .distantPast, departure: departure))
        #expect(noArrival.kind == .left)
        #expect(noArrival.arrivedAt == nil)
        #expect(LocationFilter.visit(latitude: 1, longitude: 2, accuracyM: 25,
                                     arrival: .distantPast, departure: .distantFuture) == nil)
    }

    @Test func locationRequestsUseTheContractAndDecodeTheServerState() async throws {
        let server = StubServer { request in
            if request.method == "DELETE" {
                return .json(200, #"{"forgotten":2,"last":null,"instances":["example"],"days":30}"#)
            }
            return .json(200, """
                {"last":{"latitude":1,"longitude":2,"accuracy_m":25,"at":"1970-01-01T01:01:00+01:00",
                "kind":"left","arrived_at":"1970-01-01T01:00:00+01:00","place":{"locality":"Bologna"},
                "received_at":"1970-01-01T01:02:00+01:00","device":"phone"},"instances":["example"],"days":30}
                """)
        }
        let report = LocationReport(latitude: 1, longitude: 2, accuracyM: 25, at: time.addingTimeInterval(60),
                                    kind: .left, arrivedAt: time, place: .init(locality: "Bologna"))
        let posted = try await server.client.reportLocation(report)
        let stored = try #require(posted.last)
        #expect(stored.arrivedAt == time)
        #expect(stored.at == time.addingTimeInterval(60))
        #expect(stored.receivedAt == time.addingTimeInterval(120))
        #expect(stored.device == "phone")
        #expect(stored.place?.locality == "Bologna")
        #expect(posted.instances == ["example"])
        #expect(posted.days == 30)

        let fetched = try await server.client.location()
        #expect(fetched == posted)
        let deleted = try await server.client.forgetLocation()
        #expect(deleted.forgotten == 2)
        #expect(deleted.state.last == nil)
        #expect(deleted.state.instances == ["example"])
        #expect(deleted.state.days == 30)

        #expect(server.requests.map(\.method) == ["POST", "GET", "DELETE"])
        for request in server.requests {
            #expect(request.path == "/app/v1/location")
            #expect(request.header("Authorization") == "Bearer 8c1f4e2a9b07d3e5.s3cret")
        }
        let body = try #require(server.requests.first?.json)
        #expect(Set(body.keys) == ["latitude", "longitude", "accuracy_m", "at", "kind", "arrived_at", "place"])
        #expect(body["latitude"] as? Double == 1)
        #expect(body["longitude"] as? Double == 2)
        #expect(body["accuracy_m"] as? Double == 25)
        #expect(body["at"] as? String == "1970-01-01T00:01:00Z")
        #expect(body["kind"] as? String == "left")
        #expect(body["arrived_at"] as? String == "1970-01-01T00:00:00Z")
        #expect(body["place"] as? [String: String] == ["locality": "Bologna"])
    }

    @Test func olderServersKeepTheStatusAndOmitTheInstanceGrant() async throws {
        let server = StubServer { _ in .json(404, #"{"error":{"code":"not_found","message":"Not found"}}"#) }
        let error = await #expect(throws: APIError.self) { _ = try await server.client.location() }
        #expect(error?.status == 404)

        let base = """
            "instance":"example","browser":{"run":false},"web_search":false,"telegram":false,
            "mail":[],"calendar":[],"drive":[],"chat":[],"google_accounts":[]
            """
        let decoder = SHAFTJSON.decoder()
        let old = try decoder.decode(AccessResponse.self, from: Data("{\(base)}".utf8))
        let new = try decoder.decode(AccessResponse.self, from: Data("{\(base),\"location\":true}".utf8))
        #expect(old.location == nil)
        #expect(new.location == true)
    }

    private func moved(latitude: Double, accuracy: Double = 25) -> LocationReport {
        LocationReport(latitude: latitude, longitude: 0, accuracyM: accuracy, at: time, kind: .moved)
    }
}
