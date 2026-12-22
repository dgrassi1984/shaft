import SHAFTKit
import SwiftUI

/// A scheduled routine (job): what it does, how often, and how its runs went.
/// Kept as a separate view so branches adding row actions (such as a Group submenu) merge cleanly.
struct JobRow: View {
    let job: InstanceCommitments.Job
    let instance: String?
    let expanded: Bool
    @ScaledMetric(relativeTo: .body) private var iconWidth = Design.Space.s24

    private var tint: Color {
        switch job.state {
        case "failing": Color.danger
        case "off": Color.textSecondary
        default: Color.brand
        }
    }

    private var symbol: String {
        switch job.state {
        case "failing": "exclamationmark.arrow.triangle.2.circlepath"
        case "off": "pause.circle"
        default: "arrow.triangle.2.circlepath"
        }
    }

    private var when: String {
        var parts = [CommitmentsPage.frequency(minutes: job.everyMinutes)]
        switch job.state {
        case "running": parts.append(String(localized: "running now"))
        case "off": parts.append(String(localized: "switched off"))
        case "not run yet": parts.append(String(localized: "not run yet"))
        case "resuming":
            if let last = job.lastRun { parts.append(String(localized: "last \(Stamp.short(last))")) }
            parts.append(String(localized: "resumes at the next check"))
        default:
            if let last = job.lastRun { parts.append(String(localized: "last \(Stamp.short(last))")) }
            if let next = job.nextRun { parts.append(String(localized: "next \(Stamp.short(next))")) }
        }
        if let group = job.group { parts.append(group.name) }
        return parts.joined(separator: " · ")
    }

    private var trouble: String? {
        guard job.fails > 0 else { return nil }
        var text = job.fails == 1
            ? String(localized: "failed last time")
            : String(localized: "failed \(job.fails) times in a row")
        if job.nowEveryMinutes != job.everyMinutes {
            text += " · " + String(localized: "now \(CommitmentsPage.frequency(minutes: job.nowEveryMinutes))")
        }
        return text
    }

    var body: some View {
        HStack(alignment: .top, spacing: Design.Space.s8) {
            Image(systemName: symbol)
                .foregroundStyle(tint)
                .frame(width: iconWidth)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                HStack(spacing: Design.Space.s8) {
                    Text(job.plugin).font(.subheadline.weight(.semibold)).foregroundStyle(Color.textPrimary).lineLimit(1)
                    if job.state == "running" { ProgressView().controlSize(.mini) }
                    if let instance {
                        Text(instance).font(Design.Text.metadata).foregroundStyle(Color.textSecondary).lineLimit(1)
                    }
                }
                if !job.description.isEmpty {
                    Text(job.description)
                        .font(.footnote)
                        .foregroundStyle(Color.textSecondary)
                        .lineLimit(expanded ? nil : 2)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Text(when).font(Design.Text.metadata).foregroundStyle(Color.textSecondary)
                if let trouble {
                    Text(trouble).font(Design.Text.metadata).foregroundStyle(Color.danger)
                }
                if expanded { details }
            }
            Spacer(minLength: 0)
        }
        .frame(minHeight: 44)
        .contentShape(Rectangle())
        .padding(.vertical, Design.Space.s4)
        .accessibilityElement(children: .combine)
    }

    @ViewBuilder
    private var details: some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            if job.recent.runs > 0 {
                detail(job.recent.failed == 0
                       ? String(localized: "Last \(job.recent.runs) runs all succeeded")
                       : String(localized: "\(job.recent.failed) of the last \(job.recent.runs) runs failed"))
            }
            if let ok = job.lastOk, job.fails > 0 { detail(String(localized: "Last success \(Stamp.short(ok))")) }
            if job.canWake { detail(String(localized: "Can wake the instance when it finds something")) }
            if job.long { detail(String(localized: "Long job: may run up to the long limit and resume")) }
            if !job.publishes.isEmpty {
                detail(String(localized: "Updates \(job.publishes.joined(separator: ", "))"))
            }
            if let error = job.lastError, !error.isEmpty {
                Text(error)
                    .font(.caption.monospaced())
                    .foregroundStyle(Color.danger)
                    .lineLimit(8)
                    .textSelection(.enabled)
            }
            if !job.runs.isEmpty {
                Text("Recent runs").font(Design.Text.metadata.weight(.semibold)).foregroundStyle(Color.textSecondary)
                    .padding(.top, Design.Space.s4)
                ForEach(Array(job.runs.enumerated()), id: \.offset) { _, run in
                    Text(runLine(run))
                        .font(Design.Text.metadata)
                        .foregroundStyle(run.outcome == "failed" ? Color.danger : Color.textSecondary)
                        .lineLimit(2)
                }
            }
        }
        .padding(.top, Design.Space.s4)
    }

    private func detail(_ text: String) -> some View {
        Text(text).font(Design.Text.metadata).foregroundStyle(Color.textSecondary)
    }

    private func runLine(_ run: InstanceCommitments.Job.Run) -> String {
        var parts = [run.at.map { Stamp.short($0) } ?? "—", run.outcome]
        if let seconds = run.seconds { parts.append(String(format: "%.1f s", seconds)) }
        if run.delivered { parts.append(String(localized: "sent a message")) }
        if run.woke { parts.append(String(localized: "asked to wake it")) }
        if !run.published.isEmpty { parts.append(String(localized: "updated \(run.published.joined(separator: ", "))")) }
        if let error = run.error, !error.isEmpty { parts.append(error) }
        return parts.joined(separator: " · ")
    }
}
