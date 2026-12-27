import Charts
import SHAFTKit
import SwiftUI
#if os(macOS)
import AppKit
#else
import UIKit
#endif

/// The instance's Usage pane (`GET /app/v1/usage/<n>`): the plans' allowance with their pace, then what the
/// instance's model consumed over a chosen range — tiles, a chart over time, and the same by source and by model. The
/// web's Access page draws the same hierarchy (web_config.usage_panel); the rules both follow are in docs/app-api.md §15.3.
struct UsagePane: View {
    let store: InstanceSettingsStore
    @AppStorage("usage.range") private var rangeRaw = UsageRange.week.rawValue
    @AppStorage("usage.metric") private var metricRaw = UsageMetric.tokens.rawValue

    private var range: UsageRange { UsageRange(rawValue: rangeRaw) ?? .week }
    private var metric: UsageMetric { UsageMetric(rawValue: metricRaw) ?? .tokens }

    var body: some View {
        Group {
            if store.usageMissing {
                Section {
                    Text("This server does not report usage yet. Update it to see what the model consumed.")
                        .foregroundStyle(Color.textSecondary)
                }
                .listRowBackground(Color.elevated)
            } else if let usage = store.usage {
                if let error = store.usageRead.failure {
                    let date = usage.generatedAt.formatted(.relative(presentation: .named))
                    Section {
                        LoadWarnings(String(localized: "Could not refresh: \(error). The figures below are from \(date).")) {
                            await store.loadUsage()
                        }
                    }
                    .listRowBackground(Color.elevated)
                } else if store.usageRead.isUpdating(hasRows: true) {
                    Section { LoadUpdating() }
                        .listRowBackground(Color.elevated)
                }
                ForEach(Array(usage.shownAllowances.enumerated()), id: \.offset) { _, a in
                    PlanSection(allowance: a)
                }
                if store.usageRead.isEmpty(hasRows: !usage.shownAllowances.isEmpty) {
                    Section("Allowance") {
                        Text("This provider reports no allowance to SHAFT.").foregroundStyle(Color.textSecondary)
                    }
                    .listRowBackground(Color.elevated)
                }
                consumption(usage)
            } else {
                Section("Usage") {
                    if store.usageRead.isPending(hasRows: false) {
                        LoadPending("Loading usage…")
                    }
                    LoadWarnings(store.usageRead.failure) { await store.loadUsage() }
                }
                .listRowBackground(Color.elevated)
            }
        }
        .task(id: [store.instance, store.settings?.model.value ?? "", store.settings?.model.backend ?? ""]) {
            await store.loadUsage()
        }
        .refreshable {
            UXLog.shared.record(.control, "refresh", at: UXPlace(file: #fileID, line: #line, function: #function))
            await store.loadUsage()
        }
    }

    @ViewBuilder
    private func consumption(_ usage: InstanceUsage) -> some View {
        Section {
            Picker("Range", selection: $rangeRaw) {
                Text("Today").tag(UsageRange.today.rawValue)
                Text("7 days").tag(UsageRange.week.rawValue)
                Text("30 days").tag(UsageRange.month.rawValue)
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            if let period = usage.period(range) {
                Tiles(counts: period)
            }
        } header: {
            Text("Usage")
        } footer: {
            Text(usage.shownAllowances.isEmpty
                 ? "This instance's own calls to its model."
                 : "This instance's own calls to its model. A plan bills nothing per call.")
                .foregroundStyle(Color.textSecondary)
        }
        .listRowBackground(Color.elevated)
        if let buckets = usage.buckets(range) {
            Section {
                Picker("Show", selection: $metricRaw) {
                    Text("Tokens").tag(UsageMetric.tokens.rawValue)
                    Text("Calls").tag(UsageMetric.calls.rawValue)
                    Text("Cache hit").tag(UsageMetric.cacheHit.rawValue)
                    Text("Failures").tag(UsageMetric.failures.rawValue)
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                UsageChart(usage: usage, buckets: buckets, metric: metric, hourly: range == .today)
            } header: {
                Text(range == .today ? "Last 24 hours" : range == .week ? "Last 7 days" : "Last 30 days")
            }
            .listRowBackground(Color.elevated)
        }
        let sources = usage.bySource(range)
        if !sources.isEmpty {
            Section {
                let total = max(sources.map(\.tokens).reduce(0, +), 1)
                ForEach(sources) { source in
                    UsageBreakdownRow(name: sourceName(source.source), totals: source,
                                      share: Double(source.tokens) / Double(total),
                                      color: UsageColors.color(for: source.source))
                }
            } header: {
                Text("By source")
            } footer: {
                if sources.contains(where: { $0.source == .unattributed }) {
                    Text("Not attributed: calls from before SHAFT recorded whom they served, made when no run was recorded or while a conversation and a run overlapped.")
                        .font(.footnote).foregroundStyle(Color.textSecondary)
                }
            }
            .listRowBackground(Color.elevated)
        }
        let models = usage.byModel(range)
        if !models.isEmpty {
            Section {
                let total = max(models.map(\.tokens).reduce(0, +), 1)
                ForEach(models) { m in
                    UsageBreakdownRow(name: m.model, totals: m, share: Double(m.tokens) / Double(total),
                                      color: UsageColors.color(usage.slot(of: m.model)))
                }
                if usage.unreadableRows > 0 {
                    Text("\(usage.unreadableRows) ledger lines could not be read and are not counted.")
                        .font(.footnote).foregroundStyle(Color.warning)
                }
            } header: {
                Text("By model")
            }
            .listRowBackground(Color.elevated)
        }
    }

    private func sourceName(_ source: UsageSource) -> String {
        switch source {
        case .conversation: "Conversations"
        case .autonomous: "Autonomous runs"
        case .unattributed: "Not attributed"
        }
    }
}

// MARK: - Plans

private struct PlanSection: View {
    let allowance: InstanceUsage.Allowance

    var body: some View {
        Section {
            if let error = allowance.error {
                Text(error).font(.footnote).foregroundStyle(Color.warning)
            } else if allowance.kind == "credit" {
                CreditGauge(allowance: allowance)
            } else if let windows = allowance.windows, !windows.isEmpty {
                ForEach(windows) { WindowGauge(window: $0) }
            } else if let note = allowance.note {
                Text(note).font(.footnote).foregroundStyle(Color.textSecondary)
            }
        } header: {
            HStack(spacing: Design.Space.s8) {
                Text(allowance.kind == "credit" ? "\(allowance.provider) key" : "\(allowance.provider) plan")
                if let inUse = allowance.inUse {
                    Text(inUse ? "In use" : "Not in use")
                        .font(.caption2.weight(.semibold))
                        .textCase(nil)
                        .padding(.horizontal, 6).padding(.vertical, 1)
                        .foregroundStyle(inUse ? Color.accentColor : Color.textSecondary)
                        .background(Capsule().strokeBorder(inUse ? Color.accentColor : Color.hairline))
                }
            }
        } footer: {
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                if allowance.kind == "plan", let asOf = allowance.asOf {
                    Text("As the plan last reported, \(Date(timeIntervalSince1970: asOf).formatted(.relative(presentation: .named))).")
                }
                if allowance.kind == "credit" {
                    Text("The key is shared by every instance that uses it.")
                } else if allowance.inUse == false {
                    Text("Shared with every instance on this plan and your own use of it.")
                }
            }
            .foregroundStyle(Color.textSecondary)
        }
        .listRowBackground(Color.elevated)
    }
}

/// A plan window: how full it is, a tick at how much of it has gone by, and when it resets.
private struct WindowGauge: View {
    let window: InstanceUsage.Window

    var body: some View {
        let level = UsageLevel.of(percent: window.usedPercent, expired: window.expired)
        let pace = UsagePace.of(window)
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            HStack(alignment: .firstTextBaseline) {
                Text(window.name.prefix(1).uppercased() + window.name.dropFirst())
                    .font(.subheadline.weight(.medium))
                Spacer()
                Text(UsageDashboard.percent(window.usedPercent))
                    .font(.title3.weight(.semibold).monospacedDigit())
                    .foregroundStyle(window.expired ? Color.textSecondary : Color.textPrimary)
                Text("used").font(.footnote).foregroundStyle(Color.textSecondary)
            }
            GaugeBar(fraction: window.usedPercent / 100, tick: window.elapsedPercent.map { $0 / 100 },
                     color: UsageColors.level(level))
            HStack(spacing: Design.Space.s8) {
                if let resets = window.resets {
                    Text(window.expired
                         ? "Reset \(resets.formatted(date: .abbreviated, time: .shortened)), no report since"
                         : "Resets in \(UsageDashboard.remaining(resets.timeIntervalSinceNow)) · \(resets.formatted(.dateTime.weekday(.abbreviated).hour().minute()))")
                }
                Spacer(minLength: 0)
                switch pace {
                case .ahead:
                    Label("Ahead of pace", systemImage: "exclamationmark.triangle.fill")
                        .foregroundStyle(Color.warning)
                case .onPace:
                    Text("On pace")
                case .unknown:
                    EmptyView()
                }
            }
            .font(.footnote)
            .foregroundStyle(Color.textSecondary)
        }
        .padding(.vertical, Design.Space.s4)
        .accessibilityElement(children: .combine)
    }
}

private struct CreditGauge: View {
    let allowance: InstanceUsage.Allowance

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            if let limit = allowance.limitUsd {
                let left = allowance.remainingUsd ?? 0
                let used = limit > 0 ? (limit - left) / limit : 0
                HStack(alignment: .firstTextBaseline) {
                    Text("Credit").font(.subheadline.weight(.medium))
                    Spacer()
                    Text(UsageWords.dollars(left)).font(.title3.weight(.semibold).monospacedDigit())
                    Text("left of \(UsageWords.dollars(limit))").font(.footnote).foregroundStyle(Color.textSecondary)
                }
                GaugeBar(fraction: used, tick: nil, color: UsageColors.level(.of(percent: used * 100)))
                if let reset = allowance.limitReset {
                    Text("Resets \(reset)").font(.footnote).foregroundStyle(Color.textSecondary)
                }
            } else {
                LabeledContent("Limit", value: "None on this key")
            }
            HStack(spacing: Design.Space.s16) {
                if let today = allowance.usedTodayUsd { Stat(label: "Today", value: UsageWords.dollars(today)) }
                if let week = allowance.usedWeekUsd { Stat(label: "This week", value: UsageWords.dollars(week)) }
                if let month = allowance.usedMonthUsd { Stat(label: "This month", value: UsageWords.dollars(month)) }
            }
        }
        .padding(.vertical, Design.Space.s4)
    }

