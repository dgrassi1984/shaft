import SHAFTKit
import SwiftUI

/// The structured part of a sent question, inside its existing Markdown card and Reply footer.
struct QuestionCard: View {
    let message: SentItem
    let choices: Choices
    @Environment(ChatScreenModel.self) private var screen
    @State private var picked: Set<Int> = []
    @State private var usesOther = false
    @State private var other = ""
    @State private var dictation = FieldDictation()
    @State private var finishing = false

    private var pending: QuestionAnswers.Pending? {
        message.file.flatMap { screen.chat.questionAnswers.pending[$0] }
    }

    private var otherText: String { usesOther ? other.trimmingCharacters(in: .whitespacesAndNewlines) : "" }

    private var canSend: Bool {
        !finishing && (dictation.hasPendingAudio ||
            QuestionAnswers.valid(picked: picked.sorted(), other: otherText, choices: choices))
    }

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            if let answer = message.answer ?? pending?.answer {
                Text("You answered: \(answer.summary(in: choices))")
                    .font(.callout).foregroundStyle(Color.textSecondary)
                if let text = answer.text {
                    Text("You edited it before sending:")
                        .font(.callout).foregroundStyle(Color.textSecondary)
                    Text(verbatim: text)
                        .font(.body)
                        .foregroundStyle(Color.textPrimary)
                        .textSelection(.enabled)
                }
                if let error = pending?.error {
                    Text(error.message).font(.footnote).foregroundStyle(Color.textSecondary)
                }
            } else if let pending {
                if pending.sending {
                    Label("Sending…", systemImage: "arrow.up.circle")
                        .font(Design.Text.metadata).foregroundStyle(Color.textSecondary)
                        .accessibilityIdentifier("answer-sending-\(pending.request.mid)")
                } else if let error = pending.error {
                    Text(error.message).font(.callout).foregroundStyle(Color.textSecondary)
                    Button("Retry") {
                        guard let file = message.file else { return }
                        Task { await screen.chat.retryQuestion(file: file) }
                    }
                    .buttonStyle(CompactAccentButton())
                }
            } else if message.open, message.file != nil {
                ForEach(choices.options.indices, id: \.self) { index in
                    option(choices.options[index].label, detail: choices.options[index].detail,
                           selected: picked.contains(index)) {
                        if picked.contains(index) {
                            picked.remove(index)
                        } else if choices.multiple {
                            picked.insert(index)
                        } else {
                            picked = [index]
                            usesOther = false
                        }
                    }
                }
                option("Other…", detail: nil, selected: usesOther) {
                    usesOther.toggle()
                    if usesOther && !choices.multiple { picked.removeAll() }
                }
                if usesOther {
                    HStack(alignment: .bottom, spacing: Design.Space.s4) {
                        ReplyField(placeholder: "Your answer", text: $other, send: submit)
                            .font(.body)
                            .frame(minHeight: DictateButton.compactSide)      // one line centred on 🎙
                            .accessibilityLabel("Other answer")
                        DictateButton(dictation, text: $other, instance: screen.instance)
                    }
                    .padding(Design.Space.s8)
                    .background(Color.canvas, in: RoundedRectangle(cornerRadius: Design.Radius.card))
                }
                Button("Send", action: submit)
                    .buttonStyle(CompactAccentButton())
                    .disabled(!canSend)
            } else {
                Text("No longer waiting for an answer.").font(.callout).foregroundStyle(Color.textSecondary)
            }
        }
        .disabled(finishing)
    }

    private func submit() {
        guard let file = message.file, canSend else { return }
        let textAtSend = dictation.phase == .idle ? otherText : nil
        if textAtSend == nil { dictation.hold($other) }
        finishing = true
        Task {
            defer { finishing = false }
            if textAtSend == nil, !(await dictation.finishForSend(timeout: .seconds(4))) { return }
            let answer = textAtSend ?? otherText
            guard QuestionAnswers.valid(picked: picked.sorted(), other: answer, choices: choices) else { return }
            await screen.chat.answerQuestion(file: file, picked: picked.sorted(),
                                             other: answer.isEmpty ? nil : answer)
        }
    }

    private func option(_ label: String, detail: String?, selected: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(alignment: .top, spacing: Design.Space.s8) {
                Image(systemName: choices.multiple ? (selected ? "checkmark.square.fill" : "square")
                                                  : (selected ? "largecircle.fill.circle" : "circle"))
                    .foregroundStyle(selected ? Color.brand : Color.textSecondary)
                VStack(alignment: .leading, spacing: Design.Space.s4) {
                    Text(label).foregroundStyle(Color.textPrimary)
                    if let detail { Text(detail).font(.callout).foregroundStyle(Color.textSecondary) }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .font(.body)
            .padding(.vertical, Design.Space.s4)
            .quietHitArea()
            .contentShape(.rect)
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(selected ? [.isSelected] : [])
        .accessibilityValue(selected ? "Selected" : "Not selected")
    }
}
