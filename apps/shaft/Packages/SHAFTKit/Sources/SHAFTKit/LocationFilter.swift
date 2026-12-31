import Foundation

public enum LocationFilter {
    public struct SentPoint: Codable, Sendable, Equatable {
        public let latitude: Double
        public let longitude: Double
        public let sentAt: Date

        public init(report: LocationReport, sentAt: Date) {
            latitude = report.latitude
            longitude = report.longitude
            self.sentAt = sentAt
        }
    }

    public static func shouldSend(_ report: LocationReport, lastSent: SentPoint?, now: Date) -> Bool {
        guard valid(report, maximumAccuracy: 1_000) else { return false }
        guard report.kind == .moved, let lastSent else { return true }
        return now.timeIntervalSince(lastSent.sentAt) >= 30 * 60 || distance(report, from: lastSent) >= 200
    }

    /// A monitored circle can be wider than a GPS fix and each crossing is sent.
    public static func shouldSendRegionEvent(_ report: LocationReport) -> Bool {
        valid(report, maximumAccuracy: 5_000)
    }

    private static func valid(_ report: LocationReport, maximumAccuracy: Double) -> Bool {
        (0...maximumAccuracy).contains(report.accuracyM)
            && (-90...90).contains(report.latitude) && (-180...180).contains(report.longitude)
    }

    /// The fix requested when sharing is turned on: iOS answers with a recent cached one when it has it (observed in
    /// the simulator: delivered at once, stamped before the switch), and that is where the operator is now.
    public static let requestedFixGrace: TimeInterval = 120

    public static func observedSinceOptIn(_ report: LocationReport, optInAt: Date,
                                          requested: Bool = false) -> LocationReport? {
        guard report.at >= optInAt.addingTimeInterval(requested ? -requestedFixGrace : 0) else { return nil }
        guard let arrivedAt = report.arrivedAt, arrivedAt < optInAt else { return report }
        // A departure can be new even when the arrival was before sharing started.
        return LocationReport(latitude: report.latitude, longitude: report.longitude,
                              accuracyM: report.accuracyM, at: report.at, kind: report.kind, place: report.place)
    }

    /// Core Location uses distantFuture for an ongoing visit and distantPast when the arrival is unknown.
    public static func visit(latitude: Double, longitude: Double, accuracyM: Double,
                             arrival: Date, departure: Date) -> LocationReport? {
        let arrivedAt = arrival == .distantPast ? nil : arrival
        if departure == .distantFuture {
            guard let arrivedAt else { return nil }
            return LocationReport(latitude: latitude, longitude: longitude, accuracyM: accuracyM,
                                  at: arrivedAt, kind: .arrived)
        }
        return LocationReport(latitude: latitude, longitude: longitude, accuracyM: accuracyM,
                              at: departure, kind: .left, arrivedAt: arrivedAt)
    }

    private static func distance(_ report: LocationReport, from last: SentPoint) -> Double {
        let radians = Double.pi / 180
        let firstLatitude = last.latitude * radians
        let secondLatitude = report.latitude * radians
        let halfLatitudeChange = (secondLatitude - firstLatitude) / 2
        let halfLongitudeChange = (report.longitude - last.longitude) * radians / 2
        let haversine = pow(sin(halfLatitudeChange), 2)
            + cos(firstLatitude) * cos(secondLatitude) * pow(sin(halfLongitudeChange), 2)
        return 2 * 6_371_000 * asin(sqrt(min(1, haversine)))
    }
}

/// The iPhone's connection to a car, while the server does not have it yet.
public enum CarConnection {
    /// As long as the server lets one fire reminders: sent later, it would do nothing.
    public static let keptFor: TimeInterval = 600

    public static func isCurrent(_ at: Date, now: Date) -> Bool {
        now.timeIntervalSince(at) < keptFor
    }

    /// The server read it and will not take it (or has no such route): asking again gets the same answer. No network,
    /// a server that is down or too busy, and a store it could not read are worth asking again.
    public static func isRefused(_ error: APIError) -> Bool {
        guard let status = error.status else { return false }
        return (400..<500).contains(status) && status != 408 && status != 429
    }
}
