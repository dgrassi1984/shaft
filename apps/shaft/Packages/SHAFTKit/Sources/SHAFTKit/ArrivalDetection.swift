import Foundation

public enum ArrivalDetection: String, Codable, Sendable {
    case on, off, permission

    public init(isEnabled: Bool, isAlways: Bool) {
        self = isEnabled ? (isAlways ? .on : .permission) : .off
    }

    public static func shouldReport(_ state: Self, last: (state: Self, date: Date)?, now: Date) -> Bool {
        guard let last, last.state == state else { return true }
        return now.timeIntervalSince(last.date) > 24 * 60 * 60
    }

    public static func shouldOffer(_ state: Self, hasAccess: Bool, setupOffered: Bool,
                                   waiting: [String], offered: Set<String>, isDemo: Bool) -> Bool {
        guard state != .on, !isDemo else { return false }
        return (hasAccess && !setupOffered) || waiting.contains { !offered.contains($0) }
    }
}
