import SHAFTKit
import SwiftUI

struct MailDraftCard: View {
    let draft: MailDraft
    let file: String
    let choices: Choices
    @Environment(ChatScreenModel.self) private var screen
    @Environment(\.scenePhase) private var scenePhase
    @State private var dictation = FieldDictation()
    @State private var finishing = false
    @State private var showsCcBcc = false
    @ScaledMetric(relativeTo: .callout) private var labelWidth = 60
    @FocusState private var focused: Bool
    @FocusState private var headerFocus: Header?

    private enum Header: Hashable { case to, cc, bcc, subject }

    private var pending: QuestionAnswers.Pending? { screen.chat.questionAnswers.pending[file] }
    private var sending: Bool { finishing || pending?.sending == true }
    private var edit: MailEdit { screen.chat.questionAnswers.mailEdits[file] ?? MailEdit(from: draft) }
    private var conflict: Bool {
        QuestionAnswers.mailConflict(screen.chat.questionAnswers.mailEdits[file], draft: draft) == .conflict
    }
    private var canCheck: Bool { scenePhase == .active && screen.chat.confirmed }
    private var canSend: Bool {
        !sending && !conflict && QuestionAnswers.validMail(edit, max: draft.max)
    }

    private func binding(_ key: WritableKeyPath<MailEdit, String>) -> Binding<String> {
        Binding(get: { edit[keyPath: key] }, set: {
            if key == \.cc || key == \.bcc { showsCcBcc = true }    // emptied, the field stays under the cursor
            var changed = edit
            changed[keyPath: key] = $0
            var rebased = changed
            rebased.version = draft.version
            screen.chat.questionAnswers.mailEdits[file] = rebased == MailEdit(from: draft) ? nil : changed
        })
    }

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            Text("Email from \(draft.from)")
                .font(.body).foregroundStyle(Color.textPrimary)
            VStack(alignment: .leading, spacing: Design.Space.s8) {
                row("To", key: \.to, field: .to)
                if showsCcBcc || !edit.cc.isEmpty || !edit.bcc.isEmpty {
                    row("Cc", key: \.cc, field: .cc)
                    row("Bcc", key: \.bcc, field: .bcc)
                } else {
                    Button("Cc/Bcc") { showsCcBcc = true }
                        .buttonStyle(.plain)
                        .font(Design.Text.pill).foregroundStyle(Color.textSecondary)
                        .quietHitArea()
                }
                row("Subject", key: \.subject, field: .subject)
                Divider()
                HStack(alignment: .bottom, spacing: Design.Space.s4) {
                    DraftTextField(text: binding(\.text), focused: $focused, label: "Email text")
                    DictateButton(dictation, text: binding(\.text), instance: screen.instance)
                }
            }
            .padding(Design.Space.s8)
            .background(Color.canvas, in: RoundedRectangle(cornerRadius: Design.Radius.card))
            .disabled(sending)

