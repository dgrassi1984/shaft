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
    @State private var shownAddressErrors: Set<Header> = []
    @State private var invalidFocus: Header?
    @ScaledMetric(relativeTo: .callout) private var labelWidth = 60
    @FocusState private var focused: Bool
    @FocusState private var headerFocus: Header?

    private enum Header: CaseIterable, Hashable {
        case to, cc, bcc, subject

        var key: WritableKeyPath<MailEdit, String> {
            switch self {
            case .to: \.to
            case .cc: \.cc
            case .bcc: \.bcc
            case .subject: \.subject
            }
        }
    }

    private var pending: QuestionAnswers.Pending? { screen.chat.questionAnswers.pending[file] }
    private var sending: Bool { finishing || pending?.sending == true }
    private var edit: MailEdit { screen.chat.questionAnswers.mailEdits[file] ?? MailEdit(from: draft) }
    private var hasEdits: Bool { screen.chat.questionAnswers.mailEdits[file] != nil }
    private var conflict: Bool {
        QuestionAnswers.mailConflict(screen.chat.questionAnswers.mailEdits[file], draft: draft) == .conflict
    }
    private var canCheck: Bool { scenePhase == .active && screen.chat.confirmed }
    private var canSend: Bool {
        !sending && !conflict && QuestionAnswers.validMail(edit, max: draft.max)
    }
    private var addressErrors: [WritableKeyPath<MailEdit, String>: String] {
        QuestionAnswers.mailAddressErrors(edit, draft: draft)
    }
    private var excess: Int { edit.text.unicodeScalars.count - draft.max }
    private var failedSave: Bool {
        guard let pending, let error = pending.error else { return false }
        return pending.request.picked == [1] && pending.request.mail != nil && error.code != "changed"
    }
    /// Edits made in Gmail are told to the instance too, so a server that saves them says so before any edit here. Not
    /// under a failed save, whose error says what happened instead.
    private var explainsLeaving: Bool { !conflict && !failedSave && (hasEdits || draft.savesEdits) }
    private var leaveHint: String {
        guard explainsLeaving else { return choices.options[1].detail ?? "" }
        return draft.savesEdits
            ? String(localized: "Don't send saves your changes in Gmail's Drafts. Your instance is told what you changed, Bcc included, whether you send or not.")
            : String(localized: "Don't send leaves the original in Gmail's Drafts: this server is too old to save your changes.")
    }

    private func binding(_ key: WritableKeyPath<MailEdit, String>) -> Binding<String> {
        Binding(get: { edit[keyPath: key] }, set: {
            // Disabled after Send: what changes an address or the subject then is iOS's correction. Dictation still writes
            // the text, and undoes what iOS changes there.
            guard !finishing || key == \MailEdit.text else { return }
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
                row("To", field: .to)
                row("Cc", field: .cc)
                row("Bcc", field: .bcc)
                row("Subject", field: .subject)
                Divider()
                HStack(alignment: .bottom, spacing: Design.Space.s4) {
                    DraftTextField(text: binding(\.text), focused: $focused, label: "Email text")
                    DictateButton(dictation, text: binding(\.text), instance: screen.instance)
                }
            }
            .padding(Design.Space.s8)
            .background(Color.canvas, in: RoundedRectangle(cornerRadius: Design.Radius.card))
            .disabled(sending)

            MailDraftAttachments(attachments: draft.attachments)
            if draft.formatted {
                Text("This email has formatting made in Gmail. Changing its text here replaces that formatting with plain text.")
                    .font(.footnote).foregroundStyle(Color.textSecondary)
            }
            if let url = draft.url.flatMap(URL.init(string:)) {
                Link("Open in Gmail", destination: url)
                    .font(.callout).foregroundStyle(Color.brand)
            }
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
                    useGmailVersion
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
                // The conflict controls explain a changed draft when there are local edits.
                if let error = pending?.error, error.code != "changed" || !hasEdits {
                    Text(error.message).font(.callout).foregroundStyle(Color.textSecondary)
                }
                if !conflict && hasEdits && (failedSave || excess > 0 || !shownAddressErrors.isEmpty) {
                    useGmailVersion.font(.callout).disabled(sending)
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
                    .disabled(conflict)
                    .help(leaveHint)
                    .accessibilityHint(leaveHint)
                }
                .disabled(sending)
            }
            if explainsLeaving {
                Text(verbatim: leaveHint)
                    .font(.footnote).foregroundStyle(Color.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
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
        .onChange(of: headerFocus) { old, _ in
            if let old, addressErrors[old.key] != nil { shownAddressErrors.insert(old) }
        }
        .onChange(of: addressErrors) { _, errors in
            shownAddressErrors.formIntersection(Header.allCases.filter { errors[$0.key] != nil })
        }
        .onChange(of: invalidFocus) { _, field in
            guard let field else { return }
            headerFocus = field
            invalidFocus = nil
        }
    }

    private var useGmailVersion: some View {
        Button("Use Gmail's version") { screen.chat.questionAnswers.useGmailVersion(file: file) }
    }

    private func row(_ label: String, field: Header) -> some View {
        let subject = field == .subject
        let stored = binding(field.key)
        let input = Binding(get: { stored.wrappedValue }, set: { value in
            guard value.contains(where: \.isNewline) else {
                stored.wrappedValue = value
                return
            }
            let pattern = subject ? #"\R+"# : #"[ \t,;]*(?:\R[ \t,;]*)+"#
            stored.wrappedValue = value.replacingOccurrences(of: pattern, with: subject ? " " : ", ",
                                                            options: .regularExpression)
        })
        let prompt = subject ? Text("Add a subject") : Text("Add recipients")
        // By the top, not the baseline: an empty growing field has none on iOS, and its label sat a line above it. The
        // space in the field's font puts the label on the field's first line.
        return HStack(alignment: .top, spacing: Design.Space.s8) {
            Text("\(Text(label).font(.callout))\(Text(verbatim: " ").font(.body))").foregroundStyle(Color.textSecondary)
                .padding(.vertical, Design.Space.s4)
                .frame(minWidth: labelWidth, alignment: .leading)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                TextField(label, text: input, prompt: prompt, axis: .vertical)
                    .textFieldStyle(.plain)
                    .font(.body)
                    .foregroundStyle(Color.textPrimary)
                    .lineLimit(nil)
                    .fixedSize(horizontal: false, vertical: true)
                    .focused($headerFocus, equals: field)
                    .accessibilityLabel(label)
                    #if os(iOS)
                    .textInputAutocapitalization(subject ? .sentences : .never)
                    .autocorrectionDisabled(!subject)
                    .keyboardType(subject ? .default : .emailAddress)
                    // Return ends the editing, with or without a new line in the text: after an address the field takes a
                    // separator and keeps the keyboard for the next one.
                    .onSubmit {
                        guard !subject else { return }
                        headerFocus = field
                        Task { stored.wrappedValue = QuestionAnswers.endingAddress(stored.wrappedValue) }
                    }
                    #else
                    // Left to AppKit, Return selects the whole field and the next letter replaces every recipient.
                    .returnSends {
                        guard !subject else { return }
                        ((NSApp.currentEvent?.window ?? NSApp.keyWindow)?.firstResponder as? NSTextView)?.endAddress()
                    }
                    #endif
                    .padding(.horizontal, Design.Space.s8)
                    .padding(.vertical, Design.Space.s4)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .overlay {
                        RoundedRectangle(cornerRadius: Design.Radius.pill, style: .continuous)
                            .strokeBorder(headerFocus == field ? Color.brand.opacity(0.8) : Color.hairline,
                                          lineWidth: headerFocus == field ? 1.5 : 1)
                            .allowsHitTesting(false)
                    }
                if shownAddressErrors.contains(field), let piece = addressErrors[field.key] {
                    Text("\"\(piece)\" is not an email address.")
                        .font(.footnote).foregroundStyle(Color.warning)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if subject, draft.reply == true, !QuestionAnswers.mailSubjectsMatch(edit.subject, draft.subject) {
                    Text("With a different subject, Gmail may show this reply as a new conversation.")
                        .font(.footnote).foregroundStyle(Color.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
        .contentShape(Rectangle())
        .onTapGesture { if !sending { headerFocus = field } }
    }

    private func submit(send: Bool) {
        guard !sending, !conflict, pending?.answer == nil, !send || canSend else { return }
        let atSend = edit
        dictation.hold(binding(\.text))
        finishing = true
        focused = false          // else the keyboard returns when the fields are enabled again, under the next tap
        headerFocus = nil
        Task {
            defer { finishing = false }
            guard await dictation.finishForSend(timeout: .seconds(4)), !conflict else { return }
            let current = atSend.finished(by: edit)
            // An older server saves nothing on Don't send: nothing to check or to carry then.
            let carriesMail = send || hasEdits && draft.savesEdits
            if carriesMail {
                let errors = QuestionAnswers.mailAddressErrors(current, draft: draft)
                let invalid = Header.allCases.filter { errors[$0.key] != nil }
                shownAddressErrors.formUnion(invalid)
                if let first = invalid.first {
                    invalidFocus = first
                    return
                }
                guard current.text.unicodeScalars.count <= draft.max,
                      !send || QuestionAnswers.validMail(current, max: draft.max) else { return }
            }
            await screen.chat.answerQuestion(file: file, picked: [send ? 0 : 1], other: nil,
                                             mail: carriesMail ? current : nil, isDraft: true)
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
        if draft.attachments.contains(where: { $0.signed != nil }) {
            MailDraftAttachments(attachments: draft.attachments)
        }
        Text(status).font(.callout).foregroundStyle(Color.textSecondary)
        if let url = draft.url.flatMap(URL.init(string:)) {
            Link("Open in Gmail", destination: url).font(.callout).foregroundStyle(Color.brand)
        }
    }
}

private struct MailDraftAttachments: View {
    let attachments: [MailDraftFile]

    var body: some View {
        ForEach(Array(attachments.enumerated()), id: \.offset) { _, attachment in
            VStack(alignment: .leading, spacing: 2) {
                Label("\(attachment.name) · \(DocsTree.size(attachment.size))", systemImage: "paperclip")
                    .font(.footnote).foregroundStyle(Color.textSecondary)
                if let signed = attachment.signed {
                    signedStatus(signed)
                        .padding(.leading, Design.Space.s16)
                }
            }
            .accessibilityElement(children: .combine)
        }
    }

    @ViewBuilder
    private func signedStatus(_ signed: MailDraftFile.Signed) -> some View {
        switch signed.state {
        case "signed":
            if let date = Self.signedDate(signed.at) {
                Label {
                    Text("The copy you signed on \(date)", tableName: "PDFMarks")
                } icon: {
                    Image(systemName: "checkmark.circle.fill").accessibilityHidden(true)
                }
                .font(.footnote).foregroundStyle(Color.textSecondary)
            } else {
                Label {
                    Text("The copy you signed", tableName: "PDFMarks")
                } icon: {
                    Image(systemName: "checkmark.circle.fill").accessibilityHidden(true)
                }
                .font(.footnote).foregroundStyle(Color.textSecondary)
            }
        case "changed":
            Label {
                Text("Not the copy you signed", tableName: "PDFMarks")
            } icon: {
                Image(systemName: "exclamationmark.triangle.fill").accessibilityHidden(true)
            }
            .font(.footnote).foregroundStyle(Color.warning)
        case "unsigned":
            Text("Not signed", tableName: "PDFMarks")
                .font(.footnote).foregroundStyle(Color.textSecondary)
        default:
            if !signed.state.isEmpty {
                Text(verbatim: signed.state)
                    .font(.footnote).foregroundStyle(Color.textSecondary)
            }
        }
    }

    private static func signedDate(_ raw: String?) -> String? {
        guard let raw, !raw.isEmpty else { return nil }
        if let stamped = SHAFTJSON.parseStamp(raw) {
            return stamped.formatted(date: .abbreviated, time: .omitted)
        }
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.timeZone = .current
        for format in ["yyyy-MM-dd'T'HH:mm:ss.SSSSSS", "yyyy-MM-dd'T'HH:mm:ss", "yyyy-MM-dd"] {
            formatter.dateFormat = format
            if let date = formatter.date(from: raw) {
                return date.formatted(date: .abbreviated, time: .omitted)
            }
        }
        return String(raw.prefix(10))
    }
}
