import Foundation
import Testing
@testable import SHAFTKit

struct ChatMapTests {
    private var mapJSON: String {
        """
        {"id":"m-12345678","title":"A route","mode":"bike","created":"2026-12-22T14:00:00Z",
         "computed_at":"\(ISO8601DateFormatter().string(from: Date()))","start":{"id":"a","name":"Start","lat":38.5,"lon":-120.2,"here":true},
         "end":{"id":"b","name":"Destination","lat":43.252,"lon":-126.453,"here":false},
         "road":1,"via":[],"usual":null,"roads":[
            {"name":"Road 1","distance_m":10,"duration_s":90,"tolls":false,"points":null,"via":[]},
            {"name":"Road 2","distance_m":20,"duration_s":120,"tolls":false,"points":"_p~iF~ps|U_ulLnnqC_mqNvxq`@","via":[[42,-125]]}],
         "stops":[
            {"place":{"id":null,"name":"A & B","lat":40.7,"lon":-120.95,"here":false},"detour_s":180,
             "arrive_at":"2026-12-22T14:30:00Z","hours":null,"note":"A stop"},
            {"place":{"id":null,"name":"Other","lat":43,"lon":-126,"here":false},"detour_s":null}],
         "future_field":true}
        """
    }

    @Test func mapDecodesAndOlderAssistantItemsDefaultToEmpty() throws {
        let json = mapJSON
        let map = try SHAFTJSON.decoder().decode(ChatMap.self, from: Data(json.utf8))
        #expect(map.start?.here == true)
        #expect(map.stops.first?.detourS == 180)
        #expect(map.selectedRoad(1)?.via == [MapCoordinate(latitude: 42, longitude: -125)])
        #expect(map.selectedRoad(3) == nil)
        #expect(try SHAFTJSON.decoder().decode(ChatMap.self, from: SHAFTJSON.encoder().encode(map)) == map)

        let prefix = """
            {"key":"a1","k":1,"ts":"2026-12-22T14:00:00Z","content":"Route","activity":[],
             "incomplete":false,"docs":[],"answered":[],"opened":[],"last":true
            """
        let old = try SHAFTJSON.decoder().decode(AssistantItem.self, from: Data((prefix + "}").utf8))
        #expect(old.maps.isEmpty)
        let answer = try SHAFTJSON.decoder().decode(AssistantItem.self, from: Data((prefix + ",\"maps\":[{},\(json),null]}").utf8))
        #expect(answer.maps == [map])
    }

    @Test func unreadRepliesDecodeMapsIndividuallyAndOlderRepliesDefaultToEmpty() throws {
        let map = try SHAFTJSON.decoder().decode(ChatMap.self, from: Data(mapJSON.utf8))
        let json = """
            {"conversations":[{"instance":"example","cid":"from","replies":[
                {"key":"a1","text":"Earlier"},
                {"key":"a2","text":"","maps":[{},\(mapJSON),null]},
                {"key":"a3","text":"","maps":null}
            ]}]}
            """
        let response = try SHAFTJSON.decoder().decode(UnreadResponse.self, from: Data(json.utf8))
        let replies = try #require(response.conversations.first?.replies)
        #expect(replies.count == 3)
        #expect(replies[0].maps.isEmpty)
        #expect(replies[1].text.isEmpty)
        #expect(replies[1].maps == [map])
        #expect(replies[2].maps.isEmpty)
    }

    @Test func mapsExpireLocallyAfterTwentyFourHours() throws {
        let fresh = try SHAFTJSON.decoder().decode(ChatMap.self, from: Data(mapJSON.utf8))
        #expect(!fresh.isExpired)
        var object = try #require(JSONSerialization.jsonObject(with: Data(mapJSON.utf8)) as? [String: Any])
        object["computed_at"] = ISO8601DateFormatter().string(from: Date().addingTimeInterval(-24 * 3600 - 60))
        let old = try SHAFTJSON.decoder().decode(ChatMap.self, from: JSONSerialization.data(withJSONObject: object))
        #expect(old.isExpired)
        #expect(old.selectedRoad(1) == nil)
        #expect(old.stopDetails(old.stops[0]).isEmpty)
        #expect(fresh.stopDetails(fresh.stops[0]).contains("hours not checked"))
        let link = try #require(MapLinks.apple(old, road: 1, stops: [0]))
        let query = try #require(URLComponents(url: link, resolvingAgainstBaseURL: false)?.queryItems)
        #expect(query.first { $0.name == "destination" }?.value == "Destination")
        #expect(query.filter { $0.name == "waypoint" }.compactMap(\.value) == ["A & B"])
    }

