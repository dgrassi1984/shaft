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
}
