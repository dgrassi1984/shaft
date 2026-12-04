import Foundation

/// A fix sent to POST /app/v1/location.
public struct LocationReport: Codable, Sendable, Equatable {
    public enum Kind: String, Codable, Sendable {
        case arrived, left, moved
    }

    public struct Place: Codable, Sendable, Equatable {
        public let name: String?
        public let address: String?
        public let locality: String?
        public let country: String?

        public init(name: String? = nil, address: String? = nil, locality: String? = nil, country: String? = nil) {
            self.name = name
            self.address = address
            self.locality = locality
            self.country = country
        }
    }

    public let latitude: Double
    public let longitude: Double
    public let accuracyM: Double
    public let at: Date
    public let kind: Kind
    public let arrivedAt: Date?
    public var place: Place?

    public init(latitude: Double, longitude: Double, accuracyM: Double, at: Date, kind: Kind,
                arrivedAt: Date? = nil, place: Place? = nil) {
        self.latitude = latitude
        self.longitude = longitude
        self.accuracyM = accuracyM
        self.at = at
        self.kind = kind
        self.arrivedAt = kind == .left ? arrivedAt : nil
        self.place = place
    }
}

/// A fix stored by the server, including when and from which paired device it arrived.
public struct LocationRecord: Codable, Sendable, Equatable {
    public let latitude: Double
    public let longitude: Double
    public let accuracyM: Double
    public let at: Date
    public let kind: LocationReport.Kind
    public let arrivedAt: Date?
    public let place: LocationReport.Place?
    public let receivedAt: Date
    public let device: String
}

public struct LocationState: Codable, Sendable, Equatable {
    public let last: LocationRecord?
    public let instances: [String]
    public let days: Int
}

public struct LocationForgetResponse: Codable, Sendable, Equatable {
    public let forgotten: Int
    public let last: LocationRecord?
    public let instances: [String]
    public let days: Int

    public var state: LocationState { LocationState(last: last, instances: instances, days: days) }
}
