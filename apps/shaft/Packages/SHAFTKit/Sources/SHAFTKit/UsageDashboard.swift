import Foundation

/// What every count of the usage contract shares, and the figures the Usage pane derives from them.
public protocol UsageCounts {
    var calls: Int { get }
    var errors: Int { get }
    var inputTokens: Int { get }
    var cachedTokens: Int { get }
    var outputTokens: Int { get }
    var usd: Double { get }
    var pricedCalls: Int { get }
    var planCalls: Int { get }
    var unpricedCalls: Int { get }
    var apiEquivalentUsd: Double { get }
    var apiEquivalentCalls: Int { get }
    var seconds: Double? { get }
    var timedCalls: Int? { get }
}

extension InstanceUsage.Period: UsageCounts {}
extension InstanceUsage.ModelTotals: UsageCounts, SummableUsageCounts {}
extension InstanceUsage.SourceTotals: UsageCounts, SummableUsageCounts {}
extension InstanceUsage.Bucket: UsageCounts {}

extension UsageCounts {
    public var tokens: Int { inputTokens + outputTokens }
    /// The share of the prompt read from the provider's cache, 0–100; nil with no prompt at all.
    public var cacheHitPercent: Double? {
        inputTokens > 0 ? Double(cachedTokens) * 100 / Double(inputTokens) : nil
    }
    /// The share of calls that failed, 0–100; nil with no calls.
    public var failurePercent: Double? { calls > 0 ? Double(errors) * 100 / Double(calls) : nil }
    /// Average model time per call; nil when no call was timed.
    public var averageSeconds: Double? {
        guard let seconds, let timed = timedCalls, timed > 0 else { return nil }
        return seconds / Double(timed)
    }
}

/// The Usage pane's period choice: Today shows the last 24 hours, the others their days.
public enum UsageRange: String, CaseIterable, Identifiable, Sendable {
    case today = "today", week = "7 days", month = "30 days"
    public var id: String { rawValue }
}

/// What the chart plots.
public enum UsageMetric: String, CaseIterable, Identifiable, Sendable {
    case tokens, calls, cacheHit, failures
    public var id: String { rawValue }
}

/// A plan window's pressure: how full it is against how much of it has gone by.
public enum UsagePace: Equatable, Sendable {
    case onPace, ahead, unknown

    /// Ahead when the window is used more than ten points faster than time passes in it.
    public static func of(_ w: InstanceUsage.Window) -> UsagePace {
        guard !w.expired, let elapsed = w.elapsedPercent else { return .unknown }
        return w.usedPercent > elapsed + 10 ? .ahead : .onPace
    }
}

/// How full a gauge is, by the share used: normal under 70 %, warning from 70 %, critical from 90 %.
public enum UsageLevel: Equatable, Sendable {
    case normal, warning, critical, stale

    public static func of(percent: Double, expired: Bool = false) -> UsageLevel {
        expired ? .stale : percent >= 90 ? .critical : percent >= 70 ? .warning : .normal
    }
}

extension InstanceUsage {
    /// Models the chart colours: by 30-day tokens, busiest first. The first `UsageDashboard.slots` keep a colour of
    /// their own for the whole answer (a period or metric switch never repaints one); the rest are "Other".
    public var modelOrder: [String] {
        var tokens: [String: Int] = [:]
        for bucket in daily ?? [] { for m in bucket.models { tokens[m.model, default: 0] += m.tokens } }
        if tokens.isEmpty {
            for period in periods { for m in period.models ?? [] { tokens[m.model] = max(tokens[m.model] ?? 0, m.tokens) } }
        }
        if tokens.isEmpty, !model.isEmpty { tokens[model] = 0 }
        return tokens.sorted { $0.value != $1.value ? $0.value > $1.value : $0.key < $1.key }.map(\.key)
    }

    /// The colour slot of a model, 0..<slots; nil: folded into "Other".
    public func slot(of model: String) -> Int? {
        guard let i = modelOrder.firstIndex(of: model), i < UsageDashboard.slots else { return nil }
        return i
    }

    /// The legend's series name of a model: itself, or "Other".
    public func series(of model: String) -> String { slot(of: model) == nil ? UsageDashboard.other : model }

    /// The allowances to show: the list when the server sends it, else the instance's own.
    public var shownAllowances: [Allowance] { allowances ?? (allowance.map { [$0] } ?? []) }

    public func period(_ range: UsageRange) -> Period? { periods.first { $0.label == range.rawValue } }

    /// The chart's buckets for a range: 24 hours for today, the last 7 or 30 days otherwise; nil on an older server.
    public func buckets(_ range: UsageRange) -> [Bucket]? {
        range == .today ? hourly : dailyBuckets(range)
    }

    private func dailyBuckets(_ range: UsageRange) -> [Bucket]? {
        switch range {
        case .today: daily.map { Array($0.suffix(1)) }
        case .week: daily.map { Array($0.suffix(7)) }
        case .month: daily
        }
    }