    @Test func explicitServerExpiryOverridesLocalTwentyFourHourExpiry() throws {
        var object = try #require(JSONSerialization.jsonObject(with: Data(mapJSON.utf8)) as? [String: Any])
        let formatter = ISO8601DateFormatter()
        object["expires"] = formatter.string(from: Date().addingTimeInterval(-60))
        let expired = try SHAFTJSON.decoder().decode(ChatMap.self, from: JSONSerialization.data(withJSONObject: object))
        #expect(expired.isExpired)
        #expect(expired.expires != nil)
        object["computed_at"] = formatter.string(from: Date().addingTimeInterval(-48 * 3600))
        object["expires"] = formatter.string(from: Date().addingTimeInterval(60))
        let fresh = try SHAFTJSON.decoder().decode(ChatMap.self, from: JSONSerialization.data(withJSONObject: object))
        #expect(!fresh.isExpired)
        #expect(try SHAFTJSON.decoder().decode(ChatMap.self, from: SHAFTJSON.encoder().encode(fresh)) == fresh)
    }

    @Test func alternativeToUsualRoadDoesNotIncludeBothRoadsVias() throws {
        var object = try #require(JSONSerialization.jsonObject(with: Data(mapJSON.utf8)) as? [String: Any])
        object["usual"] = "My usual route"
        object["road"] = 0
        object["via"] = [[41.0, -124.0]]
        var roads = try #require(object["roads"] as? [[String: Any]])
        roads[0]["via"] = [[41.5, -124.5]]
        object["roads"] = roads
        let map = try SHAFTJSON.decoder().decode(ChatMap.self, from: JSONSerialization.data(withJSONObject: object))
        for (road, expected) in [(0, "41.5,-124.5"), (1, "42.0,-125.0")] {
            let link = try #require(MapLinks.apple(map, road: road, stops: []))
            let items = try #require(URLComponents(url: link, resolvingAgainstBaseURL: false)?.queryItems)
            #expect(items.filter { $0.name == "waypoint" }.compactMap(\.value) == [expected])
        }
        object["usual"] = NSNull()
        let ordinary = try SHAFTJSON.decoder().decode(ChatMap.self, from: JSONSerialization.data(withJSONObject: object))
        let link = try #require(MapLinks.apple(ordinary, road: 0, stops: []))
        let items = try #require(URLComponents(url: link, resolvingAgainstBaseURL: false)?.queryItems)
        #expect(items.filter { $0.name == "waypoint" }.compactMap(\.value) == ["41.0,-124.0"])
    }

    @Test func expiredMapOmitsViasOnlyWhenStopsNeedOrdering() throws {
        var object = try #require(JSONSerialization.jsonObject(with: Data(mapJSON.utf8)) as? [String: Any])
        object["computed_at"] = NSNull()
        object["via"] = [[41.0, -124.0]]
        let map = try SHAFTJSON.decoder().decode(ChatMap.self, from: JSONSerialization.data(withJSONObject: object))
        for (stops, expected) in [(Set([0]), ["A & B"]), (Set<Int>(), ["41.0,-124.0"])] {
            let link = try #require(MapLinks.apple(map, road: 0, stops: stops))
            let items = try #require(URLComponents(url: link, resolvingAgainstBaseURL: false)?.queryItems)
            #expect(items.filter { $0.name == "waypoint" }.compactMap(\.value) == expected)
        }
    }

    @Test func usualRouteCheckOnlyAppliesToSavedRoad() throws {
        var object = try #require(JSONSerialization.jsonObject(with: Data(mapJSON.utf8)) as? [String: Any])
        object["usual"] = "My usual route"
        let map = try SHAFTJSON.decoder().decode(ChatMap.self, from: JSONSerialization.data(withJSONObject: object))
        #expect(map.isUsualRoad(1))
        #expect(!map.isUsualRoad(0))
        object["usual"] = NSNull()
        let ordinary = try SHAFTJSON.decoder().decode(ChatMap.self, from: JSONSerialization.data(withJSONObject: object))
        #expect(!ordinary.isUsualRoad(1))
    }

