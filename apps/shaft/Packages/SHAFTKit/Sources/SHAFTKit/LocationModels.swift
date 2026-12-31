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
    public struct Background: Codable, Sendable, Equatable {
        public let state: ArrivalDetection
        public let at: Date
        public let device: String
    }

    public struct Car: Codable, Sendable, Equatable {
        public let at: Date
        public let device: String
    }

    public let last: LocationRecord?
    public let instances: [String]
    public let days: Int
    /// The places the iPhone monitors for waiting reminders. Nil from servers before place reminders.
    public var places: [WatchedPlace]? = nil
    public var background: Background? = nil
    public var car: Car? = nil
    public fileprivate(set) var carWaiting = false

    private enum CodingKeys: String, CodingKey {
        case last, instances, days, places, background, car, carWaiting
    }

    public init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        last = try fields.decodeIfPresent(LocationRecord.self, forKey: .last)
        instances = try fields.decode([String].self, forKey: .instances)
        days = try fields.decode(Int.self, forKey: .days)
        places = try fields.decodeIfPresent([WatchedPlace].self, forKey: .places)
        background = try fields.decodeIfPresent(Background.self, forKey: .background)
        car = try fields.decodeIfPresent(Car.self, forKey: .car)
        carWaiting = try fields.decodeIfPresent(Bool.self, forKey: .carWaiting) ?? false
    }

    public init(last: LocationRecord?, instances: [String], days: Int, places: [WatchedPlace]? = nil) {
        self.last = last
        self.instances = instances
        self.days = days
        self.places = places
    }
}

/// A place reminder's circle, as the iPhone watches it.
public struct WatchedPlace: Codable, Sendable, Equatable, Hashable {
    public enum Moment: String, Codable, Sendable {
        case arrive, leave
    }

    public let id: String
    public let latitude: Double
    public let longitude: Double
    public let radiusM: Double
    public let moment: Moment

    private enum CodingKeys: String, CodingKey {
        case id, latitude, longitude, radiusM, moment
    }

    public init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        id = try fields.decode(String.self, forKey: .id)
        latitude = try fields.decode(Double.self, forKey: .latitude)
        longitude = try fields.decode(Double.self, forKey: .longitude)
        radiusM = try fields.decode(Double.self, forKey: .radiusM)
        moment = (try? fields.decode(Moment.self, forKey: .moment)) ?? .arrive
    }

    public init(id: String, latitude: Double, longitude: Double, radiusM: Double) {
        self.id = id
        self.latitude = latitude
        self.longitude = longitude
        self.radiusM = radiusM
        self.moment = .arrive
    }
}

public struct LocationForgetResponse: Codable, Sendable, Equatable {
    public let forgotten: Int
    public let last: LocationRecord?
    public let instances: [String]
    public let days: Int
    public var places: [WatchedPlace]? = nil
    public var car: LocationState.Car? = nil
    public var carWaiting: Bool? = nil

    public var state: LocationState {
        var state = LocationState(last: last, instances: instances, days: days, places: places)
        state.car = car
        state.carWaiting = carWaiting ?? false
        return state
    }
}
