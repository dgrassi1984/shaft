import SHAFTKit
import SwiftUI

/// A Google Chat message the instance drafted, waiting for the operator: the text can be edited here, and Send sends what
/// the field shows. Edits live in the chat's store, so they survive the row scrolling away.
struct DraftCard: View {
    let draft: MessageDraft
    let file: String
    let choices: Choices
    @Environment(ChatScreenModel.self) private var screen
    @State private var dictation = FieldDictation()
    @State private var finishing = false
    @FocusState private var focused: Bool

    private var pending: QuestionAnswers.Pending? { screen.chat.questionAnswers.pending[file] }
    private var sending: Bool { finishing || pending?.sending == true }

    private var text: Binding<String> {
        Binding(get: { screen.chat.questionAnswers.edits[file] ?? draft.text },
                set: { screen.chat.questionAnswers.edits[file] = $0 })
    }

    private var canSend: Bool {
        !sending && (dictation.hasPendingAudio || QuestionAnswers.validDraft(text: text.wrappedValue, max: draft.max))
    }

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            Text("Google Chat message to \(draft.label)")
                .font(.body).foregroundStyle(Color.textPrimary)
            if let signature = draft.signature {
                Text(signature)
                    .font(.callout).foregroundStyle(Color.textSecondary)
                    .accessibilityLabel("Added automatically: \(signature)")
            }
            HStack(alignment: .bottom, spacing: Design.Space.s4) {
                DraftTextField(text: text, focused: $focused, label: "Message text")
                DictateButton(dictation, text: text, instance: screen.instance)
            }
            .padding(Design.Space.s8)
            .background(Color.canvas, in: RoundedRectangle(cornerRadius: Design.Radius.card))
            .disabled(sending)

            let excess = text.wrappedValue.unicodeScalars.count - draft.max
            if excess > 0 {
                Text("\(excess) characters over the limit.")
                    .font(.footnote).foregroundStyle(Color.textSecondary)
            }
            if sending, let pending {
                Label("Sending…", systemImage: "arrow.up.circle")
                    .font(Design.Text.metadata).foregroundStyle(Color.textSecondary)
                    .accessibilityIdentifier("answer-sending-\(pending.request.mid)")
            } else {
                if let error = pending?.error {
                    Text(error.message).font(.callout).foregroundStyle(Color.textSecondary)
                }
                HStack(spacing: Design.Space.s12) {
                    Button(choices.options[0].label) { submit(send: true) }
                        .buttonStyle(CompactAccentButton())
                        .disabled(!canSend)
                    Button { submit(send: false) } label: {
                        Text(choices.options[1].label)
                            .font(Design.Text.pill)
                            .foregroundStyle(Color.textSecondary)
                            .quietHitArea()
                    }
                    .buttonStyle(.plain)
                }
            }
        }
        .background {
            // ⌘↩, on the Mac and with a keyboard on iPad. Enabled while editing even when the visible button is not:
            // a disabled one lets the key through to Chat → Send, which would send the chat's own draft.
            Button("") { if canSend { submit(send: true) } }
                .keyboardShortcut(focused ? KeyboardShortcut(.return, modifiers: .command) : nil)
                .opacity(0)
                .frame(width: 0, height: 0)
                .accessibilityHidden(true)
        }
    }

    private func submit(send: Bool) {
        guard !sending, pending?.answer == nil else { return }
        dictation.hold(text)
        finishing = true
        Task {
            defer { finishing = false }
            guard await dictation.finishForSend(timeout: .seconds(4)) else { return }
            let current = text.wrappedValue
            guard !send || QuestionAnswers.validDraft(text: current, max: draft.max) else { return }
            await screen.chat.answerQuestion(file: file, picked: [send ? 0 : 1], other: nil,
                                             text: send ? current : nil, isDraft: true)
        }
    }
}

/// As tall as its text: Send is under it, so nothing of what it sends is scrolled out of sight inside the field.
struct DraftTextField: View {
    @Binding var text: String
    let focused: FocusState<Bool>.Binding
    let label: String

    var body: some View {
        #if os(macOS)
        // Return ends editing in a Mac TextField. Size a TextEditor with the same text.
        Text(verbatim: text + "\n")
            .font(.body)
            .lineLimit(3...)
            .fixedSize(horizontal: false, vertical: true)
            .padding(Design.Space.s4)
            .hidden()
            .frame(maxWidth: .infinity, alignment: .topLeading)
            .overlay {
                TextEditor(text: $text)
                    .font(.body)
                    .foregroundStyle(Color.textPrimary)
                    .scrollContentBackground(.hidden)
                    .focused(focused)
                    .accessibilityLabel(label)
            }
        #else
        TextField(label, text: $text, axis: .vertical)
            .textFieldStyle(.plain)
            .font(.body)
            .foregroundStyle(Color.textPrimary)
            .lineLimit(3...)
            .focused(focused)
            .accessibilityLabel(label)
        #endif
    }
}