            ForEach(Array(draft.attachments.enumerated()), id: \.offset) { _, attachment in
                Label("\(attachment.name) · \(DocsTree.size(attachment.size))", systemImage: "paperclip")
                    .font(.footnote).foregroundStyle(Color.textSecondary)
            }
            if draft.formatted {
                Text("This email has formatting made in Gmail. If you change its text here, it goes out as plain text.")
                    .font(.footnote).foregroundStyle(Color.textSecondary)
            }
            if let url = draft.url.flatMap(URL.init(string:)) {
                Link("Open in Gmail", destination: url)
                    .font(.callout).foregroundStyle(Color.brand)
            }
            let excess = edit.text.unicodeScalars.count - draft.max
            if excess > 0 {
                Text("\(excess) characters over the limit.")
                    .font(.footnote).foregroundStyle(Color.textSecondary)
            }
            if let error = screen.chat.mailCheckErrors[file] {
                Text("Could not check Gmail: \(error.message)")
                    .font(.footnote).foregroundStyle(Color.textSecondary)
            }
            if conflict {
                Text("This draft was changed in Gmail while you were editing.")
                    .font(.callout).foregroundStyle(Color.textSecondary)
                HStack(spacing: Design.Space.s12) {
                    Button("Use Gmail's version") { screen.chat.questionAnswers.useGmailVersion(file: file) }
                    Button("Keep mine") { screen.chat.questionAnswers.keepMine(file: file, draft: draft) }
                }
                .font(.callout)
                .disabled(sending)
            }
            if sending, let pending {
                Label("Sending…", systemImage: "arrow.up.circle")
                    .font(Design.Text.metadata).foregroundStyle(Color.textSecondary)
                    .accessibilityIdentifier("answer-sending-\(pending.request.mid)")
            } else {
                // With changes made here, the choice above says it.
                if let error = pending?.error, error.code != "changed" || screen.chat.questionAnswers.mailEdits[file] == nil {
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
                    .help(choices.options[1].detail ?? "")
                    .accessibilityHint(choices.options[1].detail ?? "")
                }
                .disabled(sending)
            }
        }
        .background {
            // Keep ⌘↩ in the card even when Send is disabled, as in DraftCard.
            Button("") { if canSend { submit(send: true) } }
                .keyboardShortcut(focused || headerFocus != nil ? KeyboardShortcut(.return, modifiers: .command) : nil)
                .opacity(0)
                .frame(width: 0, height: 0)
                .accessibilityHidden(true)
        }
        .onAppear { if canCheck { Task { await screen.chat.refreshMailDraft(file: file) } } }
        .onChange(of: canCheck) { _, active in
            if active { Task { await screen.chat.refreshMailDraft(file: file) } }
        }
    }

    private func row(_ label: String, key: WritableKeyPath<MailEdit, String>, field: Header) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: Design.Space.s8) {
            Text(label).font(.callout).foregroundStyle(Color.textSecondary)
                .frame(minWidth: labelWidth, alignment: .leading)
                .accessibilityHidden(true)
            TextField("", text: binding(key))         // no prompt: an empty Bcc read "Bcc Bcc"
                .textFieldStyle(.plain)
                .font(.body)
                .foregroundStyle(Color.textPrimary)
                .focused($headerFocus, equals: field)
                .accessibilityLabel(label)
                #if os(iOS)
                .textInputAutocapitalization(field == .subject ? .sentences : .never)
                .keyboardType(field == .subject ? .default : .emailAddress)
                #endif
        }
    }

    private func submit(send: Bool) {
        guard !sending, pending?.answer == nil, !send || canSend else { return }
        finishing = true
        focused = false          // else the keyboard returns when the fields are enabled again, under the next tap
        headerFocus = nil
        Task {
            defer { finishing = false }
            guard await dictation.finishForSend(timeout: .seconds(4)) else { return }
            let current = edit
            guard !send || (!conflict && QuestionAnswers.validMail(current, max: draft.max)) else { return }
            await screen.chat.answerQuestion(file: file, picked: [send ? 0 : 1], other: nil,
                                             mail: send ? current : nil, isDraft: true)
        }
    }
}

struct MailDraftStatus: View {
    let draft: MailDraft
    /// The option just answered, until the feed brings the draft's new state.
    let picked: Int?

    private var status: String {
        switch draft.state {
        case "sent":
            let label = draft.how == "gmail" ? "Sent from Gmail" : "Sent"
            // The server records the local time of the send.
            let time = draft.sent.map { String($0.dropFirst(11).prefix(5)) } ?? ""
            return time.isEmpty ? label : "\(label) \(time)"
        case "gone": return "No longer in Gmail's Drafts"
        case "replaced": return "Replaced by a newer draft"
        case "discarded": return "Not sent: it is in Gmail's Drafts"
        default:
            switch picked {
            case 0: return "Sent"
            case 1: return "Not sent: it is in Gmail's Drafts"
            default: return "No longer waiting for an answer."
            }
        }
    }

    var body: some View {
        Text(status).font(.callout).foregroundStyle(Color.textSecondary)
        if let url = draft.url.flatMap(URL.init(string:)) {
            Link("Open in Gmail", destination: url).font(.callout).foregroundStyle(Color.brand)
        }
    }
}
