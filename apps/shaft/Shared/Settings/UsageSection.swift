import SHAFTKit
import SwiftUI

/// The Model pane's Usage section: what the instance's model consumed (today, 7 and 30 days) and what its provider
/// says is left (`GET /app/v1/usage/<n>`). Read when the pane opens; left out against a server without the route.
struct UsageSection: View {
    let store: InstanceSettingsStore

    var body: some View {
        Group {
            if store.usageMissing {
                EmptyView()
            } else if let usage = store.usage {
                if let allowances = usage.allowances {
                    ForEach(allowances.indices, id: \.self) { index in
                        allowance(allowances[index])
                    }
                } else if let own = usage.allowance {
                    allowance(own)
                }
                periods(usage)
            } else {
                Section("Usage") {
                    if let error = store.usageError {
                        Text(error).font(.footnote).foregroundStyle(Color.warning)
                    } else {
                        ProgressView().frame(maxWidth: .infinity)
                    }
                }
                .listRowBackground(Color.elevated)
            }
        }
        .task(id: [store.instance, store.settings?.model.value ?? ""]) { await store.loadUsage() }
    }

    private func allowance(_ a: InstanceUsage.Allowance) -> some View {
        Section {
            if let error = a.error {
                Text(error).font(.footnote).foregroundStyle(Color.warning)
            } else if a.kind == "credit" {
                credit(a)
            } else if let windows = a.windows, !windows.isEmpty {
                ForEach(windows) { window in WindowRow(window: window) }
            } else if let note = a.note {
                Text(note).font(.footnote).foregroundStyle(Color.textSecondary)
            }
        } header: {
            let title = Text(a.kind == "credit" ? "\(a.provider) key" : "\(a.provider) plan")
            if a.inUse == false {
                Text("\(title) · not in use")
            } else {
                title
            }
        } footer: {
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                if a.kind == "plan", let asOf = a.asOf {
                    Text("As the plan last reported, \(Date(timeIntervalSince1970: asOf).formatted(.relative(presentation: .named))).")
                } else if a.kind == "credit" {
                    Text("The key is shared by every instance that uses it.")
                }
                if a.kind == "plan", a.inUse == false {
                    Text("Shared with every instance on this plan and your own use of it.")
                }
            }
            .foregroundStyle(Color.textSecondary)
        }
        .listRowBackground(Color.elevated)
    }

    @ViewBuilder
    private func credit(_ a: InstanceUsage.Allowance) -> some View {
        if let limit = a.limitUsd {
            let left = a.remainingUsd ?? 0
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                LabeledContent("Left", value: String(format: "$%.2f of $%.2f", left, limit))
                ProgressView(value: limit > 0 ? min(max((limit - left) / limit, 0), 1) : 0)
                    .tint(left / max(limit, 0.01) < 0.1 ? Color.warning : Color.accentColor)
                if let reset = a.limitReset {
                    Text("Resets \(reset)").font(.footnote).foregroundStyle(Color.textSecondary)
                }
            }
        } else {
            LabeledContent("Limit", value: "None on this key")
        }
        if let today = a.usedTodayUsd {
            LabeledContent("Spent today", value: String(format: "$%.2f", today))
        }
        if let month = a.usedMonthUsd {
            LabeledContent("This month", value: String(format: "$%.2f", month))
        }
    }

    @ViewBuilder
    private func periods(_ usage: InstanceUsage) -> some View {
        Section {
            ForEach(usage.periods) { period in PeriodRow(period: period) }
            if usage.unreadableRows > 0 {
                Text("\(usage.unreadableRows) ledger lines could not be read and are not counted.")
                    .font(.footnote).foregroundStyle(Color.warning)
            }
        } header: {
            Text("Usage")
        } footer: {
            Text(usage.allowance == nil
                 ? "This instance's own calls to its model. Its provider reports no allowance to SHAFT."
                 : "This instance's own calls to its model. A plan bills nothing per call.")
                .foregroundStyle(Color.textSecondary)
        }
        .listRowBackground(Color.elevated)
    }
}

private struct WindowRow: View {
    let window: InstanceUsage.Window

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            LabeledContent(window.name.prefix(1).uppercased() + window.name.dropFirst(),
                           value: "\(Int(window.usedPercent.rounded()))% used")
            ProgressView(value: min(max(window.usedPercent / 100, 0), 1))
                .tint(window.expired ? Color.textSecondary : window.usedPercent >= 80 ? Color.warning : Color.accentColor)
            if let resets = window.resets {
                Text(window.expired
                     ? "Reset \(resets.formatted(date: .abbreviated, time: .shortened)); no report since."
                     : "Resets \(resets.formatted(date: .abbreviated, time: .shortened)).")
                    .font(.footnote).foregroundStyle(Color.textSecondary)
            }
        }
        .accessibilityElement(children: .combine)
    }
}

private struct PeriodRow: View {
    let period: InstanceUsage.Period

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            LabeledContent(title, value: "\(period.calls.formatted()) call\(period.calls == 1 ? "" : "s")")
            Text(period.traffic).font(.footnote).foregroundStyle(Color.textSecondary)
            Text(period.cost).font(.footnote).foregroundStyle(Color.textSecondary)
            if period.errors > 0 {
                Text("\(period.errors.formatted()) failed").font(.footnote).foregroundStyle(Color.warning)
            }
            ForEach(period.models ?? []) { m in
                Text("\(m.model): \(m.calls.formatted()) call\(m.calls == 1 ? "" : "s"), \(m.traffic), \(m.cost)")
                    .font(.caption).foregroundStyle(Color.textSecondary)
            }
        }
        .textSelection(.enabled)
    }

    private var title: String {
        switch period.label {
        case "today": String(localized: "Today")
        case "7 days": String(localized: "Last 7 days")
        case "30 days": String(localized: "Last 30 days")
        default: period.label
        }
    }
}
