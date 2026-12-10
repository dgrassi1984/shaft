import SHAFTKit
import SwiftUI

/// One finished cycle: what it set out to do, what happened, how it went and what comes next, then every recorded
/// field under Details.
struct CycleDetailView: View {
    let id: String
    @Binding var target: RatingTarget?
    @Environment(CyclesStore.self) private var cycles

    var body: some View {
        List {
            if let detail = cycles.open, detail.id == id {
                if detail.kind == "cycle" { summary(detail) } else { other(detail) }
                Section { DisclosureGroup("Details") { details(detail) } }
            } else if cycles.detailLoading {
                ProgressView()
            } else if let error = cycles.detailError {
                Text(error.message).foregroundStyle(Color.danger)
                Button("Retry") { Task { await cycles.load(id) } }
            } else { ProgressView() }
        }
        .listStyle(.plain)
        .scrollContentBackground(.hidden)
        .background(Color.elevated)
        .navigationTitle("Cycle")
        #if os(iOS)
        .navigationBarTitleDisplayMode(.inline)
        #endif
        .task(id: id) { await cycles.load(id) }
    }

    /// The part a reader needs: no line is shown for a value that was not recorded.
    @ViewBuilder
    private func summary(_ detail: CycleDetail) -> some View {
        let judge = detail.result?.judge
        let readable = detail.result?.judgeError.isEmpty ?? true
        let outcome = CycleOutcome(kind: detail.kind, claim: detail.result?.claim,
                                   verdict: readable ? judge?.verdict : nil)
        Section {
            VStack(alignment: .leading, spacing: Design.Space.s8) {
                Text(detail.planned?.goal ?? "No goal recorded").font(.headline)
                HStack(spacing: Design.Space.s8) {
                    if readable { CycleOutcomeMark(outcome: outcome) }
                    Text(meta(detail)).font(Design.Text.metadata).foregroundStyle(Color.textSecondary)
                }
                if detail.rateable == true {
                    CycleRatingControls(ts: id, rating: detail.rating, target: $target)
                }
            }
            if let error = detail.result?.judgeError, !error.isEmpty {
                Text("verdicts could not be read: \(error)").foregroundStyle(Color.danger)
            }
        }
        if let happened = present(detail.did.whatHappened) {
            Section("What happened") { Text(happened) }
        }
        if readable, let judge, present(judge.reasoning) != nil || present(judge.firstError) != nil {
            Section("Why, says the judge") {
                if let reasoning = present(judge.reasoning) { Text(reasoning) }
                if let first = present(judge.firstError), first != present(judge.reasoning) {
                    CycleLine(label: "First error", value: first)
                }
            }
        }
        if let action = present(detail.left?.nextAction?.action) {
            Section("Then") { Text(action) }
        }
    }

    @ViewBuilder
    private func other(_ detail: CycleDetail) -> some View {
        Section {
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                Text(detail.kind.capitalizedFirst).font(.headline)
                if let at = detail.at { Text(Stamp.full(at)).font(Design.Text.metadata).foregroundStyle(Color.textSecondary) }
                if detail.rateable == true {
                    CycleRatingControls(ts: id, rating: detail.rating, target: $target)
                }
            }
            if let content = detail.content { MarkdownText(source: content) } else { Text("nothing recorded") }
        }
    }

    private func meta(_ detail: CycleDetail) -> String {
        var parts = [detail.at.map { Stamp.full($0) } ?? "time unknown"]
        if detail.planned?.origin == "operator" { parts.append("you asked") }
        if let via = present(detail.did.deliveredVia), via != "none" { parts.append("sent to you via \(via.replacingOccurrences(of: "_", with: " "))") }
        return parts.joined(separator: " · ")
    }

    private func present(_ value: String?) -> String? {
        guard let value, !value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return nil }
        return value
    }

    /// Every recorded field, as before the redesign, for when the summary is not enough.
    @ViewBuilder
    private func details(_ detail: CycleDetail) -> some View {
        if detail.kind == "cycle" {
            Text("Planned").font(.headline)
            if let planned = detail.planned {
                CycleLine(label: "Success criterion", value: planned.successCriterion)
                CycleLine(label: "Origin", value: planned.origin)
                CycleLine(label: "Origin reference", value: planned.originRef)
                CycleLine(label: "Confidence", value: planned.confidence.map {
                    String($0).replacingOccurrences(of: #"\.0$"#, with: "", options: .regularExpression)
                })
                DisclosureGroup("Predictions") { CycleLines(values: planned.predictions) }
                if !planned.attention.isEmpty {
                    DisclosureGroup("Attention") { CycleLines(values: planned.attention) }
                }
            } else { Text("nothing recorded") }
        }
        Text("Run").font(.headline)
        CycleLine(label: "Duration", value: detail.did.durationS.map { "\($0) s" })
        CycleLine(label: "Cost", value: detail.did.usd.map { String(format: "$%.4f", $0) })
        Text("Tool calls: \(detail.did.toolCalls)")
        CycleLine(label: "Ended by", value: detail.did.endedBy)
        if detail.kind == "cycle" {
            CycleLine(label: "Wrapped up", value: detail.did.wrappedUp)
            CycleLine(label: "Delivered via", value: detail.did.deliveredVia)
            Text("Result").font(.headline)
            Text(detail.result?.claim.map { "It claimed: \($0)" } ?? "It recorded no finish")
            if let result = detail.result {
                if let judge = result.judge { judgment(judge, label: "Judge") }
                else if result.judgeError.isEmpty { Text("Not judged") }
                if let second = result.second { judgment(second, label: "Second judge") }
                DisclosureGroup("Surprises") { CycleLines(values: result.surprises) }
                DisclosureGroup("Doubts") { CycleLines(values: result.doubts) }
            }
            Text("Left").font(.headline)
            DisclosureGroup("Unfinished") { CycleLines(values: detail.left?.unfinished ?? []) }
            if let revise = detail.left?.nextAction?.reviseIf { CycleLine(label: "Revise if", value: revise) }
            CycleLine(label: "The next cycle's goal", value: detail.left?.nextGoal ?? "no later cycle yet")
        }
    }

    @ViewBuilder
    private func judgment(_ judge: CycleDetail.Judgment, label: String) -> some View {
        Text(label).font(.subheadline.weight(.semibold))
        if !judge.error.isEmpty { Text(judge.error).foregroundStyle(Color.danger) }
        CycleLine(label: "Verdict", value: judge.verdict ?? (judge.error.isEmpty ? "not judged" : nil))
        CycleLine(label: "Claim supported", value: judge.claimSupported.map { $0 ? "yes" : "no" })
        CycleLine(label: "First error", value: judge.firstError)
        CycleLine(label: "Reasoning", value: judge.reasoning)
        CycleLine(label: "Judge model", value: judge.model)
    }
}