    /// The range's totals per model, busiest first: summed from the days (today's day for Today), else the period's
    /// own list, else the whole period under the one model.
    public func byModel(_ range: UsageRange) -> [ModelTotals] {
        if let days = dailyBuckets(range) {
            let sums = ModelTotals.sums(days.flatMap(\.models))
            return sums.values.sorted { $0.tokens != $1.tokens ? $0.tokens > $1.tokens : $0.model < $1.model }
        }
        guard let p = period(range) else { return [] }
        if let models = p.models, !models.isEmpty { return models }
        guard p.calls > 0 || p.tokens > 0 else { return [] }
        return [ModelTotals(model: model, calls: p.calls, errors: p.errors, inputTokens: p.inputTokens,
                            cachedTokens: p.cachedTokens, outputTokens: p.outputTokens, usd: p.usd,
                            pricedCalls: p.pricedCalls, planCalls: p.planCalls, unpricedCalls: p.unpricedCalls,
                            apiEquivalentUsd: p.apiEquivalentUsd, apiEquivalentCalls: p.apiEquivalentCalls,
                            seconds: p.seconds, timedCalls: p.timedCalls)]
    }

    /// The range's totals per source, summed from its days when available.
    public func bySource(_ range: UsageRange) -> [SourceTotals] {
        guard let days = dailyBuckets(range) else { return period(range)?.sources ?? [] }
        let sums = SourceTotals.sums(days.flatMap { $0.sources ?? [] })
        return UsageSource.allCases.compactMap { sums[$0] }
    }
}

private protocol SummableUsageCounts: UsageCounts, Identifiable {
    var calls: Int { get set }
    var errors: Int { get set }
    var inputTokens: Int { get set }
    var cachedTokens: Int { get set }
    var outputTokens: Int { get set }
    var usd: Double { get set }
    var pricedCalls: Int { get set }
    var planCalls: Int { get set }
    var unpricedCalls: Int { get set }
    var apiEquivalentUsd: Double { get set }
    var apiEquivalentCalls: Int { get set }
    var seconds: Double? { get set }
    var timedCalls: Int? { get set }
}

extension SummableUsageCounts {
    fileprivate static func sums(_ entries: [Self]) -> [ID: Self] {
        Dictionary(entries.map { ($0.id, $0) }, uniquingKeysWith: { $0.adding($1) })
    }

    private func adding(_ entry: Self) -> Self {
        var total = self
        total.calls += entry.calls
        total.errors += entry.errors
        total.inputTokens += entry.inputTokens
        total.cachedTokens += entry.cachedTokens
        total.outputTokens += entry.outputTokens
        total.usd += entry.usd
        total.pricedCalls += entry.pricedCalls
        total.planCalls += entry.planCalls
        total.unpricedCalls += entry.unpricedCalls
        total.apiEquivalentUsd += entry.apiEquivalentUsd
        total.apiEquivalentCalls += entry.apiEquivalentCalls
        if let seconds = entry.seconds { total.seconds = (total.seconds ?? 0) + seconds }
        if let timedCalls = entry.timedCalls { total.timedCalls = (total.timedCalls ?? 0) + timedCalls }
        return total
    }
}

extension InstanceUsage.Bucket {
    /// The bucket's start as a date (local time), for the chart's x axis.
    public var start: Date? {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = .current
        if let hour {
            f.dateFormat = "yyyy-MM-dd'T'HH"
            return f.date(from: hour)
        }
        guard let date else { return nil }
        f.dateFormat = "yyyy-MM-dd"
        return f.date(from: date)
    }

    /// The chart's value of one model in this bucket (tokens or calls), 0 when absent.
    public func value(_ metric: UsageMetric, model: String) -> Double {
        guard let m = models.first(where: { $0.model == model }) else { return 0 }
        return metric == .calls ? Double(m.calls) : Double(m.tokens)
    }
}

public enum UsageDashboard {
    /// Models with a colour of their own; the rest fold into `other`.
    public static let slots = 4
    public static let other = "Other"

    /// "2 h 14 min", "3 days 4 h", "12 min": the time until a reset, rounded to what matters.
    public static func remaining(_ interval: TimeInterval) -> String {
        let minutes = max(Int(interval / 60), 0)
        let (d, h, m) = (minutes / 1440, minutes % 1440 / 60, minutes % 60)
        if d > 0 { return h > 0 ? "\(d) day\(d == 1 ? "" : "s") \(h) h" : "\(d) day\(d == 1 ? "" : "s")" }
        if h > 0 { return m > 0 ? "\(h) h \(m) min" : "\(h) h" }
        return "\(m) min"
    }

    /// "62%", "<1%", "—"
    public static func percent(_ p: Double?) -> String {
        guard let p else { return "—" }
        return p > 0 && p < 1 ? "<1%" : "\(Int(p.rounded()))%"
    }

    /// "6.3 s", "1 min 12 s"
    public static func seconds(_ s: Double) -> String {
        s < 60 ? String(format: "%.1f s", s) : "\(Int(s) / 60) min \(Int(s) % 60) s"
    }

    /// The Cost tile: its headline and the line under it.
    public static func cost(_ c: some UsageCounts) -> (value: String, detail: String?) {
        if c.pricedCalls > 0 {
            let extra = c.planCalls > 0 ? "plus \(c.planCalls.formatted()) plan call\(c.planCalls == 1 ? "" : "s")" : nil
            return (UsageWords.dollars(c.usd), extra)
        }
        if c.planCalls > 0 {
            return ("Plan", c.apiEquivalentCalls > 0
                    ? "≈\(UsageWords.dollars(c.apiEquivalentUsd)) at API prices" : "Not billed per call")
        }
        if c.unpricedCalls > 0 { return ("No price", "\(c.unpricedCalls.formatted()) unpriced calls") }
        return ("$0.00", nil)
    }
}