    private struct Stat: View {
        let label: LocalizedStringKey
        let value: String
        var body: some View {
            VStack(alignment: .leading, spacing: 0) {
                Text(label).font(.caption).foregroundStyle(Color.textSecondary)
                Text(value).font(.subheadline.monospacedDigit())
            }
        }
    }
}

/// A rounded bar on a hairline track; `tick` marks how much of the window has gone by.
private struct GaugeBar: View {
    let fraction: Double
    let tick: Double?
    let color: Color

    var body: some View {
        GeometryReader { geo in
            let w = geo.size.width
            ZStack(alignment: .leading) {
                Capsule().fill(Color.hairline)
                Capsule().fill(color).frame(width: max(w * min(max(fraction, 0), 1), fraction > 0 ? 6 : 0))
                if let tick {
                    RoundedRectangle(cornerRadius: Design.Radius.tick)
                        .fill(Color.textPrimary)
                        .frame(width: 2, height: 14)
                        .offset(x: min(max(w * tick - 1, 0), w - 2))
                        .accessibilityLabel("\(Int(tick * 100))% of the window gone by")
                }
            }
        }
        .frame(height: 8)
        .padding(.vertical, 3)
    }
}

// MARK: - Tiles

private struct Tiles: View {
    let counts: any UsageCounts

