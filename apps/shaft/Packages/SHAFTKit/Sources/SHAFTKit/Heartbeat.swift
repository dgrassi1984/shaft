import Foundation

/// The rolling cycle and token summaries for the active instances.
public struct HeartbeatResponse: Decodable, Sendable {
    public let instances: [InstanceHeartbeat]

    init(instances: [InstanceHeartbeat]) { self.instances = instances }

    private enum CodingKeys: String, CodingKey { case instances }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        instances = try c.decodeIfPresent([InstanceHeartbeat].self, forKey: .instances) ?? []
    }
}

public struct InstanceHeartbeat: Decodable, Equatable, Sendable, Identifiable {
    public struct SourceTokens: Decodable, Equatable, Sendable {
        public let source: UsageSource
        public let inputTokens: Int
        public let cachedTokens: Int
        public let outputTokens: Int
    }

    public struct Window: Decodable, Equatable, Sendable {
        public let hours: Int
        public let inputTokens: Int
        public let cachedTokens: Int
        public let outputTokens: Int
        public let sources: [SourceTokens]

        public var cachedPercent: Int? {
            guard inputTokens > 0 else { return nil }
            let cached = min(inputTokens, max(0, cachedTokens))
            return Int((100 * Double(cached) / Double(inputTokens)).rounded())
        }

        private enum CodingKeys: String, CodingKey { case hours, inputTokens, cachedTokens, outputTokens, sources }

        public init(from decoder: any Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            hours = try c.decode(Int.self, forKey: .hours)
            inputTokens = try c.decodeIfPresent(Int.self, forKey: .inputTokens) ?? 0
            cachedTokens = try c.decodeIfPresent(Int.self, forKey: .cachedTokens) ?? 0
            outputTokens = try c.decodeIfPresent(Int.self, forKey: .outputTokens) ?? 0
            sources = try c.decodeIfPresent([SourceTokens].self, forKey: .sources) ?? []
        }
    }

    public struct Hour: Decodable, Equatable, Sendable {
        public let hour: String
        public let inputTokens: Int
        public let outputTokens: Int

        private enum CodingKeys: String, CodingKey { case hour, inputTokens, outputTokens }

        public init(from decoder: any Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            hour = try c.decode(String.self, forKey: .hour)
            inputTokens = try c.decodeIfPresent(Int.self, forKey: .inputTokens) ?? 0
            outputTokens = try c.decodeIfPresent(Int.self, forKey: .outputTokens) ?? 0
        }
    }

    public struct Plan: Decodable, Equatable, Sendable {
        public let provider: String
        public let windows: [PlanWindow]
    }

    public struct PlanWindow: Decodable, Equatable, Sendable {
        public let name: String
        public let windowMins: Int?
        public let usedPercent: Double
        public let resetsAt: Double?

        public var leftPercent: Int { Int(max(0, (100 - usedPercent).rounded())) }

        public func expired(now: Date) -> Bool {
            resetsAt.map { $0 <= now.timeIntervalSince1970 } ?? false
        }

        public func resetText(now: Date, calendar: Calendar = .current) -> String? {
            guard let resetsAt else { return nil }
            let reset = Date(timeIntervalSince1970: resetsAt)
            let formatter = DateFormatter()
            formatter.locale = Locale(identifier: "en_US_POSIX")
            formatter.calendar = calendar
            formatter.timeZone = calendar.timeZone
            formatter.dateFormat = "EEE HH:mm"
            let time = formatter.string(from: reset)
            if expired(now: now) { return "Reset \(time), no report since" }
            return "Resets in \(UsageDashboard.remaining(reset.timeIntervalSince(now))) · \(time)"
        }
    }

    public let name: String
    public let lastCycle: Date?
    public let cycles24h: Int
    public let intervalS: Double?
    public let windows: [Window]
    public let hourly: [Hour]
    public let plan: Plan?
    public var id: String { name }

