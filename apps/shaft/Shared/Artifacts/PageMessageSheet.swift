import SHAFTKit
import SwiftUI

@MainActor
@Observable
final class PageMessageDraft: Identifiable {
    let id = OutgoingMessage.newMid()
    let proposal: ArtifactProposal
    let slug: String
    let version: String
    let title: String
    var text: String
    var rev: String?
    var stateError: String?
    var sendError: String?
    var sending = false { didSet { proposal.sending = sending } }
    /// Send waits for dictation's last words; Cancel, or the page going away, takes it back.
    var finishing = false
    /// The page changed while he dictated: the sheet goes once his last words are in the text, and sends nothing.
    var closing = false
    /// Send found that dictation had heard nothing: the page's own text does not go in place of his words.
    var heardNothing = false
    let dictation = FieldDictation()
    var ready = false
    var stateAttempt = 0

    init(proposal: ArtifactProposal, page: ArtifactPage) {
        self.proposal = proposal
        slug = page.slug
        version = page.version
        title = page.title
        text = proposal.text
    }

    var edited: Bool { !text.unicodeScalars.elementsEqual(proposal.text.unicodeScalars) }
}

struct PageMessageSheet: View {
    @Bindable var draft: PageMessageDraft
    let instance: String
    let readState: @MainActor () async -> Void
    let cancel: @MainActor () -> Void
    let send: @MainActor (String) -> Void
    @FocusState private var focused: Bool
    @State private var textHeight: CGFloat = 216
    /// Dictated words go in at its caret.
    @State private var editor = EditorText()
    #if os(iOS)
    /// The text view measures itself; its box here is as tall as `textHeight` says.
    @State private var fieldHeight: CGFloat = 216
    @State private var detent = PresentationDetent.medium
    #endif

    private var dictation: FieldDictation { draft.dictation }
    private let maxEditorHeight: CGFloat = 400

    private var title: String { String(localized: "Send to \(instance)?", table: "PageMessage") }

