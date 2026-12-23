import SHAFTKit
import SwiftUI

/// An open promise: what, to whom, and when it is due.
/// Kept as a separate view so branches adding row actions (such as a Group submenu) merge cleanly.
struct PromiseRow: View {
    let promise: InstanceCommitments.Promise
    let instance: String?
    let expanded: Bool
    @ScaledMetric(relativeTo: .body) private var iconWidth = Design.Space.s24

    private var overdue: Bool { promise.status == "overdue" }

    private var due: String {
        let when = promise.due.map { due in
            let day = WorkNext(atRaw: due)
            if day.isDateOnly, let at = day.at { return at.formatted(.dateTime.day().month(.abbreviated)) }
            return SHAFTJSON.parseStamp(due).map { Stamp.short($0) } ?? due
        }
        // Only a promise made to the operator is "to you": one to another instance names it.
        let to = promise.isSelf ? String(localized: "to itself")
            : promise.madeTo == "operator" ? String(localized: "to you") : String(localized: "to \(promise.madeTo)")
        if overdue {
            return [String(localized: "overdue"), when.map { String(localized: "was due \($0)") }, to]
                .compactMap { $0 }.joined(separator: " · ")
        }
        return [when.map { String(localized: "due \($0)") } ?? String(localized: "no due time"), to]
            .joined(separator: " · ")
    }

    var body: some View {
        HStack(alignment: .top, spacing: Design.Space.s8) {
            Image(systemName: overdue ? "exclamationmark.circle" : "checkmark.circle")
                .foregroundStyle(overdue ? Color.danger : Color.brand)
                .frame(width: iconWidth)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                Text(promise.promise)
                    .font(.subheadline)
                    .foregroundStyle(Color.textPrimary)
                    .lineLimit(expanded ? nil : 3)
                    .fixedSize(horizontal: false, vertical: true)
                HStack(spacing: Design.Space.s8) {
                    Text(due).foregroundStyle(overdue ? Color.danger : Color.textSecondary)
                    if let instance { Text(instance).foregroundStyle(Color.textSecondary) }
                    if let group = promise.group { Text(group.name).foregroundStyle(Color.textSecondary) }
                }
                .font(Design.Text.metadata)
                if expanded {
                    if !promise.criterion.isEmpty {
                        Text("Kept when: \(promise.criterion)")
                            .font(Design.Text.metadata)
                            .foregroundStyle(Color.textSecondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    if !promise.id.isEmpty {
                        Text(promise.id).font(.caption2.monospaced()).foregroundStyle(Color.textSecondary)
                            .textSelection(.enabled)
                    }
                }
            }
            Spacer(minLength: 0)
        }
        .frame(minHeight: 44)
        .contentShape(Rectangle())
        .padding(.vertical, Design.Space.s4)
        .accessibilityElement(children: .combine)
    }
}
