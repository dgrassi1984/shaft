import SHAFTKit
import SwiftUI

struct DocEditCard: View {
    let edit: DocEdit
    let file: String?
    let choices: Choices?
    let open: Bool
    @Environment(ChatScreenModel.self) private var screen

    private var pending: QuestionAnswers.Pending? {
        file.flatMap { screen.chat.questionAnswers.pending[$0] }
    }

    /// What the server says to a second press, until the feed brings how the first one ended.
    private var answeredElsewhere: String? {
        pending?.answer == nil ? nil : pending?.error?.message
    }

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            Link(destination: edit.url) {
                Text(verbatim: edit.title)
                    .font(.headline)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .foregroundStyle(Color.brand)
            .accessibilityHint("Opens this Google Doc")
            Text("Google account: \(edit.account)")
                .font(Design.Text.metadata).foregroundStyle(Color.textSecondary)
            if !edit.note.isEmpty {
                Text(verbatim: edit.note)
                    .font(.callout).foregroundStyle(Color.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            ForEach(edit.changes.indices, id: \.self) { index in
                paragraph(edit.changes[index])
            }
            if let said = edit.said ?? pending?.said ?? answeredElsewhere {
                Text(verbatim: said)
                    .font(.callout).foregroundStyle(Color.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            } else if open, edit.state == "pending", pending?.answer == nil,
                      let file, let choices, choices.options.count == 2 {
                actions(file: file, choices: choices)
            }
        }
    }

    private func paragraph(_ change: DocEdit.Change) -> some View {
        let runs = WordDiff.runs(before: change.before, after: change.after)
        var diff = AttributedString()
        for (index, run) in runs.enumerated() {
            if index > 0, runs[index - 1].kind == .removed, run.kind == .added {
                if runs.count == 2 {
                    diff += AttributedString("\n")
                } else if runs[index - 1].text.last?.isWhitespace == false, run.text.first?.isWhitespace == false {
                    diff += AttributedString("\u{2009}")
                }
            }
            // A line break that comes or goes shows as ¶: alone, it would look like nothing changed.
            var text = AttributedString(run.kind == .same ? run.text
                                        : run.text.replacingOccurrences(of: "\n", with: "¶\n"))
            switch run.kind {
            case .same: break
            case .removed:
                text.foregroundColor = .danger
                text.strikethroughStyle = .single
            case .added:
                text.foregroundColor = .codeString
                text.underlineStyle = .single
            }
            diff += text
        }
        let revised = change.after.isEmpty ? String(localized: "Paragraph removed.") : change.after
        return VStack(alignment: .leading, spacing: Design.Space.s4) {
            if !change.tab.isEmpty {
                Text(verbatim: change.tab)
                    .font(Design.Text.pill).foregroundStyle(Color.textSecondary)
                    .accessibilityLabel("Tab: \(change.tab)")
            }
            Text(diff)
                .font(.body).foregroundStyle(Color.textPrimary)
                .fixedSize(horizontal: false, vertical: true)
                .textSelection(.enabled)
                .accessibilityLabel("Before: \(change.before)\nAfter: \(revised)")
        }
        .padding(Design.Space.s8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.canvas, in: RoundedRectangle(cornerRadius: Design.Radius.card))
    }

    @ViewBuilder
    private func actions(file: String, choices: Choices) -> some View {
        if let pending, pending.sending {
            Label(pending.request.picked == [0] ? "Applying…" : "Answering…", systemImage: "arrow.up.circle")
                .font(Design.Text.metadata).foregroundStyle(Color.textSecondary)
                .accessibilityIdentifier("answer-sending-\(pending.request.mid)")
        } else {
            if let error = pending?.error {
                Text(error.message).font(.callout).foregroundStyle(Color.textSecondary)
                if case .server(_, let refusal) = error, let fix = refusal.fix {
                    GoogleFixRow(fix: fix)
                }
            }
            FlowLayout(spacing: Design.Space.s12) {
                Button(choices.options[0].label) { submit(file: file, choice: 0) }
                    .buttonStyle(CompactAccentButton())
                Button { submit(file: file, choice: 1) } label: {
                    Text(choices.options[1].label)
                        .font(Design.Text.pill).foregroundStyle(Color.textSecondary)
                        .quietHitArea()
                }
                .buttonStyle(.plain)
            }
        }
    }

    private func submit(file: String, choice: Int) {
        Task {
            if pending?.request.picked == [choice] {
                await screen.chat.retryQuestion(file: file)
            } else {
                await screen.chat.answerQuestion(file: file, picked: [choice], other: nil, isDraft: true)
            }
        }
    }
}
