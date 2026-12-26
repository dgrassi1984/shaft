import Foundation

/// The notification settings as returned by the server.
public struct NotificationHours: Sendable {
    public let hold: SupervisorSetting
    public let quiet: SupervisorSetting
    public let digest: SupervisorSetting
    public let budget: SupervisorSetting
    public let topic: SupervisorSetting

    public init?(_ settings: [SupervisorSetting]) {
        guard let hold = settings.first(where: { $0.name == "SHAFT_PUSH_HOLD" }),
              let quiet = settings.first(where: { $0.name == "SHAFT_QUIET_HOURS" }),
              let digest = settings.first(where: { $0.name == "SHAFT_DIGEST_AT" }),
              let budget = settings.first(where: { $0.name == "SHAFT_PUSH_BUDGET" }),
              let topic = settings.first(where: { $0.name == "SHAFT_PUSH_TOPIC_HOURS" }) else { return nil }
        self.hold = hold
        self.quiet = quiet
        self.digest = digest
        self.budget = budget
        self.topic = topic
    }

    public enum Quiet: Equatable, Sendable {
        case off
        case hours(from: Int, to: Int)

        public init?(_ value: String) {
            if value.isEmpty {
                self = .off
                return
            }
            guard let (from, to) = NotificationHours.pair(value, separator: "-"),
                  (0..<24).contains(from), (0..<24).contains(to), from != to else { return nil }
            self = .hours(from: from, to: to)
        }

        public static func enabledValue(serverDefault: String) -> String? {
            guard let hours = Quiet(serverDefault), hours != .off else { return nil }
            return hours.value
        }

        public var value: String {
            switch self {
            case .off: ""
            case let .hours(from, to): String(format: "%02d-%02d", from, to)
            }
        }
    }

    /// The server uses integer components, with no requirement for leading zeroes.
    public static func digestMinutes(_ value: String) -> Int? {
        guard let (hour, minute) = pair(value, separator: ":"),
              (0..<24).contains(hour), (0..<60).contains(minute) else { return nil }
        return hour * 60 + minute
    }

    public static func time(_ minutes: Int) -> String {
        String(format: "%02d:%02d", minutes / 60, minutes % 60)
    }

    public static func whole(_ value: String) -> Int? {
        guard let number = integer(value), number >= 0 else { return nil }
        return number
    }

    public var warning: String? {
        guard Self.whole(hold.value) == 0 else { return nil }
        let limit = Self.whole(budget.value) ?? 0
        if case let .hours(from, to)? = Quiet(quiet.value) {
            let start = Self.time(from * 60)
            let end = Self.time(to * 60)
            if limit > 0 {
                return String(localized: "Quiet hours (\(start) to \(end)) and the limit of \(limit) a day are saved but have no effect: holding is off, so messages notify you at once.")
            }
            return String(localized: "Quiet hours (\(start) to \(end)) are saved but have no effect: holding is off, so messages notify you at once.")
        }
        if limit > 0 {
            return String(localized: "The limit of \(limit) a day is saved but has no effect: holding is off, so messages notify you at once.")
        }
        return nil
    }

    private static func pair(_ value: String, separator: Character) -> (Int, Int)? {
        let parts = value.split(separator: separator, omittingEmptySubsequences: false)
        guard parts.count == 2, let first = integer(String(parts[0])), let second = integer(String(parts[1])) else {
            return nil
        }
        return (first, second)
    }

    private static func integer(_ value: String) -> Int? {
        let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
        let sign = trimmed.first == "-" || trimmed.first == "+"
        let digits = sign ? trimmed.dropFirst() : trimmed[...]
        let groups = digits.split(separator: "_", omittingEmptySubsequences: false)
        guard !groups.isEmpty, groups.allSatisfy({ !$0.isEmpty }) else { return nil }
        var ascii = trimmed.first == "-" ? "-" : ""
        for digit in groups.joined() {
            guard digit.unicodeScalars.count == 1, digit.unicodeScalars.first?.properties.generalCategory == .decimalNumber,
                  let number = digit.wholeNumberValue else { return nil }
            ascii += String(number)
        }
        return Int(ascii)
    }
}