    var body: some View {
        let cost = UsageDashboard.cost(counts)
        ViewThatFits(in: .horizontal) {
            HStack(alignment: .top, spacing: Design.Space.s12) {
                callsTile.frame(minWidth: 110)
                tokensTile.frame(minWidth: 110)
                cacheTile.frame(minWidth: 110)
                costTile(cost).frame(minWidth: 130)
            }
            Grid(alignment: .topLeading, horizontalSpacing: Design.Space.s12, verticalSpacing: Design.Space.s12) {
                GridRow { callsTile; tokensTile }
                GridRow { cacheTile; costTile(cost) }
            }
        }
        .padding(.vertical, Design.Space.s4)
    }

    private var callsTile: some View {
        Tile(title: "Calls", value: counts.calls.formatted()) {
            if counts.errors > 0 {
                Label("\(counts.errors.formatted()) failed (\(UsageDashboard.percent(counts.failurePercent)))",
                      systemImage: "xmark.octagon.fill")
                    .foregroundStyle(Color.danger)
            } else if let avg = counts.averageSeconds {
                Text("avg \(UsageDashboard.seconds(avg)) · none failed")
            } else {
                Text("none failed")
            }
        }
    }

    private var tokensTile: some View {
        Tile(title: "Tokens", value: UsageWords.tokens(counts.tokens)) {
            Text("\(UsageWords.tokens(counts.inputTokens)) in · \(UsageWords.tokens(counts.outputTokens)) out")
        }
    }