    @Test func oversizedMapOnlyWatchReplyRetainsFallbackText() {
        var reply = WatchReplyPayload(instance: "example", mid: nil, text: "", spoken: [], language: "en-US", voice: nil)
        reply.map = WatchMapPayload(title: String(repeating: "x", count: 70_000), points: [], stops: [], url: "https://maps.apple.com/")
        let fitted = reply.fittingMessage()
        #expect(fitted.map == nil)
        #expect(fitted.text == "There is a map in SHAFT on your iPhone.")
    }

    @Test func issue558CarKeepsTheNewestUsableMapSinceVoiceStarted() throws {
        let map = try SHAFTJSON.decoder().decode(ChatMap.self, from: Data(mapJSON.utf8))
        let json = """
            {"key":"a1","k":1,"ts":"2026-12-22T14:00:00Z","content":"Route","activity":[],
             "incomplete":false,"docs":[],"answered":[],"opened":[],"last":true}
            """
        var reply = try SHAFTJSON.decoder().decode(AssistantItem.self, from: Data(json.utf8))
        reply.maps = [map]
        #expect(CarVoiceState.latestRoute(in: [reply], since: nil) == map)
        var newer = reply
        newer.ts = reply.ts.addingTimeInterval(60)
        newer.maps = []
        #expect(CarVoiceState.latestRoute(in: [reply, newer], since: nil) == nil)
        #expect(CarVoiceState.latestRoute(in: [reply, newer], since: reply.ts) == map)
        #expect(CarVoiceState.latestRoute(in: [reply, newer], since: newer.ts) == nil)
        // An earlier trip is not offered in a new conversation.
        #expect(CarVoiceState.latestRoute(in: [reply], since: newer.ts) == nil)
        var object = try #require(JSONSerialization.jsonObject(with: Data(mapJSON.utf8)) as? [String: Any])
        object["id"] = "m-newer"
        let newMap = try SHAFTJSON.decoder().decode(ChatMap.self, from: JSONSerialization.data(withJSONObject: object))
        object["computed_at"] = NSNull()
        let expired = try SHAFTJSON.decoder().decode(ChatMap.self, from: JSONSerialization.data(withJSONObject: object))
        let unusable = try SHAFTJSON.decoder().decode(ChatMap.self, from: Data("""
            {"id":"m-empty","title":"Empty","mode":"car","created":"2026-12-22T14:00:00Z",
             "computed_at":"\(ISO8601DateFormatter().string(from: Date()))"}
            """.utf8))
        newer.maps = [expired, unusable]
        #expect(CarVoiceState.latestRoute(in: [newer, reply], since: nil) == nil)
        #expect(CarVoiceState.latestRoute(in: [newer, reply], since: reply.ts) == map)
        newer.maps = [map, newMap, expired, unusable]
        #expect(CarVoiceState.latestRoute(in: [newer, reply], since: reply.ts) == newMap)
        newer.ts = reply.ts
        #expect(CarVoiceState.latestRoute(in: [reply, newer], since: reply.ts) == newMap)
    }

    @Test func issue450FromHereRemovesOnlyTheStartFromAppleMapsLinks() throws {
        let base = "https://maps.apple.com/directions?"
        let kept = "destination=A%20%26%20B&waypoint=1%2c2&waypoint=C%2BD&mode=driving&flag#map"
        let url = try #require(URL(string: base + "source=A&source-place-id=123&saddr=B&%73ource=C&" + kept))
        #expect(MapLinks.fromHere(url).absoluteString == base + kept)
        let foreign = try #require(URL(string: "https://maps.apple.com.example/directions?source=A&saddr=B"))
        #expect(MapLinks.fromHere(foreign) == foreign)
    }

