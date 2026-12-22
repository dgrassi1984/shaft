import Foundation
import Testing
@testable import SHAFTKit

struct ChatMapTests {
    private let mapJSON = """
        {"id":"m-12345678","title":"A route","mode":"bike","created":"2026-12-22T14:00:00Z",
         "computed_at":"2026-12-22T14:00:00Z","start":{"id":"a","name":"Start","lat":38.5,"lon":-120.2,"here":true},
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

    @Test func mapDecodesAndOlderAssistantItemsDefaultToEmpty() throws {
        let map = try SHAFTJSON.decoder().decode(ChatMap.self, from: Data(mapJSON.utf8))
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
        let answer = try SHAFTJSON.decoder().decode(AssistantItem.self, from: Data((prefix + ",\"maps\":[\(mapJSON)]}").utf8))
        #expect(answer.maps == [map])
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

    @Test func expiredPlacesUseNameAndIDWithoutOldTimes() throws {
        let json = """
            {"id":"m-12345678","title":"Places","mode":"walk","created":"2026-12-22T14:00:00Z",
             "computed_at":null,"start":null,"end":null,"road":0,"via":[],"usual":null,
             "stops":[{"place":{"id":"place-id","name":"A & B","here":false},"hours":null,"note":"A place"}]}
            """
        let map = try SHAFTJSON.decoder().decode(ChatMap.self, from: Data(json.utf8))
        #expect(map.computedAt == nil && map.placesOnly)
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