    private var cacheTile: some View {
        Tile(title: "Cache hit", value: UsageDashboard.percent(counts.cacheHitPercent)) {
            Text("\(UsageWords.tokens(counts.cachedTokens)) cached")
        }
    }

    private func costTile(_ cost: (value: String, detail: String?)) -> some View {
        Tile(title: "Cost", value: cost.value) {
            if let detail = cost.detail { Text(detail) }
        }
    }
}

private struct Tile<Detail: View>: View {
    let title: LocalizedStringKey
    let value: String
    @ViewBuilder let detail: Detail

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title).font(.caption.weight(.medium)).foregroundStyle(Color.textSecondary)
            Text(value).font(.title2.weight(.semibold).monospacedDigit()).foregroundStyle(Color.textPrimary)
                .lineLimit(1).minimumScaleFactor(0.7)
            detail.font(.caption).foregroundStyle(Color.textSecondary).lineLimit(2)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(Design.Space.s12)
        .background(RoundedRectangle(cornerRadius: Design.Radius.card).fill(Color.canvas))
        .accessibilityElement(children: .combine)
    }
}

// MARK: - Chart

private struct UsageChart: View {
    let usage: InstanceUsage
    let buckets: [InstanceUsage.Bucket]
    let metric: UsageMetric
    let hourly: Bool
    @State private var selected: Date?

    private struct Point: Identifiable {
        let start: Date
        let series: String
        let value: Double
        var id: String { "\(start.timeIntervalSince1970)|\(series)" }
    }

    private var names: [String] { Array(usage.modelOrder.prefix(UsageDashboard.slots)) + [UsageDashboard.other] }

    /// Stacked points per series (the busiest models first, then Other), for tokens and calls.
    private var stacked: [Point] {
        buckets.flatMap { b -> [Point] in
            guard let start = b.start else { return [] }
            var values: [String: Double] = [:]
            for m in b.models {
                values[usage.series(of: m.model), default: 0] += metric == .calls ? Double(m.calls) : Double(m.tokens)
            }
            return names.compactMap { n in values[n].map { Point(start: start, series: n, value: $0) } }
        }
    }