    @Test func watchMapThinsTheSelectedRoadAndSurvivesOlderPayloadsAndSizeLimits() throws {
        var object = try #require(JSONSerialization.jsonObject(with: Data(mapJSON.utf8)) as? [String: Any])
        var roads = try #require(object["roads"] as? [[String: Any]])
        // First point followed by 200 increments of 0.00001 degrees in each axis.
        roads[1]["points"] = "_p~iF~ps|U" + String(repeating: "AA", count: 200)
        object["roads"] = roads
        let map = try SHAFTJSON.decoder().decode(ChatMap.self, from: JSONSerialization.data(withJSONObject: object))
        let compact = try #require(WatchMapPayload(map))
        let path = Polyline.decode(try #require(roads[1]["points"] as? String))
        #expect(compact.points.count == 100)
        #expect(compact.points.first == path.first && compact.points.last == path.last)
        #expect(compact.stops.first?.line.contains("+3 min") == true)
        #expect(compact.stops.first?.line.contains("hours not checked") == true)
        #expect(compact.url == MapLinks.apple(map, road: map.road, stops: Set(map.stops.indices))?.absoluteString)
        var reply = WatchReplyPayload(instance: "example", mid: nil, text: "", spoken: [], language: "en-US", voice: nil)
        #expect(WatchReplyPayload(reply.dictionary)?.map == nil)
        reply.map = compact
        let data = try PropertyListSerialization.data(fromPropertyList: reply.dictionary, format: .binary, options: 0)
        let back = try #require(PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any])
        #expect(WatchReplyPayload(back) == reply)
        #expect(reply.fittingMessage() == reply)
        reply.map = WatchMapPayload(title: String(repeating: "x", count: 70_000), points: compact.points,
                                    stops: compact.stops, url: compact.url)
        reply.text = "Keep all of this."
        #expect(reply.fittingMessage().map == nil)
        #expect(reply.fittingMessage().text == reply.text)
    }

    @Test func polylineDecodesPrecisionFiveAndRejectsBadInput() {
        let points = Polyline.decode("_p~iF~ps|U_ulLnnqC_mqNvxq`@")
        #expect(points == [.init(latitude: 38.5, longitude: -120.2),
                           .init(latitude: 40.7, longitude: -120.95),
                           .init(latitude: 43.252, longitude: -126.453)])
        #expect(Polyline.decode("_p~iF~ps|U_ulLnnqC_mqNvxq`").isEmpty)
        #expect(Polyline.decode("😀").isEmpty)
    }

    @Test func linksOmitHereAndKeepSelectedStopsAndViaInRoadOrder() throws {
        let map = try SHAFTJSON.decoder().decode(ChatMap.self, from: Data(mapJSON.utf8))
        let apple = try #require(MapLinks.apple(map, road: 1, stops: [0]))
        let components = try #require(URLComponents(url: apple, resolvingAgainstBaseURL: false))
        let items = try #require(components.queryItems)
        #expect(components.path == "/directions")
        #expect(items.first { $0.name == "mode" }?.value == "cycling")
        #expect(items.first { $0.name == "destination-place-id" }?.value == "b")
        #expect(!items.contains { $0.name.hasPrefix("source") })
        #expect(items.filter { $0.name == "waypoint" }.compactMap(\.value) == ["40.7,-120.95", "42.0,-125.0"])
        let google = try #require(MapLinks.google(map, road: 1, stops: [0]))
        #expect(URLComponents(url: google, resolvingAgainstBaseURL: false)?.queryItems?.first {
            $0.name == "waypoints"
        }?.value == "40.7,-120.95|42.0,-125.0")
        let waze = try #require(MapLinks.waze(map, stops: [0]))
        #expect(URLComponents(url: waze, resolvingAgainstBaseURL: false)?.queryItems?.map(\.name) == ["ll", "navigate"])
    }

    @Test func appleDirectionsFromHereOmitFixedStart_450() throws {
        var object = try #require(JSONSerialization.jsonObject(with: Data(mapJSON.utf8)) as? [String: Any])
        var start = try #require(object["start"] as? [String: Any])
        start["here"] = false
        object["start"] = start
        let map = try SHAFTJSON.decoder().decode(ChatMap.self, from: JSONSerialization.data(withJSONObject: object))
        let fromHere = try #require(MapLinks.apple(map, road: 1, stops: [], fromHere: true))
        let items = try #require(URLComponents(url: fromHere, resolvingAgainstBaseURL: false)?.queryItems)
        #expect(!items.contains { $0.name == "source" })
        #expect(!items.contains { $0.name == "source-place-id" })
        #expect(items.first { $0.name == "destination" }?.value == "43.252,-126.453")
        #expect(items.first { $0.name == "destination-place-id" }?.value == "b")
        #expect(items.first { $0.name == "mode" }?.value == "cycling")
        #expect(items.filter { $0.name == "waypoint" }.compactMap(\.value) == ["42.0,-125.0"])

        let fixedStart = try #require(MapLinks.apple(map, road: 1, stops: []))
        let fixedItems = try #require(URLComponents(url: fixedStart, resolvingAgainstBaseURL: false)?.queryItems)
        #expect(fixedItems.first { $0.name == "source" }?.value == "38.5,-120.2")
        #expect(fixedItems.first { $0.name == "source-place-id" }?.value == "a")
    }

    @Test func appleMapLinkShapeOmitsLocationDetails_450() throws {
        let fixed = try #require(URL(string: "https://maps.apple.com/directions?source=123%20Example%20Street"
            + "&destination=46.123,9.456&destination-place-id=example-id&name=Example%20Cafe"
            + "&waypoint=Station&waypoint=47.123,9.234&mode=driving&departure-time=2026-12-22T14:00:00Z"))
        #expect(MapLinks.shape(fixed) == "directions start=yes time=yes waypoints=2 mode=driving")
        let here = try #require(URL(string: "https://maps.apple.com/directions?destination=46.123,9.456&waypoint=Station&mode=cycling"))
        #expect(MapLinks.shape(here) == "directions start=no time=no waypoints=1 mode=cycling")
        let legacy = try #require(URL(string: "https://maps.apple.com/?saddr&arrivalTime=2026-12-22T14:00:00Z"))
        #expect(MapLinks.shape(legacy) == "other start=yes time=yes waypoints=0 mode=other")
    }

    @Test func appleMapLinkShapeAllowsOnlyKnownPathsAndModes_450() throws {
        let unknown = try #require(URL(string: "https://maps.apple.com/Example%20Street?mode=Example%20Cafe"
            + "&coordinate=46.123,9.456&place-id=example-id"))
        #expect(MapLinks.shape(unknown) == "other start=no time=no waypoints=0 mode=other")
        let place = try #require(URL(string: "https://maps.apple.com/place?name=Example%20Cafe&place-id=example-id"))
        #expect(MapLinks.shape(place) == "place start=no time=no waypoints=0 mode=other")
        let search = try #require(URL(string: "https://maps.apple.com/search?query=Example%20Cafe"))
        #expect(MapLinks.shape(search) == "search start=no time=no waypoints=0 mode=other")
        let otherHost = try #require(URL(string: "https://maps.apple.com.example.org/directions?mode=driving"))
        #expect(MapLinks.shape(otherHost) == nil)
    }

    @Test func expiredPlacesUseNameAndIDWithoutOldTimes() throws {
        let json = """
            {"id":"m-12345678","title":"Places","mode":"walk","created":"2026-12-22T14:00:00Z",
             "computed_at":null,"start":null,"end":null,"road":0,"via":[],"usual":null,
             "stops":[{"place":{"id":"place-id","name":"A & B","here":false},"hours":null,"note":"A place"}]}
            """
        let map = try SHAFTJSON.decoder().decode(ChatMap.self, from: Data(json.utf8))
        #expect(map.isExpired && map.placesOnly)
        let link = try #require(MapLinks.apple(map, road: 0, stops: [0]))
        let components = try #require(URLComponents(url: link, resolvingAgainstBaseURL: false))
        #expect(components.path == "/place")
        #expect(components.queryItems == [.init(name: "name", value: "A & B"), .init(name: "place-id", value: "place-id")])
    }

    @Test func requestsUseMapRoutesAndBodies() async throws {
        let json = mapJSON
        let server = StubServer { request in
            if request.path.hasSuffix("/usual") { return .json(200, "{\"map\":\(json)}") }
            return .json(200, #"{"usual":[{"name":"Usual","start":{},"end":{},"road":{}}]}"#)
        }
        let listed = try await server.client.usualRoads("example")
        #expect(listed.usual.map(\.name) == ["Usual"])
        let saved = try await server.client.saveUsualRoad("example", map: "m-12345678", road: 1)
        #expect(saved.map.road == 1)
        _ = try await server.client.forgetUsualRoad("example", name: "Usual")
        #expect(server.requests.map(\.path) == ["/app/v1/map/example", "/app/v1/map/example/usual", "/app/v1/map/example/forget"])
        #expect(server.requests.map(\.method) == ["GET", "POST", "POST"])
        let body = try #require(server.requests[1].json)
        #expect(body["map"] as? String == "m-12345678")
        #expect(body["road"] as? Int == 1)
        #expect(server.requests[2].json?["name"] as? String == "Usual")
    }
}
