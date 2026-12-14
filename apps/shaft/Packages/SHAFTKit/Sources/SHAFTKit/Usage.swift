import Foundation

/// What an instance's model consumed and what its provider says is left: `GET /app/v1/usage/<n>`
/// (docs/app-api.md §15.3), shown in the instance's Usage pane.
public struct InstanceUsage: Codable, Sendable, Equatable {
    public var instance: String
    public var model: String
    /// Today, the last 7 and the last 30 days, in that order.
    public var periods: [Period]
    /// nil: the provider reports nothing (the Claude API, self-hosted and local models).
    public var allowance: Allowance?
    /// The instance's own provider first (`inUse`), then every other plan that reports an allowance; nil on a server
    /// before it (then `allowance` alone).
    public var allowances: [Allowance]?
    /// The last 30 days, oldest first, today last; nil on a server before the charts.
    public var daily: [Bucket]?
    /// The last 24 hours, oldest first, the current hour last.
    public var hourly: [Bucket]?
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
        /// Calls on a subscription plan: no charge per call.
        public var planCalls: Int
        /// Calls with no price at all (a self-hosted model).
        public var unpricedCalls: Int
        /// What plan calls would have cost on the API (Claude and Antigravity plans): never money spent.
        public var apiEquivalentUsd: Double
        public var apiEquivalentCalls: Int
        /// Model time of the counted calls, over `timedCalls`; nil on a server before it.
        public var seconds: Double?
        public var timedCalls: Int?
        /// Per model, busiest first, only when the period saw more than one (each without its own `models`).
        public var models: [ModelTotals]?
        public var sources: [SourceTotals]?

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
        public var planCalls: Int
        public var unpricedCalls: Int
        public var apiEquivalentUsd: Double
        public var apiEquivalentCalls: Int
        public var seconds: Double?
        public var timedCalls: Int?

        public var id: String { model }
    }

    public struct SourceTotals: Codable, Sendable, Equatable, Identifiable {
        public var source: UsageSource
        public var calls: Int
        public var errors: Int
        public var inputTokens: Int
        public var cachedTokens: Int
        public var outputTokens: Int
        public var usd: Double
        public var pricedCalls: Int
        public var planCalls: Int
        public var unpricedCalls: Int
        public var apiEquivalentUsd: Double
        public var apiEquivalentCalls: Int
        public var seconds: Double?
        public var timedCalls: Int?

        public var id: UsageSource { source }
    }

    /// One day (`date`) or one hour (`hour`, "YYYY-MM-DDTHH") of the instance's calls, split by model and source.
    public struct Bucket: Codable, Sendable, Equatable, Identifiable {
        public var date: String?
        public var hour: String?
        public var calls: Int
        public var errors: Int
        public var inputTokens: Int
        public var cachedTokens: Int
        public var outputTokens: Int
        public var usd: Double
        public var pricedCalls: Int
        public var planCalls: Int
        public var unpricedCalls: Int
        public var apiEquivalentUsd: Double
        public var apiEquivalentCalls: Int
        public var seconds: Double?
        public var timedCalls: Int?
        public var models: [ModelTotals]
        public var sources: [SourceTotals]?

        public var id: String { hour ?? date ?? "" }
    }

    public struct Allowance: Codable, Sendable, Equatable {
        /// "plan" (windows of a subscription) or "credit" (an API key's credit limit).
        public var kind: String
        public var provider: String
        /// The backend it belongs to (`codex`, `claudecode`, `openrouter`, …) and whether this instance uses it now;
        /// nil on a server before `allowances`.
        public var backend: String?
        public var inUse: Bool?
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
        /// How much of the window has gone by, 0–100; nil when the plan did not say or the window is past its reset.
        public var elapsedPercent: Double?

        public var id: String { name }
        public var resets: Date? { resetsAt.map { Date(timeIntervalSince1970: $0) } }
    }

    public struct Cap: Codable, Sendable, Equatable {
        public var dailyUsd: Double
        public var spentTodayUsd: Double?
        public var error: String?
    }
}

public enum UsageSource: String, Codable, CaseIterable, Sendable {
    case conversation, autonomous, unattributed
}

public enum UsageWords {
    /// 999, 1k, 253.9k, 104.8M, 1.5B — as the web page writes them.
    public static func tokens(_ n: Int) -> String {
        tokens(n, compact: false)
    }

    static func tokens(_ n: Int, compact: Bool) -> String {
        let units: [(Double, String)] = [(1e9, "B"), (1e6, "M"), (1e3, "k")]
        for (index, (size, unit)) in units.enumerated() where Double(n) >= size {
            let scaled = Double(n) / size
            if !compact {
                let text = String(format: "%.1f", scaled)
                return (text.hasSuffix(".0") ? String(text.dropLast(2)) : text) + unit
            }
            let precision = scaled >= 10 ? 1.0 : 10.0
            let rounded = (scaled * precision).rounded() / precision
            if rounded >= 1000, index > 0 { return "1" + units[index - 1].1 }
            return String(format: rounded == rounded.rounded() ? "%.0f" : "%.1f", rounded) + unit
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

    /// Money billed, plan calls (and what they would cost at API prices, where the plan says), and calls with no
    /// price at all: "$0.75 · 3 plan calls, not billed ($0.50 at API prices)".
    public static func cost(usd: Double, priced: Int, plan: Int, unpriced: Int, equivalent: Double,
                            equivalentCalls: Int) -> String {
        var parts: [String] = []
        if priced > 0 { parts.append(dollars(usd)) }
        if plan > 0 {
            parts.append("\(plan.formatted()) plan call\(plan == 1 ? "" : "s"), not billed"
                         + (equivalentCalls > 0 ? " (\(dollars(equivalent)) at API prices)" : ""))
        }
        if unpriced > 0 { parts.append("\(unpriced.formatted()) call\(unpriced == 1 ? "" : "s") with no price") }
        return parts.isEmpty ? "$0.00" : parts.joined(separator: " · ")
    }
}

extension InstanceUsage.Period {
    public var traffic: String { UsageWords.traffic(input: inputTokens, cached: cachedTokens, output: outputTokens) }
    public var cost: String {
        UsageWords.cost(usd: usd, priced: pricedCalls, plan: planCalls, unpriced: unpricedCalls,
                        equivalent: apiEquivalentUsd, equivalentCalls: apiEquivalentCalls)
    }
}

extension InstanceUsage.ModelTotals {
    public var traffic: String { UsageWords.traffic(input: inputTokens, cached: cachedTokens, output: outputTokens) }
    public var cost: String {
        UsageWords.cost(usd: usd, priced: pricedCalls, plan: planCalls, unpriced: unpricedCalls,
                        equivalent: apiEquivalentUsd, equivalentCalls: apiEquivalentCalls)
    }
}
