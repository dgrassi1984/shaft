import Foundation

/// What an instance's model consumed and what its provider says is left: `GET /app/v1/usage/<n>`
/// (docs/app-api.md §15.3), shown in the Model pane's Usage section.
public struct InstanceUsage: Codable, Sendable, Equatable {
    public var instance: String
    public var model: String
    /// Today, the last 7 and the last 30 days, in that order.
    public var periods: [Period]
    /// nil: the provider reports nothing (the Claude API, self-hosted and local models).
    public var allowance: Allowance?
    public var cap: Cap
    public var unreadableRows: Int
    public var generatedAt: Date

    public struct Period: Codable, Sendable, Equatable, Identifiable {
        public var label: String
        public var days: Int
        public var since: String
        public var calls: Int
        public var errors: Int
        /// The whole prompt of every call; `cachedTokens` is the part read from the provider's cache.
        public var inputTokens: Int
        public var cachedTokens: Int
        public var outputTokens: Int
        /// Money billed, over `pricedCalls`.
        public var usd: Double
        public var pricedCalls: Int
        public var unpricedCalls: Int
        /// What plan calls would have cost on the API (Claude and Antigravity plans): never money spent.
        public var apiEquivalentUsd: Double
        public var apiEquivalentCalls: Int
        /// Per model, busiest first, only when the period saw more than one (each without its own `models`).
        public var models: [ModelTotals]?

        public var id: String { label }
    }

    public struct ModelTotals: Codable, Sendable, Equatable, Identifiable {
        public var model: String
        public var calls: Int
        public var errors: Int
        public var inputTokens: Int
        public var cachedTokens: Int
        public var outputTokens: Int
        public var usd: Double
        public var pricedCalls: Int
        public var unpricedCalls: Int
        public var apiEquivalentUsd: Double
        public var apiEquivalentCalls: Int

        public var id: String { model }
    }

    public struct Allowance: Codable, Sendable, Equatable {
        /// "plan" (windows of a subscription) or "credit" (an API key's credit limit).
        public var kind: String
        public var provider: String
        public var windows: [Window]?
        public var note: String?
        public var error: String?
        public var asOf: Double?
        public var limitUsd: Double?
        public var remainingUsd: Double?
        public var usedUsd: Double?
        public var usedTodayUsd: Double?
        public var usedWeekUsd: Double?
        public var usedMonthUsd: Double?
        public var limitReset: String?
    }

    public struct Window: Codable, Sendable, Equatable, Identifiable {
        public var name: String
        public var windowMins: Int?
        public var usedPercent: Double
        /// Seconds since 1970; nil when the plan did not say.
        public var resetsAt: Double?
        /// Past its reset with no report since: the percentage is the last one seen, not now.
        public var expired: Bool

        public var id: String { name }
        public var resets: Date? { resetsAt.map { Date(timeIntervalSince1970: $0) } }
    }

    public struct Cap: Codable, Sendable, Equatable {
        public var dailyUsd: Double
        public var spentTodayUsd: Double
    }
}

public enum UsageWords {
    /// 999, 1k, 253.9k, 104.8M, 1.5B — as the web page writes them.
    public static func tokens(_ n: Int) -> String {
        for (size, unit) in [(1e9, "B"), (1e6, "M"), (1e3, "k")] where Double(n) >= size {
            let text = String(format: "%.1f", Double(n) / size)
            return (text.hasSuffix(".0") ? String(text.dropLast(2)) : text) + unit
        }
        return String(n)
    }

    /// "104.8M in (93% cached) · 253.9k out"
    public static func traffic(input: Int, cached: Int, output: Int) -> String {
        let share = input > 0 ? " (\(cached * 100 / input)% cached)" : ""
        return "\(tokens(input)) in\(share) · \(tokens(output)) out"
    }

    /// $0.75; a few calls of a cheap model are "<$0.01", never "$0.00".
    public static func dollars(_ usd: Double) -> String {
        usd > 0 && usd < 0.005 ? "<$0.01" : String(format: "$%.2f", usd)
    }

    /// Money billed, the plan's API equivalent, and calls priced by neither: "$0.75 · 3 calls with no price".
    public static func cost(usd: Double, priced: Int, unpriced: Int, equivalent: Double, equivalentCalls: Int) -> String {
        var parts: [String] = []
        if priced > 0 { parts.append(dollars(usd)) }
        if equivalentCalls > 0 { parts.append("\(dollars(equivalent)) API equivalent (not billed)") }
        let none = unpriced - equivalentCalls
        if none > 0 { parts.append("\(none.formatted()) call\(none == 1 ? "" : "s") with no price") }
        return parts.isEmpty ? "$0.00" : parts.joined(separator: " · ")
    }
}

extension InstanceUsage.Period {
    public var traffic: String { UsageWords.traffic(input: inputTokens, cached: cachedTokens, output: outputTokens) }
    public var cost: String {
        UsageWords.cost(usd: usd, priced: pricedCalls, unpriced: unpricedCalls, equivalent: apiEquivalentUsd,
                        equivalentCalls: apiEquivalentCalls)
    }
}

extension InstanceUsage.ModelTotals {
    public var traffic: String { UsageWords.traffic(input: inputTokens, cached: cachedTokens, output: outputTokens) }
    public var cost: String {
        UsageWords.cost(usd: usd, priced: pricedCalls, unpriced: unpricedCalls, equivalent: apiEquivalentUsd,
                        equivalentCalls: apiEquivalentCalls)
    }
}