    private var unit: Calendar.Component { hourly ? .hour : .day }

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            chart
                .frame(height: 180)
                .chartXSelection(value: $selected)
                #if os(iOS)
                // A tap shows a day's or an hour's numbers and keeps them (a press inside the scrolling form would
                // drop them as the finger lifts); a second tap hides them. The Mac shows them on hover.
                .chartGesture { proxy in
                    SpatialTapGesture().onEnded { tap in
                        if selected == nil { proxy.selectXValue(at: tap.location.x) } else { selected = nil }
                    }
                }
                #endif
            legend
        }
        .padding(.vertical, Design.Space.s4)
    }

    @ViewBuilder
    private var chart: some View {
        switch metric {
        case .tokens, .calls:
            Chart {
                ForEach(stacked) { p in
                    BarMark(x: .value("Time", p.start, unit: unit),
                            y: .value(metric == .calls ? "Calls" : "Tokens", p.value), width: .ratio(0.7))
                        .foregroundStyle(by: .value("Model", p.series))
                }
                selection
            }
            .chartForegroundStyleScale(domain: names, range: names.map { UsageColors.color(usage.slot(of: $0)) })
            .chartLegend(.hidden)
            .chartYAxis { yAxis { UsageWords.tokens(Int($0)) } }
            .chartXAxis { xAxis }
        case .cacheHit:
            Chart {
                ForEach(buckets) { b in
                    if let start = b.start, let hit = b.cacheHitPercent {
                        LineMark(x: .value("Time", start, unit: unit), y: .value("Cache hit", hit))
                            .interpolationMethod(.monotone)
                            .foregroundStyle(UsageColors.color(0))
                            .lineStyle(StrokeStyle(lineWidth: 2))
                        PointMark(x: .value("Time", start, unit: unit), y: .value("Cache hit", hit))
                            .symbolSize(24)
                            .foregroundStyle(UsageColors.color(0))
                    }
                }
                selection
            }
            .chartYScale(domain: 0...100)
            .chartYAxis { yAxis { "\(Int($0))%" } }
            .chartXAxis { xAxis }
        case .failures:
            Chart {
                ForEach(buckets) { b in
                    if let start = b.start {
                        BarMark(x: .value("Time", start, unit: unit), y: .value("Failures", b.errors), width: .ratio(0.7))
                            .foregroundStyle(Color.danger)
                            .clipShape(UnevenRoundedRectangle(topLeadingRadius: 3, topTrailingRadius: 3))
                    }
                }
                selection
            }
            .chartYAxis { yAxis { "\(Int($0))" } }
            .chartXAxis { xAxis }
        }
    }

    /// The bucket under the pointer: a rule and its numbers.
    @ChartContentBuilder
    private var selection: some ChartContent {
        if let selected, let b = bucket(at: selected), let start = b.start {
            RuleMark(x: .value("Time", start, unit: unit))
                .foregroundStyle(Color.textTertiary.opacity(0.5))
                .zIndex(-1)
            // The callout rides a second, invisible rule above the bars, so no bar paints over it.
            RuleMark(x: .value("Time", start, unit: unit))
                .foregroundStyle(.clear)
                .zIndex(1)
                .annotation(position: .top, spacing: 0,
                            overflowResolution: .init(x: .fit(to: .chart), y: .fit(to: .chart))) {
                    Callout(usage: usage, bucket: b, hourly: hourly)
                }
        }
    }

    private func bucket(at date: Date) -> InstanceUsage.Bucket? {
        let cal = Calendar.current
        return buckets.first { b in b.start.map { cal.isDate($0, equalTo: date, toGranularity: unit) } ?? false }
    }

    private func yAxis(_ format: @escaping (Double) -> String) -> some AxisContent {
        AxisMarks(position: .leading, values: .automatic(desiredCount: 3)) { value in
            AxisGridLine().foregroundStyle(Color.hairline)
            AxisValueLabel {
                if let v = value.as(Double.self) { Text(format(v)).font(.caption2).foregroundStyle(Color.textSecondary) }
            }
        }
    }

    private var xAxis: some AxisContent {
        AxisMarks(values: .stride(by: unit, count: hourly ? 6 : buckets.count > 7 ? 7 : 1)) { value in
            AxisValueLabel {
                if let d = value.as(Date.self) {
                    Text(hourly ? d.formatted(.dateTime.hour()) : buckets.count > 7
                         ? d.formatted(.dateTime.day().month(.abbreviated)) : d.formatted(.dateTime.weekday(.abbreviated)))
                        .font(.caption2).foregroundStyle(Color.textSecondary)
                }
            }
        }
    }

    @ViewBuilder
    private var legend: some View {
        switch metric {
        case .tokens, .calls:
            let shown = Set(buckets.flatMap { $0.models.map { usage.series(of: $0.model) } })
            let present = names.filter(shown.contains)
            if present.count > 1 {
                FlowLegend(items: present.map { ($0, UsageColors.color(usage.slot(of: $0))) })
            }
        case .cacheHit:
            Text("Share of the prompt read from the provider's cache.").font(.caption).foregroundStyle(Color.textSecondary)
        case .failures:
            Text("Calls that ended in an error.").font(.caption).foregroundStyle(Color.textSecondary)
        }
    }
}

