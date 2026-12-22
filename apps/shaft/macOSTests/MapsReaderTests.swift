import Foundation
import MapKit
import Testing

/// The headless Maps reader's geometry and requests, with invented coordinates and no MapKit requests.
struct MapsReaderTests {
    private typealias Reader = MapsReader

    private func point(_ lat: Double, _ lon: Double) -> Reader.Coordinate {
        .init(latitude: lat, longitude: lon)
    }

    @Test func googlePolylinePrecisionFive() throws {
        let encoded = "_p~iF~ps|U_ulLnnqC_mqNvxq`@"
        let points = try Reader.decode(encoded)
        #expect(points.map(\.latitude) == [38.5, 40.7, 43.252])
        #expect(points.map(\.longitude) == [-120.2, -120.95, -126.453])
        #expect(Reader.encode(points) == encoded)
        let crossing = [point(0, 179.99999), point(0, -179.99999), point(0, -179.99999)]
        let decoded = try Reader.decode(Reader.encode(crossing))
        #expect(decoded.map(\.longitude) == crossing.map(\.longitude))
    }

    @Test(arguments: ["", "??", "???", "????~", "????!", "????~~~~~~~?", "_p~iF~ps|U_ulLnnqC_mqNvxq`"])
    func malformedPolyline(_ encoded: String) {
        #expect(throws: Reader.Failure.self) { try Reader.decode(encoded) }
    }

    @Test func positionIsMeasuredAlongTheRoad() {
        let road = [point(0, 0), point(0, 0.1), point(0, 0.1), point(0.1, 0.1)]
        let found = Reader.position(point(0.05, 0.11), on: road)
        #expect(abs(found.off - 1_113) < 20)
        #expect(abs(found.along - 16_660) < 100)
        let past = Reader.position(point(0.2, 0.1), on: road)
        #expect(abs(past.along - 22_190) < 100)
        #expect(abs(past.off - 11_060) < 100)
        let dateLine = Reader.position(point(0.01, 180), on: [point(0, 179.9), point(0, -179.9)])
        #expect(abs(dateLine.off - 1_106) < 20)
        #expect(abs(dateLine.along - 11_132) < 100)
        let stationary = Reader.position(point(0, 0.01), on: [point(0, 0), point(0, 0)])
        #expect(abs(stationary.off - 1_113) < 20 && stationary.along == 0)
    }

    @Test func samplesCoverShortAndLongRoads() throws {
        let short = Reader.samples([point(0, 0), point(0, 0.02)], within: 500)
        #expect(short.count == 1)
        #expect(abs(short[0].point.longitude - 0.01) < 0.00001)
        #expect(abs(short[0].span - 3_226) < 20)
        let medium = Reader.samples([point(0, 0), point(0, 0.2)], within: 500)
        #expect(medium.count == 3)
        #expect(medium.allSatisfy { $0.span < 9_000 })
        let long = Reader.samples([point(0, 0), point(0, 2)], within: 500)
        #expect(long.count == 12)
        let first = try #require(long.first), last = try #require(long.last)
        #expect(first.point.longitude < 0.1 && last.point.longitude > 1.9)
        #expect(abs(last.along - first.along - 11 * (first.span - 1000)) < 1)
        #expect(first.span > 9_000)
    }

    @Test func aHintIsApartFromEveryOtherRoad() throws {
        let a = point(0, 0), b = point(0, 0.1)
        let road = [a, point(0.02, 0.02), point(0.04, 0.07), b]
        let other = [a, point(0.04, 0.07), b]
        let hint = try #require(Reader.distinctHint(road, others: [[a, b], other]))
        #expect(hint.latitude == 0.02 && hint.longitude == 0.02)
        #expect(Reader.distinctHint([a, point(0.001, 0.05), b], others: [[a, b]]) == nil)
        #expect(Reader.distinctHint(road, others: []) == nil)
    }

