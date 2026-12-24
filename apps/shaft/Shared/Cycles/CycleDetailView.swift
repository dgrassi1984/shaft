import SHAFTKit
import SwiftUI

/// One finished cycle: what it set out to do, what happened, how it went and what comes next, then every recorded
/// field under Details.
struct CycleDetailView: View {
    let id: String
    @Binding var target: RatingTarget?
    @Binding var selecting: ChatScreenModel.Selecting?
    @Environment(CyclesStore.self) private var cycles
    #if os(macOS)
    @Environment(\.dismiss) private var dismiss
    @State private var pageWidth: CGFloat = 0
    #endif

    private var detail: CycleDetail? { cycles.open.flatMap { $0.id == id ? $0 : nil } }

    var body: some View {
        List {
            if let detail {
                if let error = cycles.detailError {
                    Text(error.message).foregroundStyle(Color.danger)
                    Button("Retry") { Task { await cycles.load(id) } }.textSelection(.disabled)
                }
                if detail.kind == "cycle" { summary(detail) } else { other(detail) }
                Section {
                    UXDisclosure { details(detail) } label: { Text("Details").textSelection(.disabled) }
                }
            } else if cycles.detailLoading {
                ProgressView()
            } else if let error = cycles.detailError {
                Text(error.message).foregroundStyle(Color.danger)
                Button("Retry") { Task { await cycles.load(id) } }
                    .textSelection(.disabled)
            } else { ProgressView() }
        }
        .listStyle(.plain)
        .scrollContentBackground(.hidden)
        .background(Color.elevated)
        .textSelection(.enabled)
        .environment(\.quoteSource, detail.map { "From your \(CycleWords.episode($0))" } ?? "")
        .safeAreaInset(edge: .bottom, spacing: 0) {
            if let detail { CycleFeedbackField(page: id, quote: CycleWords.feedbackQuote(detail)) }
        }
        .uxScreen("cycle.detail")
        .navigationTitle("Cycle")
        #if os(macOS)
        .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { pageWidth = $0 }
        .inspectorPage()
        #else
        .navigationBarTitleDisplayMode(.inline)
        #endif
        .toolbar {
            #if os(macOS)
            InspectorHeader(title: "Cycle", width: pageWidth, buttons: detail == nil ? 0 : 1, menus: 0,
                            symbol: "chevron.left", label: "Back", action: { dismiss() }) { selectText }
            #else
            ToolbarItem(placement: .primaryAction) { selectText }
            #endif
        }
        .task(id: id) { await cycles.load(id) }
    }

    @ViewBuilder
    private var selectText: some View {
        if let detail {
            Button {
                selecting = .init(text: CycleWords.readable(detail), source: "From your \(CycleWords.episode(detail))")
            } label: {
                Label("Select text", systemImage: "selection.pin.in.out")
            }
            .help("Select text")
        }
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
                        .textSelection(.disabled)
                }
            }
            if let error = detail.result?.judgeError, !error.isEmpty {
                Text("verdicts could not be read: \(error)").foregroundStyle(Color.danger)
            }
        }
        if let happened = present(detail.did.whatHappened) {
            Section("What happened") { MessageMarkdown(source: happened) }
        }
        if readable, let judge, present(judge.reasoning) != nil || present(judge.firstError) != nil {
            Section("Why, says the judge") {
                if let reasoning = present(judge.reasoning) { MessageMarkdown(source: reasoning) }
                if let first = present(judge.firstError), first != present(judge.reasoning) {
                    CycleLine(label: "First error", value: first)
                }
            }
        }
        if let action = present(detail.left?.nextAction?.action) {
            Section("Then") { MessageMarkdown(source: action) }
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
                        .textSelection(.disabled)
                }
            }
            if let content = detail.content { MessageMarkdown(source: content) } else { Text("nothing recorded") }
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
                UXDisclosure { CycleLines(values: planned.predictions) } label: {
                    Text("Predictions").textSelection(.disabled)
                }
                if !planned.attention.isEmpty {
                    UXDisclosure { CycleLines(values: planned.attention) } label: {
                        Text("Attention").textSelection(.disabled)
                    }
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
                UXDisclosure { CycleLines(values: result.surprises) } label: {
                    Text("Surprises").textSelection(.disabled)
                }
                UXDisclosure { CycleLines(values: result.doubts) } label: {
                    Text("Doubts").textSelection(.disabled)
                }
            }
            Text("Left").font(.headline)
            UXDisclosure { CycleLines(values: detail.left?.unfinished ?? []) } label: {
                Text("Unfinished").textSelection(.disabled)
            }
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