private struct FlowLegend: View {
    let items: [(String, Color)]

    var body: some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: Design.Space.s12) { entries }
            VStack(alignment: .leading, spacing: Design.Space.s4) { entries }
        }
    }

    private var entries: some View {
        ForEach(items, id: \.0) { name, color in
            HStack(spacing: Design.Space.s4) {
                RoundedRectangle(cornerRadius: Design.Radius.swatch).fill(color).frame(width: 10, height: 10)
                Text(name).font(.caption).foregroundStyle(Color.textSecondary).lineLimit(1)
            }
        }
    }
}

/// The numbers of one hour or day, over the chart.
private struct Callout: View {
    let usage: InstanceUsage
    let bucket: InstanceUsage.Bucket
    let hourly: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            if let start = bucket.start {
                Text(hourly ? start.formatted(.dateTime.weekday(.abbreviated).hour().minute())
                     : start.formatted(.dateTime.weekday(.abbreviated).day().month(.abbreviated)))
                    .font(.caption.weight(.semibold))
            }
            Text("\(bucket.calls.formatted()) calls · \(UsageWords.tokens(bucket.tokens)) tokens")
            Text("\(UsageDashboard.percent(bucket.cacheHitPercent)) cached"
                 + (bucket.errors > 0 ? " · \(bucket.errors) failed" : ""))
            ForEach(bucket.models.prefix(4)) { m in
                HStack(spacing: Design.Space.s4) {
                    RoundedRectangle(cornerRadius: Design.Radius.swatch).fill(UsageColors.color(usage.slot(of: m.model)))
                        .frame(width: 8, height: 8)
                    Text("\(m.model) \(UsageWords.tokens(m.tokens))").lineLimit(1)
                }
            }
        }
        .font(.caption2.monospacedDigit())
        .foregroundStyle(Color.textPrimary)
        .padding(Design.Space.s8)
        .background(RoundedRectangle(cornerRadius: Design.Radius.pill).fill(Color.elevated)
            .shadow(color: .black.opacity(0.15), radius: 6, y: 2))
        .overlay(RoundedRectangle(cornerRadius: Design.Radius.pill).strokeBorder(Color.hairline))
    }
}

// MARK: - Usage breakdown

private struct UsageBreakdownRow: View {
    let name: String
    let totals: any UsageCounts
    let share: Double
    let color: Color

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            HStack(spacing: Design.Space.s8) {
                RoundedRectangle(cornerRadius: Design.Radius.swatch).fill(color).frame(width: 12, height: 12)
                Text(name).font(.subheadline.weight(.medium)).lineLimit(1).truncationMode(.middle)
                Spacer()
                Text(UsageDashboard.percent(share * 100)).font(.subheadline.monospacedDigit())
                    .foregroundStyle(Color.textSecondary)
            }
            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule().fill(Color.hairline)
                    Capsule().fill(color).frame(width: max(geo.size.width * share, share > 0 ? 4 : 0))
                }
            }
            .frame(height: 4)
            Text(detail).font(.caption.monospacedDigit()).foregroundStyle(Color.textSecondary)
            if totals.errors > 0 {
                Text("\(totals.errors.formatted()) failed (\(UsageDashboard.percent(totals.failurePercent)))")
                    .font(.caption).foregroundStyle(Color.danger)
            }
        }
        .padding(.vertical, 2)
        .textSelection(.enabled)
        .accessibilityElement(children: .combine)
    }

    private var detail: String {
        var parts = ["\(totals.calls.formatted()) call\(totals.calls == 1 ? "" : "s")",
                     "\(UsageWords.tokens(totals.tokens)) tokens",
                     "\(UsageDashboard.percent(totals.cacheHitPercent)) cached"]
        if let avg = totals.averageSeconds { parts.append("avg \(UsageDashboard.seconds(avg))") }
        parts.append(UsageWords.cost(usd: totals.usd, priced: totals.pricedCalls, plan: totals.planCalls,
                                     unpriced: totals.unpricedCalls, equivalent: totals.apiEquivalentUsd,
                                     equivalentCalls: totals.apiEquivalentCalls))
        return parts.joined(separator: " · ")
    }
}