    @Test func roadJSONSimplifiesLongLinesAndKeepsBendsAndEnds() throws {
        let points = (0 ..< 5000).map { i in
            point(i == 2500 ? 0.001 : 0, Double(i) * 0.00001)
        }
        let road = Reader.Road(name: "Example", distance: 6000, duration: 600, tolls: false, notices: [],
                               points: points, hint: points[2500])
        let encoded = try #require(road.json["points"] as? String)
        let simplified = try Reader.decode(encoded)
        #expect(simplified.count == 5)
        #expect(simplified.map(\.latitude) == [0, 0, 0.001, 0, 0])
        #expect(simplified.first?.longitude == 0 && simplified.last?.longitude == 0.04999)
        #expect(road.json["via_hint"] as? [Double] == [0.001, 0.025])
        let jitter = [point(0, 0), point(0.00005, 0.01), point(0, 0.02)]
        #expect(Reader.simplify(jitter).count == 2)
        let crossing = [point(0, 179.99), point(0, 180), point(0, -179.99)]
        #expect(Reader.simplify(crossing).map(\.longitude) == [179.99, -179.99])
    }

    @Test func alternativesWithEqualNamesHaveDistinctLabels() {
        let road = Reader.Road(name: "Example", distance: 1000, duration: 60, tolls: false, notices: [], points: nil)
        var longer = road
        longer.distance = 2000
        let names = Reader.distinguish([road, longer, road]).map(\.name)
        #expect(Set(names).count == 3)
        #expect(names[0].contains("1.0 km") && names[1].contains("2.0 km"))
        #expect(road.json["points"] is NSNull && road.json["via_hint"] is NSNull)
    }

    @Test func aMixSpansTheRoadAndDeduplicatesPlaces() {
        let samples = (0 ..< 6).map { Reader.Sample(point: point(0, 0), along: Double($0 * 8_000), span: 9_000) }
        func candidate(_ id: String, _ along: Double, _ off: Double) -> Reader.Candidate {
            .init(place: ["id": id], position: .init(off: off, along: along))
        }
        let firstTown = (0 ..< 10).map { candidate("first-\($0)", 0, Double($0 + 1)) }
        let others = (1 ..< 6).map { candidate("town-\($0)", Double($0 * 8_000), Double(100 + $0)) }
        let candidates = firstTown + others + [candidate("town-5", 40_000, 99)]
        let mixed = Reader.mix(candidates, samples: samples, limit: 8)
        #expect(mixed.count == 8)
        #expect(mixed.filter { $0.position.along == 0 }.count == 3)
        #expect(mixed.last?.position.off == 99)
        #expect(mixed.map(\.position.along) == mixed.map(\.position.along).sorted())
        let few = Reader.mix(candidates, samples: samples, limit: 3)
        #expect(few.map(\.position.along) == [0, 16_000, 40_000])
    }

    @Test func detoursKeepTheViasInOrderAndMeasureTheArrival() {
        let legs = [[point(0, 0), point(0, 0.1)], [point(0, 0.1), point(0.1, 0.1)], [point(0.1, 0.1), point(0.1, 0.2)]]
        #expect(Reader.insertion(point(0.05, 0.11), legs: legs) == 1)
        #expect(Reader.detour(base: 600, before: 200, toStop: 180, after: 280) == ["detour_s": 60, "arrive_s": 380])
        #expect(Reader.detour(base: 600, before: 0, toStop: 100, after: 300) == ["detour_s": 0, "arrive_s": 100])
    }

    @Test func aFailedAlongRegionDoesNotDiscardOtherRegions() throws {
        let road = [point(0, 0), point(0, 2)]
        let error = Reader.Failure(code: "offline", message: "first region failed")
        var started = 0, collected = 0
        let rows = try Reader.along(road, query: "example", within: 500, limit: 8, startSearch: { sample in
            started += 1
            let fails = started == 1
            return {
                #expect(started >= 4)
                collected += 1
                if fails { throw error }
                return [MKMapItem(location: CLLocation(latitude: sample.point.latitude,
                                                       longitude: sample.point.longitude), address: nil)]
            }
        })
        #expect(started == 12 && collected == 12)
        #expect(!rows.isEmpty)
        started = 0
        do {
            _ = try Reader.along(road, query: "example", within: 500, limit: 8, startSearch: { _ in
                started += 1
                let failure = started == 1 ? error : Reader.Failure(code: "throttled", message: "later failure")
                return { throw failure }
            })
            Issue.record("Expected every failed region to fail the answer")
        } catch let failure as Reader.Failure {
            #expect(failure.code == "offline")
        }
    }

