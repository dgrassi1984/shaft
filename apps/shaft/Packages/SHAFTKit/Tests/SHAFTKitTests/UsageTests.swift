import Foundation
import Testing
@testable import SHAFTKit

/// GET /app/v1/usage/<n> as the server writes it (usage.summary on test rows).
private let usageExample = #"""
{"instance":"wisp","model":"codex/gpt-6.2-sol","periods":[{"label":"today","days":1,"since":"2026-12-03","calls":1,"errors":0,"input_tokens":97235,"cached_tokens":48384,"output_tokens":225,"usd":0.0,"priced_calls":0,"plan_calls":1,"unpriced_calls":0,"api_equivalent_usd":0.0,"api_equivalent_calls":0,"models":[]},{"label":"7 days","days":7,"since":"2026-11-27","calls":2,"errors":1,"input_tokens":129990,"cached_tokens":79872,"output_tokens":1084,"usd":0.00104,"priced_calls":1,"plan_calls":1,"unpriced_calls":0,"api_equivalent_usd":0.0,"api_equivalent_calls":0,"models":[{"model":"codex/gpt-6.2-sol","calls":1,"errors":0,"input_tokens":97235,"cached_tokens":48384,"output_tokens":225,"usd":0.0,"priced_calls":0,"plan_calls":1,"unpriced_calls":0,"api_equivalent_usd":0.0,"api_equivalent_calls":0},{"model":"openrouter/deepseek/deepseek-v4.1-flash","calls":1,"errors":1,"input_tokens":32755,"cached_tokens":31488,"output_tokens":859,"usd":0.00104,"priced_calls":1,"plan_calls":0,"unpriced_calls":0,"api_equivalent_usd":0.0,"api_equivalent_calls":0}]},{"label":"30 days","days":30,"since":"2026-11-04","calls":2,"errors":1,"input_tokens":129990,"cached_tokens":79872,"output_tokens":1084,"usd":0.00104,"priced_calls":1,"plan_calls":1,"unpriced_calls":0,"api_equivalent_usd":0.0,"api_equivalent_calls":0,"models":[]}],"allowance":{"kind":"plan","provider":"Codex","windows":[{"name":"5 hours","window_mins":300,"used_percent":41,"resets_at":1796313794,"expired":false},{"name":"week","window_mins":10080,"used_percent":23,"resets_at":1796888083,"expired":true}],"as_of":1796310000.0},"cap":{"daily_usd":5.0,"spent_today_usd":0.25},"unreadable_rows":0,"generated_at":"2026-12-03T17:00:00+01:00"}
"""#

private let creditExample = #"""
{"kind":"credit","provider":"OpenRouter","limit_usd":50,"remaining_usd":12.5,"used_usd":37.5,"used_today_usd":1.25,"used_week_usd":6,"used_month_usd":20,"limit_reset":"monthly","as_of":1796310000.0}
"""#

struct UsageTests {
    @Test func decodesTheServerShape() throws {
        let usage = try SHAFTJSON.decoder().decode(InstanceUsage.self, from: Data(usageExample.utf8))
        #expect(usage.periods.map(\.label) == ["today", "7 days", "30 days"])
        let week = usage.periods[1]
        #expect(week.models?.map(\.model) == ["codex/gpt-6.2-sol", "openrouter/deepseek/deepseek-v4.1-flash"])
        #expect(week.traffic == "130k in (61% cached) · 1.1k out")
        #expect(week.cost == "<$0.01 · 1 plan call, not billed")   // never "$0.00" for money spent
        #expect(usage.periods[0].traffic == "97.2k in (49% cached) · 225 out")
        #expect(usage.periods[0].cost == "1 plan call, not billed")
        let windows = try #require(usage.allowance?.windows)
        #expect(windows.map(\.name) == ["5 hours", "week"])
        #expect(windows[0].usedPercent == 41 && !windows[0].expired && windows[1].expired)
        #expect(windows[0].resets == Date(timeIntervalSince1970: 1796313794))
        #expect(usage.cap.spentTodayUsd == 0.25)
        #expect(usage.allowances == nil)
        #expect(usage.allowance?.backend == nil)
        #expect(usage.allowance?.inUse == nil)
    }

    @Test func decodesCurrentAndOtherPlanAllowances() throws {
        let payload = usageExample.replacingOccurrences(of: #""cap":"#, with: #"""
            "allowances":[
                {"kind":"plan","provider":"Codex","backend":"codex","in_use":true},
                {"kind":"plan","provider":"Claude Code","backend":"claudecode","in_use":false}
            ],"cap":
            """#)
        let usage = try SHAFTJSON.decoder().decode(InstanceUsage.self, from: Data(payload.utf8))
        let allowances = try #require(usage.allowances)
        #expect(allowances.map(\.provider) == ["Codex", "Claude Code"])
        #expect(allowances.map(\.backend) == ["codex", "claudecode"])
        #expect(allowances.map(\.inUse) == [true, false])
    }

    @Test func decodesAnOpenRouterCreditAndNoAllowance() throws {
        let credit = try SHAFTJSON.decoder().decode(InstanceUsage.Allowance.self, from: Data(creditExample.utf8))
        #expect(credit.limitUsd == 50 && credit.remainingUsd == 12.5 && credit.windows == nil)
        let none = usageExample.replacing(#/"allowance":\{.*\},"cap"/#, with: #""allowance":null,"cap""#)
        #expect(try SHAFTJSON.decoder().decode(InstanceUsage.self, from: Data(none.utf8)).allowance == nil)
    }

    @Test func words() {
        #expect([999, 1000, 253_944, 104_760_522, 1_500_000_000].map(UsageWords.tokens)
                == ["999", "1k", "253.9k", "104.8M", "1.5B"])
        #expect(UsageWords.cost(usd: 0, priced: 0, plan: 3, unpriced: 1, equivalent: 0.5, equivalentCalls: 1)
                == "3 plan calls, not billed ($0.50 at API prices) · 1 call with no price")
    }

    /// A server with the charts: 30 days and 24 hours, several models, plan windows with their elapsed share.
    private func dashboard(withSources: Bool = false) throws -> InstanceUsage {
        func counts(_ calls: Int, _ input: Int, _ cached: Int, _ out: Int, errors: Int = 0) -> String {
            #""calls":\#(calls),"errors":\#(errors),"input_tokens":\#(input),"cached_tokens":\#(cached),"output_tokens":\#(out),"usd":0.0,"priced_calls":0,"plan_calls":\#(calls),"unpriced_calls":0,"api_equivalent_usd":0.0,"api_equivalent_calls":0,"seconds":\#(Double(calls) * 5),"timed_calls":\#(calls)"#
        }
        func model(_ name: String, _ calls: Int, _ input: Int, errors: Int = 0) -> String {
            #"{"model":"\#(name)",\#(counts(calls, input, input / 2, 100, errors: errors))}"#
        }
        func source(_ name: String, _ calls: Int, _ input: Int, errors: Int = 0) -> String {
            #"{"source":"\#(name)",\#(counts(calls, input, input / 2, 100, errors: errors))}"#
        }
        // Day 0..29: "big" every day (1000 tokens in), "mid" on the last 7 days only, "a", "b", "c" once each.
        var days: [String] = []
        for d in 0..<30 {
            var models = [model("big", 1, 1000)]
            if d >= 23 { models.append(model("mid", 2, 1600, errors: 1)) }
            if d == 3 { models += [model("a", 1, 300), model("b", 1, 200), model("c", 1, 100)] }
            let date = String(format: "2026-11-%02d", d + 1)
            var sources = [source("autonomous", 1, 1000)]
            if d >= 23 { sources.insert(source("conversation", 2, 1600, errors: 1), at: 0) }
            if d == 3 { sources.append(source("unattributed", 3, 600)) }
            let split = withSources ? #","sources":[\#(sources.joined(separator: ","))]"# : ""
            days.append(#"{"date":"\#(date)",\#(counts(models.count, 0, 0, 0)),"models":[\#(models.joined(separator: ","))]\#(split)}"#)
        }
        let hours = (0..<24).map { h in
            let split = withSources ? #","sources":[\#(source("unattributed", 1, 100))]"# : ""
            return #"{"hour":"2026-11-30T\#(String(format: "%02d", h))",\#(counts(0, 0, 0, 0)),"models":[]\#(split)}"#
        }
        var json = usageExample.replacing(#""unreadable_rows""#, with:
            #""daily":[\#(days.joined(separator: ","))],"hourly":[\#(hours.joined(separator: ","))],"unreadable_rows""#)
        json = json.replacing(#""resets_at":1796313794,"expired":false"#,
                              with: #""resets_at":1796313794,"expired":false,"elapsed_percent":20.5"#)
        if withSources {
            json = json.replacing(#""label":"today""#,
                                  with: #""label":"today","sources":[\#(source("conversation", 1, 400))]"#)
        }
        return try SHAFTJSON.decoder().decode(InstanceUsage.self, from: Data(json.utf8))
    }

    @Test func modelColoursFollowThirtyDayTokensAndNeverRank() throws {
        let usage = try dashboard()
        // big: 30 × 1100; mid: 7 × 1700 (busier per day lately, still second over 30 days); then a, b, c.
        #expect(usage.modelOrder == ["big", "mid", "a", "b", "c"])
        #expect(usage.slot(of: "big") == 0 && usage.slot(of: "b") == 3 && usage.slot(of: "c") == nil)
        #expect(usage.series(of: "c") == UsageDashboard.other)
        // The week has only big and mid: their slots stay those of the month.
        #expect(usage.byModel(.week).map(\.model) == ["mid", "big"])
        #expect(usage.byModel(.week).map { usage.slot(of: $0.model) } == [1, 0])
    }

    @Test func rangesPickTheirBucketsAndModelSums() throws {
        let usage = try dashboard()
        #expect(usage.buckets(.today)?.count == 24 && usage.buckets(.week)?.count == 7 && usage.buckets(.month)?.count == 30)
        #expect(usage.buckets(.week)?.first?.date == "2026-11-24")
        let mid = try #require(usage.byModel(.week).first { $0.model == "mid" })
        #expect(mid.calls == 14 && mid.errors == 7 && mid.inputTokens == 11200 && mid.timedCalls == 14)
        #expect(mid.failurePercent == 50 && mid.cacheHitPercent == 50 && mid.averageSeconds == 5)
        #expect(usage.byModel(.today).map(\.model) == ["mid", "big"])
        #expect(usage.buckets(.week)?.last?.value(.calls, model: "mid") == 2)
        #expect(usage.buckets(.week)?.last?.value(.tokens, model: "a") == 0)
    }

    @Test func olderServerFallsBackToPeriodsAndOwnAllowance() throws {
        let usage = try SHAFTJSON.decoder().decode(InstanceUsage.self, from: Data(usageExample.utf8))
        #expect(usage.daily == nil && usage.buckets(.week) == nil)
        #expect(usage.byModel(.week).map(\.model) == ["codex/gpt-6.2-sol", "openrouter/deepseek/deepseek-v4.1-flash"])
        // One model in the period: the whole period under the instance's model, not an empty list.
        #expect(usage.byModel(.today).map(\.model) == ["codex/gpt-6.2-sol"])
        #expect(usage.shownAllowances.map(\.provider) == ["Codex"])
        #expect(usage.modelOrder.first == "codex/gpt-6.2-sol")
    }

    @Test func decodesSourcesAndSumsTheSelectedDays() throws {
        var usage = try dashboard(withSources: true)
        #expect(usage.daily?.last?.sources?.map(\.source) == [.conversation, .autonomous])
        #expect(usage.hourly?.last?.sources?.map(\.source) == [.unattributed])
        let today = usage.bySource(.today)
        let week = usage.bySource(.week)
        let month = usage.bySource(.month)
        #expect(today.map(\.source) == [.conversation, .autonomous])
        #expect(today.map(\.tokens) == [1_700, 1_100])
        #expect(week.map(\.source) == [.conversation, .autonomous])
        #expect(week.map(\.tokens) == [11_900, 7_700])
        #expect(month.map(\.source) == [.conversation, .autonomous, .unattributed])
        #expect(month.map(\.tokens) == [11_900, 33_000, 700])
        let conversations = try #require(week.first)
        #expect(conversations.calls == 14 && conversations.errors == 7 && conversations.planCalls == 14)
        #expect(conversations.cachedTokens == 5_600 && conversations.timedCalls == 14 && conversations.seconds == 70)

        usage.daily = nil
        let period = try #require(usage.period(.today)?.sources?.first)
        #expect(period.source == .conversation && period.tokens == 500)
        #expect(usage.bySource(.today) == [period])
        #expect(usage.bySource(.week).isEmpty)
    }

    @Test func missingSourcesDecodeWithAndWithoutBuckets() throws {
        let older = try SHAFTJSON.decoder().decode(InstanceUsage.self, from: Data(usageExample.utf8))
        #expect(older.period(.today)?.sources == nil)
        #expect(older.bySource(.today).isEmpty)
        let charted = try dashboard()
        #expect(charted.daily?.last?.sources == nil && charted.hourly?.last?.sources == nil)
        #expect(charted.bySource(.today).isEmpty)
    }

    @Test func paceAndLevel() throws {
        let windows = try #require(try dashboard().allowance?.windows)
        #expect(windows[0].elapsedPercent == 20.5)
        #expect(UsagePace.of(windows[0]) == .ahead)          // 41 % used, 20.5 % of the window gone
        #expect(UsagePace.of(windows[1]) == .unknown)        // expired
        var w = windows[0]
        w.usedPercent = 25
        #expect(UsagePace.of(w) == .onPace)
        #expect([0, 69.9, 70, 89, 90, 100].map { UsageLevel.of(percent: $0) }
                == [.normal, .normal, .warning, .warning, .critical, .critical])
        #expect(UsageLevel.of(percent: 95, expired: true) == .stale)
    }

    @Test func dashboardWords() {
        #expect(UsageDashboard.remaining(134 * 60) == "2 h 14 min")
        #expect(UsageDashboard.remaining((3 * 1440 + 4 * 60) * 60) == "3 days 4 h")
        #expect(UsageDashboard.remaining(-5) == "0 min")
        #expect([nil, 0, 0.4, 61.6].map(UsageDashboard.percent) == ["—", "0%", "<1%", "62%"])
        #expect(UsageDashboard.seconds(6.31) == "6.3 s" && UsageDashboard.seconds(72) == "1 min 12 s")
    }
}
