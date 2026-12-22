import Foundation

/// A latitude and longitude in the contract's [lat, lon] order.
public struct MapCoordinate: Codable, Hashable, Sendable {
    public let latitude: Double
    public let longitude: Double

    public init(latitude: Double, longitude: Double) {
        self.latitude = latitude
        self.longitude = longitude
    }

    public init(from decoder: any Decoder) throws {
        var values = try decoder.unkeyedContainer()
        latitude = try values.decode(Double.self)
        longitude = try values.decode(Double.self)
    }

    public func encode(to encoder: any Encoder) throws {
        var values = encoder.unkeyedContainer()
        try values.encode(latitude)
        try values.encode(longitude)
    }
}

public struct ChatMap: Codable, Hashable, Sendable, Identifiable {
    public struct Place: Codable, Hashable, Sendable {
        public let id: String?
        public let name: String
        public let address: String?
        public let lat: Double?
        public let lon: Double?
        public let phone: String?
        public let url: String?
        public let here: Bool

        private enum CodingKeys: String, CodingKey {
            case id, name, address, lat, lon, phone, url, here
        }

        public init(from decoder: any Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            id = try c.decodeIfPresent(String.self, forKey: .id)
            name = try c.decode(String.self, forKey: .name)
            address = try c.decodeIfPresent(String.self, forKey: .address)
            lat = try c.decodeIfPresent(Double.self, forKey: .lat)
            lon = try c.decodeIfPresent(Double.self, forKey: .lon)
            phone = try c.decodeIfPresent(String.self, forKey: .phone)
            url = try c.decodeIfPresent(String.self, forKey: .url)
            here = try c.decodeIfPresent(Bool.self, forKey: .here) ?? false
        }

        public var coordinate: MapCoordinate? {
            guard let lat, let lon, abs(lat) <= 90, abs(lon) <= 180 else { return nil }
            return MapCoordinate(latitude: lat, longitude: lon)
        }
    }

    public struct Road: Codable, Hashable, Sendable {
        public let name: String
        public let distanceM: Double
        public let durationS: Double
        public let tolls: Bool
        public let points: String?
        public let via: [MapCoordinate]
    }

    public struct Stop: Codable, Hashable, Sendable {
        public let place: Place
        public let detourS: Double?
        public let arriveAt: Date?
        public let hours: String?
        public let note: String?
    }

    public let id: String
    public let title: String
    public let mode: String
    public let created: Date
    public let computedAt: Date?
    public let expires: Date?
    public let start: Place?
    public let end: Place?
    public let via: [MapCoordinate]
    public let road: Int
    public let usual: String?
    public let roads: [Road]
    public let stops: [Stop]

    private enum CodingKeys: String, CodingKey {
        case id, title, mode, created, computedAt, expires, start, end, via, road, usual, roads, stops
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        title = try c.decode(String.self, forKey: .title)
        mode = try c.decode(String.self, forKey: .mode)
        created = try c.decode(Date.self, forKey: .created)
        computedAt = try c.decodeIfPresent(Date.self, forKey: .computedAt)
        expires = try c.decodeIfPresent(Date.self, forKey: .expires)
        start = try c.decodeIfPresent(Place.self, forKey: .start)
        end = try c.decodeIfPresent(Place.self, forKey: .end)
        via = try c.decodeIfPresent([MapCoordinate].self, forKey: .via) ?? []
        road = try c.decodeIfPresent(Int.self, forKey: .road) ?? 0
        usual = try c.decodeIfPresent(String.self, forKey: .usual)
        roads = try c.decodeIfPresent([Road].self, forKey: .roads) ?? []
        stops = try c.decodeIfPresent([Stop].self, forKey: .stops) ?? []
    }

    public var placesOnly: Bool { start == nil && end == nil }

    public var isExpired: Bool {
        if let expires { return Date() >= expires }
        guard let computedAt else { return true }
        return Date().timeIntervalSince(computedAt) > 24 * 60 * 60
    }

    public func stopDetails(_ stop: Stop) -> String {
        guard !isExpired else { return "" }
        var details: [String] = []
        if !placesOnly {
            if let detour = stop.detourS {
                details.append("+\((detour / 60).rounded().formatted(.number.precision(.fractionLength(0)))) min")
            }
            if let arrive = stop.arriveAt {
                let rounded = Date(timeIntervalSince1970: (arrive.timeIntervalSince1970 / 60).rounded() * 60)
                details.append("there at \(rounded.formatted(.dateTime.hour().minute()))")
            }
        }
        if let hours = stop.hours { details.append(hours) }
        else if !placesOnly, !roads.isEmpty { details.append("hours not checked") }
        return details.joined(separator: " · ")
    }

    public func isUsualRoad(_ index: Int) -> Bool {
        usual != nil && road == index
    }

    public func selectedRoad(_ index: Int) -> Road? {
        !isExpired && roads.indices.contains(index) ? roads[index] : nil
    }
}

public struct UsualRoads: Codable, Sendable, Equatable {
    /// Only the saved name is needed to display and forget an entry.
    public struct Entry: Codable, Sendable, Equatable, Identifiable {
        public let name: String
        public var id: String { name }
    }

    public let usual: [Entry]
}

public struct SavedMap: Codable, Sendable, Equatable {
    public let map: ChatMap
}