    @Test func alongDeadlineCollectsStartedBatchAndStartsNoMoreRegions() throws {
        let road = [point(0, 0), point(0, 2)]
        var time: TimeInterval = 0
        var started = 0, collected = 0
        let rows = try Reader.along(road, query: "example", within: 500, limit: 8,
                                    until: 45, now: { time }) { sample in
            started += 1
            return {
                collected += 1
                time = 45
                return [MKMapItem(location: CLLocation(latitude: sample.point.latitude,
                                                       longitude: sample.point.longitude), address: nil)]
            }
        }
        #expect(started == 4 && collected == 4)
        #expect(!rows.isEmpty)
        #expect(throws: Reader.Failure.self) {
            try Reader.along(road, query: "example", within: 500, limit: 8, until: 0, startSearch: { _ in
                Issue.record("Started a region after the deadline")
                return { [] }
            })
        }
    }

    @Test func detoursDeadlineReturnsNullForUncomputedStops() throws {
        let journey = Reader.Journey(points: [point(0, 0), point(0, 2)], mode: .automobile, depart: nil)
        let answer = try Reader.detours(journey, places: [point(0, 1), point(0, 1.5)], until: 0)
        let stops = try #require(answer["stops"] as? [NSNull])
        #expect(stops.count == 2)
    }

    private func refusal(_ operation: String, _ request: [String: Any]) -> String? {
        do {
            _ = try Reader.Request(operation, request)
            return nil
        } catch { return (error as? Reader.Failure)?.code }
    }

    @Test func malformedRequestsAreRefusedBeforeMapKit() throws {
        let search: [String: Any] = ["query": "example", "center": NSNull(), "span_m": 1000, "limit": 4]
        #expect(refusal("maps-search", search) == nil)
        for (key, value) in [("query", " "), ("center", [91, 0]), ("center", [0, 181]), ("center", [true, false]),
                             ("center", [1]), ("limit", true), ("limit", 1.5), ("limit", 0), ("span_m", Double.infinity)] as [(String, Any)] {
            var malformed = search
            malformed[key] = value
            #expect(refusal("maps-search", malformed) == "bad-request")
        }
        let route: [String: Any] = ["from": [0, 1], "to": [2, 3], "via": [[1, 2]], "mode": "bike", "depart": NSNull(), "alternatives": true]
        #expect(refusal("maps-route", route) == nil)
        for (key, value) in [("mode", "plane"), ("via", [1, 2]), ("depart", "tomorrow"), ("alternatives", 1)] as [(String, Any)] {
            var malformed = route
            malformed[key] = value
            #expect(refusal("maps-route", malformed) == "bad-request")
        }
        var dated = route
        dated["depart"] = "2026-12-22T13:00:00.123+01:00"
        #expect(refusal("maps-route", dated) == nil)
        var detours = route
        detours["places"] = Array(repeating: [1, 2], count: 6)
        #expect(refusal("maps-detours", detours) == "bad-request")
        detours["places"] = [[1, 2]]
        #expect(refusal("maps-detours", detours) == nil)
        #expect(refusal("maps-along", ["points": "????", "query": "example", "within_m": 500, "limit": 8]) == nil)
        #expect(refusal("maps-along", ["points": "????", "query": "example", "within_m": -500, "limit": 8]) == "bad-request")
        #expect(refusal("maps-place", ["id": ""]) == "bad-request")
        #expect(refusal("maps-anything", [:]) == "bad-request")
        let reply = MessagesReader.reply(to: Data(#"{"op":"maps-search","query":123}"#.utf8))
        #expect(reply.count == 1)
        let header = try #require(JSONSerialization.jsonObject(with: reply[0]) as? [String: Any])
        #expect(header["error"] as? String == "bad-request")
    }

    @Test func errorsHaveStableWordsWithoutUnderlyingDetails() {
        let errors = [MKError(.loadingThrottled), MKError(.directionsNotFound), MKError(.serverFailure)]
        #expect(errors.map { Reader.failure($0).code } == ["throttled", "not-found", "failed"])
        let offline = NSError(domain: NSURLErrorDomain, code: NSURLErrorNotConnectedToInternet,
                              userInfo: [NSLocalizedDescriptionKey: "private details"])
        #expect(Reader.failure(offline).code == "offline")
        #expect(!Reader.failure(offline).message.contains("private details"))
        #expect(Reader.handles("maps-search") && !Reader.handles("reminders-lists"))
    }
}