    var body: some View {
        #if os(macOS)
        VStack(alignment: .leading, spacing: 0) {
            Text(title)
                .font(.headline)
                .foregroundStyle(Color.textPrimary)
                .accessibilityAddTraits(.isHeader)
                .padding(.top, Design.Space.s16)
                .padding(.bottom, Design.Space.s12)
            fields
            SheetFooter {
                Button("Cancel", action: stopAndCancel).keyboardShortcut(.cancelAction).disabled(draft.sending)
                sendButton.compactPrimary()
            }
            .padding(.horizontal, -Design.Space.gutter)
            .padding(.top, Design.Space.s4)
        }
        .padding(.horizontal, Design.Space.gutter)
        .frame(width: 540)
        .fixedSize(horizontal: false, vertical: true)
        .defaultFocus($focused, false)
        .uxScreen("page.message")
        .background(Color.canvas)
        .staysThroughQuit()
        .background { sendShortcut }
        .task(id: draft.stateAttempt) { await readState() }
        .task { await enableAfterDelay() }
        .onDisappear { draft.finishing = false }
        #else
        NavigationStack {
            ScrollView {
                fields.readingColumn().padding(.vertical, Design.Space.s8)
            }
            .scrollBounceBehavior(.basedOnSize)
            .background(Color.canvas.ignoresSafeArea())
            .uxScreen("page.message")
            .navigationTitle(title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel", action: stopAndCancel).disabled(draft.sending)
                }
                ToolbarItem(placement: .confirmationAction) { sendButton }
            }
            .background { sendShortcut }
        }
        .presentationDetents([.medium, .large], selection: $detent)
        // Half a screen would cut a taller box at the sheet's edge, where nothing says that it goes on.
        .onChange(of: textHeight > 216) { _, tall in if tall { detent = .large } }
        .interactiveDismissDisabled(draft.sending)
        .task(id: draft.stateAttempt) { await readState() }
        .task { await enableAfterDelay() }
        .onDisappear { draft.finishing = false }
        #endif
    }

    /// The page opened this, not the operator: a Return he was already pressing, like a click, must not send it.
    private func enableAfterDelay() async {
        do { try await Task.sleep(for: .milliseconds(600)) }
        catch { return }
        draft.ready = true
    }

    private var fields: some View {
        VStack(alignment: .leading, spacing: Design.Space.s12) {
            Text("This message was written by the page “\(draft.title)”. Read it, change it if you want, then send it.",
                 tableName: "PageMessage")
                .font(.footnote).foregroundStyle(Color.textSecondary)
            if textHeight > maxEditorHeight {
                HStack(alignment: .firstTextBaseline, spacing: Design.Space.s4) {
                    Image(systemName: "arrow.down").font(.caption).accessibilityHidden(true)
                    Text("Long message: it continues below. Scroll to read all of it.", tableName: "PageMessage")
                }
                .font(.callout)
                .foregroundStyle(Color.textPrimary)
            }
            HStack(alignment: .bottom, spacing: Design.Space.s4) {
                field
                DictateButton(dictation, text: $draft.text, instance: instance)
            }
                .padding(Design.Space.s12)
                .elevatedBlock()
                .overlay {
                    RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous)
                        .strokeBorder(focused ? Color.brand.opacity(0.8) : Color.hairline, lineWidth: focused ? 1.5 : 1)
                }
                .disabled(draft.sending || draft.finishing || draft.closing)
                .onAppear { dictation.editor = editor }
                .onChange(of: dictation.phase) { _, phase in if phase == .starting { draft.heardNothing = false } }
                .onChange(of: draft.text) { draft.heardNothing = false }
                .onChange(of: focused) { if focused { editor.entered = true } }
            if let validation {
                Text(validation).font(.footnote).foregroundStyle(Color.danger)
            }
            if draft.heardNothing {
                Text("I heard nothing, so the message was not sent. Dictate again, or press Send to send the text as it is.",
                     tableName: "PageMessage")
                    .font(.footnote).foregroundStyle(Color.danger)
            }
            if let error = draft.stateError {
                Text(error).font(.footnote).foregroundStyle(Color.danger)
                Button("Try again") { draft.stateAttempt += 1 }
            } else if let error = draft.sendError {
                Text(error).font(.footnote).foregroundStyle(Color.danger)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// Return sends and Option-Return is a new line, as in the chat; on the on-screen keyboard Return is a new line.
    private var field: some View {
        editorView
            .focused($focused)
            .reached(by: editor)
            .frame(height: min(max(textHeight, 216), maxEditorHeight))
            .background(alignment: .topLeading) {
                // Measure the editor's text insets and keep the last blank line.
                Text(verbatim: draft.text + (draft.text.hasSuffix("\n") ? "\u{200B}" : ""))
                    .font(.body)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.horizontal, Self.inset.width)
                    .padding(.vertical, Self.inset.height)
                    .hidden()
                    .accessibilityHidden(true)
                    .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { textHeight = $0 }
            }
    }

    @ViewBuilder
    private var editorView: some View {
        #if os(macOS)
        TextEditor(text: $draft.text)
            .font(.body)
            .foregroundStyle(Color.textPrimary)
            .scrollContentBackground(.hidden)
            .returnSends(submit)
            .accessibilityLabel(Text("Message", tableName: "PageMessage"))
        #else
        ComposerTextView(text: $draft.text, height: $fieldHeight,
                         placeholder: String(localized: "Message", table: "PageMessage"), maxHeight: maxEditorHeight,
                         focusRequest: 0, isEditable: !draft.sending && !draft.finishing && !draft.closing, onKey: { _ in submit() })
            .padding(.horizontal, -Design.Composer.horizontalInset)       // its text starts where the words above do
        #endif
    }

    /// The text's insets in its view.
    #if os(macOS)
    private static let inset = CGSize(width: 5, height: 8)
    #else
    private static let inset = CGSize(width: 0, height: Design.Composer.textInset)
    #endif

    private var cleaned: String { PageMessage.clean(draft.text) }

    private var validation: String? {
        let cleaned = cleaned
        if cleaned.isEmpty { return String(localized: "The message is empty.", table: "PageMessage") }
        if cleaned.unicodeScalars.count > PageMessage.limit {
            return String(localized: "The message is longer than 4,000 characters.", table: "PageMessage")
        }
        return nil
    }

    private var canSend: Bool {
        draft.ready && draft.rev != nil && !draft.sending && !draft.finishing && !draft.closing
            && (validation == nil || cleaned.isEmpty && dictation.hasPendingAudio)
    }

    private var sendButton: some View {
        Button("Send", action: submit)
            .disabled(!canSend)
            .help(Text("Send (↩)", tableName: "PageMessage"))
    }

    private var sendShortcut: some View {
        Button("") {
            #if os(macOS)
            if NSApp.keyRepeats { return }                      // held since before the page opened this
            #endif
            submit()
        }
            .keyboardShortcut(.return, modifiers: .command)
            .opacity(0)
            .frame(width: 0, height: 0)
            .accessibilityHidden(true)
    }

    private func submit() {
        guard canSend else { return }
        draft.heardNothing = false
        let dictating = dictation.phase != .idle
        // At once: an iPhone accepts its suggestion for the last words when the field is disabled.
        guard dictating else { return send(cleaned) }
        dictation.hold($draft.text)
        draft.finishing = true
        Task {
            let finished = await dictation.finishForSend(timeout: .seconds(4))
            guard draft.finishing else { return }               // cancelled, or closed by the page
            draft.finishing = false
            guard !dictating || finished && dictation.wroteWords else {
                draft.heardNothing = true
                return
            }
            if canSend { send(cleaned) }
        }
    }

    private func stopAndCancel() {
        draft.finishing = false
        dictation.stopNow()
        cancel()
    }
}
