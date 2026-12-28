import Foundation

public enum MapLinks {
    /// The same Apple Maps link starting from the current location: Maps on CarPlay refuses a fixed start (#450).
    public static func fromHere(_ url: URL) -> URL {
        guard var components = URLComponents(url: url, resolvingAgainstBaseURL: true),
              components.host?.lowercased() == "maps.apple.com",
              let query = components.percentEncodedQuery else { return url }
        let items = query.split(separator: "&", omittingEmptySubsequences: false)
        let kept = items.filter { item in
            let name = String(item.prefix { $0 != "=" }).removingPercentEncoding
            return name != "source" && name != "source-place-id" && name != "saddr"
        }
        guard kept.count != items.count else { return url }
        components.percentEncodedQuery = kept.isEmpty ? nil : kept.joined(separator: "&")
        return components.url ?? url
    }

    /// Describe an Apple Maps link for logging without including any location or other link text.
    public static func shape(_ url: URL) -> String? {
        guard let components = URLComponents(url: url, resolvingAgainstBaseURL: true),
              components.host?.lowercased() == "maps.apple.com" else { return nil }
        let items = components.queryItems ?? []
        let path = ["/directions": "directions", "/place": "place", "/search": "search"][components.path] ?? "other"
        let start = items.contains { $0.name == "source" || $0.name == "saddr" }
        let timeNames = ["departure", "arrival", "departuretime", "arrivaltime", "departuredate", "arrivaldate",
                         "departureat", "arrivalat", "depart", "arrive", "departat", "arriveat", "departtime", "arrivetime"]
        let time = items.contains {
            let name = $0.name.lowercased().replacingOccurrences(of: "-", with: "").replacingOccurrences(of: "_", with: "")
            return timeNames.contains(name)
        }
        let waypoints = items.filter { $0.name == "waypoint" }.count
        let requestedMode = items.first { $0.name == "mode" }?.value ?? ""
        let mode = ["driving", "walking", "cycling", "transit"].contains(requestedMode) ? requestedMode : "other"
        return "\(path) start=\(start ? "yes" : "no") time=\(time ? "yes" : "no") waypoints=\(waypoints) mode=\(mode)"
    }

    private struct Waypoint {
        let value: String
        let coordinate: MapCoordinate?
    }

    private static func coordinateText(_ coordinate: MapCoordinate) -> String {
        "\(coordinate.latitude),\(coordinate.longitude)"
    }

    private static func value(_ place: ChatMap.Place, expired: Bool) -> String {
        (expired ? nil : place.coordinate.map(coordinateText)) ?? place.name
    }

    private static func waypoints(_ map: ChatMap, road: Int, stops: Set<Int>) -> [String] {
        let selected = map.selectedRoad(road)
        let selectedStops = map.stops.indices.filter { stops.contains($0) }
        let vias: [MapCoordinate]
        if let selected, road != 0 || map.usual != nil {
            vias = selected.via
        } else {
            vias = map.isExpired && !selectedStops.isEmpty ? [] : map.via
        }
        let points = vias.map { Waypoint(value: coordinateText($0), coordinate: $0) }
            + selectedStops.map {
                let place = map.stops[$0].place
                return Waypoint(value: value(place, expired: map.isExpired), coordinate: map.isExpired ? nil : place.coordinate)
            }
        let path = selected?.points.map(Polyline.decode) ?? []
        // When the server has pruned the line, retain the supplied order and use names where necessary.
        let ordered = points.enumerated().sorted { a, b in
            let first = a.element.coordinate.flatMap { Polyline.position(of: $0, on: path) }
            let second = b.element.coordinate.flatMap { Polyline.position(of: $0, on: path) }
            return (first ?? .infinity, a.offset) < (second ?? .infinity, b.offset)
        }
        return ordered.map(\.element.value)
    }

    private static func url(_ host: String, _ path: String, _ items: [URLQueryItem]) -> URL? {
        var components = URLComponents()
        components.scheme = "https"
        components.host = host
        components.path = path
        components.queryItems = items
        return components.url
    }

    private static func destination(_ map: ChatMap, stops: Set<Int>) -> ChatMap.Place? {
        map.end ?? map.stops.indices.first(where: { stops.contains($0) }).map { map.stops[$0].place }
    }

    /// Omit a fixed start with `fromHere` to avoid CarPlay's "Directions Not Supported" alert.
    public static func apple(_ map: ChatMap, road: Int, stops: Set<Int>, fromHere: Bool = false) -> URL? {
        guard let end = destination(map, stops: stops) else { return nil }
        if map.placesOnly {
            var items = [URLQueryItem(name: "name", value: end.name)]
            if !map.isExpired, let coordinate = end.coordinate { items.append(.init(name: "coordinate", value: coordinateText(coordinate))) }
            if let id = end.id { items.append(.init(name: "place-id", value: id)) }
            return url("maps.apple.com", "/place", items)
        }
        let mode = ["car": "driving", "walk": "walking", "bike": "cycling", "transit": "transit"][map.mode] ?? "driving"
        var items = [URLQueryItem(name: "destination", value: value(end, expired: map.isExpired)), .init(name: "mode", value: mode)]
        if let id = end.id { items.append(.init(name: "destination-place-id", value: id)) }
        if !fromHere, let start = map.start, !start.here {
            items.append(.init(name: "source", value: value(start, expired: map.isExpired)))
            if let id = start.id { items.append(.init(name: "source-place-id", value: id)) }
        }
        items += waypoints(map, road: road, stops: stops).map { .init(name: "waypoint", value: $0) }
        return url("maps.apple.com", "/directions", items)
    }

    public static func google(_ map: ChatMap, road: Int, stops: Set<Int>) -> URL? {
        guard let end = destination(map, stops: stops) else { return nil }
        if map.placesOnly {
            return url("www.google.com", "/maps/search/", [.init(name: "api", value: "1"), .init(name: "query", value: value(end, expired: map.isExpired))])
        }
        let mode = ["car": "driving", "walk": "walking", "bike": "bicycling", "transit": "transit"][map.mode] ?? "driving"
        var items = [URLQueryItem(name: "api", value: "1"), .init(name: "destination", value: value(end, expired: map.isExpired)),
                     .init(name: "travelmode", value: mode)]
        if let start = map.start, !start.here { items.append(.init(name: "origin", value: value(start, expired: map.isExpired))) }
        let points = waypoints(map, road: road, stops: stops)
        if !points.isEmpty { items.append(.init(name: "waypoints", value: points.joined(separator: "|"))) }
        return url("www.google.com", "/maps/dir/", items)
    }

    public static func waze(_ map: ChatMap, stops: Set<Int>) -> URL? {
        guard let end = destination(map, stops: stops) else { return nil }
        return url("www.waze.com", "/ul", [.init(name: map.isExpired || end.coordinate == nil ? "q" : "ll", value: value(end, expired: map.isExpired)),
                                           .init(name: "navigate", value: "yes")])
    }
}