    private enum CodingKeys: String, CodingKey {
        case name, lastCycle, intervalS, windows, hourly, plan
        case cycles24h = "cycles24H"
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = try c.decode(String.self, forKey: .name)
        lastCycle = try c.decodeIfPresent(Date.self, forKey: .lastCycle)
        cycles24h = try c.decodeIfPresent(Int.self, forKey: .cycles24h) ?? 0
        intervalS = try c.decodeIfPresent(Double.self, forKey: .intervalS)
        windows = try c.decodeIfPresent([Window].self, forKey: .windows) ?? []
        hourly = try c.decodeIfPresent([Hour].self, forKey: .hourly) ?? []
        plan = try c.decodeIfPresent(Plan.self, forKey: .plan)
    }

    public func window(_ hours: Int) -> Window? { windows.first { $0.hours == hours } }

    public static func tokenText(_ count: Int) -> String { UsageWords.tokens(count, compact: true) }

    public var dailySourceLine: String? {
        guard let day = window(24), !day.sources.isEmpty else { return nil }
        let parts = day.sources.map { totals in
            let tokens = Self.tokenText(totals.inputTokens + totals.outputTokens)
            switch totals.source {
            case .conversation: return "\(tokens) in conversations"
            case .autonomous: return "\(tokens) autonomous"
            case .unattributed: return "\(tokens) not attributed"
            }
        }
        return "24 h: " + parts.joined(separator: " · ")
    }

    public var cadenceText: String { cadence(spoken: false) ?? "idle" }

    private func cadence(spoken: Bool) -> String? {
        guard let intervalS, intervalS > 0 else { return nil }
        let minutes = intervalS < 90 * 60
        let amount = (intervalS / (minutes ? 60 : 3600)).rounded()
        let number = String(format: "%.0f", amount)
        let unit = minutes ? (amount == 1 ? "minute" : "minutes") : (amount == 1 ? "hour" : "hours")
        return "~\(number) \(spoken ? unit : minutes ? "min" : "h")"
    }

    public func ringFraction(now: Date, running: Bool) -> Double {
        if running { return 1 }
        guard let lastCycle, let intervalS, intervalS > 0 else { return 0 }
        return min(1, max(0, now.timeIntervalSince(lastCycle) / intervalS))
    }

    public func detailLine(now: Date, calendar: Calendar = .current) -> String {
        var parts: [String] = []
        if cycles24h > 0 { parts.append("\(cycles24h) \(cycles24h == 1 ? "cycle" : "cycles") in 24 h") }
        if let cadence = cadence(spoken: false) { parts.append("every \(cadence)") }
        if let last = lastText(now: now, calendar: calendar) { parts.append("last \(last.text)") }
        return parts.joined(separator: " · ")
    }

    public func accessibilityLabel(now: Date, running: Bool, calendar: Calendar = .current) -> String {
        var parts = [name]
        if running { parts.append("in a cycle") }
        if let cadence = cadence(spoken: true) {
            parts.append("a cycle every \(cadence)")
        } else if !running {
            parts.append("idle")
        }
        if let last = lastText(now: now, calendar: calendar) {
            parts.append(last.today ? "last at \(last.text)" : "last \(last.text)")
        }
        if let day = window(24) {
            parts.append("\(Self.tokenText(day.inputTokens)) tokens read and \(Self.tokenText(day.outputTokens)) written in 24 hours")
        }
        if let plan, !plan.windows.isEmpty {
            let windows = plan.windows.map { window in
                if window.expired(now: now) {
                    return "\(window.name): \(UsageDashboard.percent(window.usedPercent)) used at last report"
                }
                return "\(window.leftPercent)% left of \(window.name)"
            }
            parts.append("\(plan.provider) plan: \(windows.joined(separator: ", "))")
        }
        return parts.joined(separator: ", ")
    }

    private func lastText(now: Date, calendar: Calendar) -> (text: String, today: Bool)? {
        guard let lastCycle else { return nil }
        let today = calendar.isDate(lastCycle, inSameDayAs: now)
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.calendar = calendar
        formatter.timeZone = calendar.timeZone
        formatter.dateFormat = today ? "HH:mm" : "EEE d MMM HH:mm"
        return (formatter.string(from: lastCycle), today)
    }
}
