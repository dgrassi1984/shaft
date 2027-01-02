import SHAFTKit
import SwiftUI

/// Select text: the message's text, selectable. A selection's menu (or the bar's button) gives ↩ Reply — + Quote once a
/// card waits — which adds a card for the selected passage; the sheet stays for another passage until Done.
struct SelectTextSheet: View {
    let selecting: ChatScreenModel.Selecting
    @Environment(ChatScreenModel.self) private var screen
    @Environment(\.dismiss) private var dismiss
    @State private var selection = NSRange(location: 0, length: 0)
    @State private var added = 0

    private var quoteTitle: String {
        screen.chat.draft.quotes.isEmpty ? String(localized: "\u{21A9}\u{FE0E} Reply") : String(localized: "+ Quote")
    }

    var body: some View {
        NavigationStack {
            SelectableTextView(text: selecting.text, selection: $selection, quoteTitle: quoteTitle,
                               onQuote: screen.archived ? nil : { quote($0, dictate: $1) }, onComment: nil)
                .uxScreen("select.text")
                #if os(iOS)
                .navigationTitle("Select text")
                .navigationBarTitleDisplayMode(.inline)
                #else
                .sheetTitle("Select text")
                #endif
                #if os(iOS)
                .toolbar {
                    ToolbarItem(placement: .confirmationAction) {
                        Button("Done") { dismiss() }
                    }
                    if !screen.archived {
                        ToolbarItemGroup(placement: .primaryAction) {
                            quoteButton
                            dictateQuoteButton
                        }
                    }
                }
                #endif
                .safeAreaInset(edge: .bottom) {
                    if added > 0 {
                        Text(added == 1 ? "1 quote added to your message" : "\(added) quotes added to your message")
                            .font(.footnote)
                            .foregroundStyle(Color.textPrimary)
                            .padding(Design.Space.s12)
                            .frame(maxWidth: .infinity)
                            .glassSurface(in: Capsule())
                            .padding(.horizontal, Design.Space.gutter)
                            .padding(.bottom, Design.Space.s8)
                    }
                }
                #if os(macOS)
                .safeAreaInset(edge: .bottom, spacing: 0) {
                    SheetFooter {
                        Button("Done") { dismiss() }.keyboardShortcut(.cancelAction)
                        if !screen.archived {
                            quoteButton.compactPrimary().keyboardShortcut(.defaultAction)
                            dictateQuoteButton
                        }
                    }
                }
                #endif
        }
        .sheetFrame()
    }

    private var quoteButton: some View {
        Button(quoteTitle) { quote(selected ?? selecting.text, dictate: false) }
            .accessibilityHint(quoteHint)
    }

    private var dictateQuoteButton: some View {
        Button { quote(selected ?? selecting.text, dictate: true) } label: { Image(systemName: "mic") }
            .accessibilityLabel("Reply by dictating")
            .accessibilityHint(quoteHint)
    }

    private var quoteHint: Text {
        if selected != nil { return Text("Quotes the selection") }
        return selecting.card == nil ? Text("Quotes the whole message") : Text("Quotes the whole card")
    }

    private var selected: String? {
        let text = selecting.text as NSString
        guard selection.length > 0, NSMaxRange(selection) <= text.length else { return nil }
        return text.substring(with: selection)
    }

    private func quote(_ text: String, dictate: Bool) {
        guard !screen.archived else { return }
        let passage = Quote.selectionText(text, source: selecting.source)
        guard !passage.isEmpty else { return }
        screen.quote(passage, doc: selecting.doc, card: selecting.card, dictate: dictate)
        added += 1
        Announce.say(String(localized: "Quoted"))
        // The card that listens is in the composer under this sheet: it goes, so the words are seen as they come.
        if dictate { dismiss() }
    }
}

/// Localised copy for delivery-only thumbs-down feedback (Rating.xcstrings, #486).
enum RatingCopy {
    static var notNeeded: String {
        String(localized: "Notification not needed", table: "Rating")
    }

    static var notNeededNote: String {
        String(localized: "The work was useful; it just didn't need a message.", table: "Rating")
    }
}

/// A full-width secondary action beside `ProminentAction`: same 44 pt capsule, on `elevated` with a hairline border.
private struct SecondaryAction: ButtonStyle {
    @Environment(\.isEnabled) private var enabled

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.body.weight(.medium))
            .foregroundStyle(enabled ? Color.textPrimary : Color.textTertiary)
            .padding(.horizontal, Design.Space.s20)
            .frame(minHeight: 44)
            .background(Color.elevated, in: Capsule())
            .overlay(Capsule().strokeBorder(Color.hairline))
            .contentShape(Capsule())
            .opacity(configuration.isPressed ? 0.8 : 1)
    }
}

/// The reason for a thumb (§9): "What was wrong? (optional)" for thumbs down, "What was good? (optional)" for Send… on
/// thumbs up; Send to <n>, Just keep it, Cancel. For a chat or message thumbs down, a one-tap "Notification not needed"
/// action sends `about: "delivery"` without waiting for typed text or dictation (#486).
struct RatingSheet: View {
    let target: RatingTarget
    let instance: String
    var cycle = false
    @Environment(\.dismiss) private var dismiss
    @State private var reason = ""
    @State private var submission: RatingSubmission?
    @State private var busy = false
    @State private var cancelled = false
    @State private var dictation = FieldDictation()
    @FocusState private var focused: Bool
    private var showsNotNeeded: Bool { target.thumb == "down" && !cycle }
    /// A compact sheet (spec §4): the actions and field without scrolling on iPhone, with no dead space under them.
    private var compactHeight: CGFloat { showsNotNeeded ? 460 : 340 }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: Design.Space.s12) {
                    if showsNotNeeded {
                        VStack(alignment: .leading, spacing: Design.Space.s4) {
                            Button { finishNotNeeded() } label: {
                                Label(RatingCopy.notNeeded, systemImage: "bell.slash")
                                    .frame(maxWidth: .infinity)
                            }
                            .buttonStyle(SecondaryAction())
                            Text(RatingCopy.notNeededNote)
                                .font(.footnote)
                                .foregroundStyle(Color.textSecondary)
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }
                        Divider()
                    }
                    HStack(alignment: .bottom, spacing: Design.Space.s4) {
                        TextField(target.thumb == "down" ? "What was wrong? (optional)" : "What was good? (optional)",
                                  text: $reason, axis: .vertical)
                            .lineLimit(3...8)
                            .textFieldStyle(.plain)
                            .foregroundStyle(Color.textPrimary)
                            .focused($focused)
                        DictateButton(dictation, text: $reason, instance: instance)
                    }
                        .padding(Design.Space.s12)
                        .elevatedBlock()
                    Text(deliveryNote)
                        .font(.footnote)
                        .foregroundStyle(Color.textSecondary)
                        .frame(maxWidth: .infinity, alignment: .leading)
                    if let error = submission?.error {
                        Text(error).font(.footnote).foregroundStyle(Color.warning)
                    }
                    Button { finish(send: true) } label: {
                        Text("Send to \(instance)").frame(maxWidth: .infinity)
                    }
                    .buttonStyle(ProminentAction())
                    if target.ratingID == nil, submission?.ratingID == nil {
                        Button("Just keep it") { finish(send: false) }
                            .frame(minHeight: 44)
                    }
                }
                .disabled(busy)
                .padding(.horizontal, Design.Space.gutter)
                .padding(.vertical, Design.Space.s8)
            }
            .uxScreen("rating")
            .navigationTitle(target.thumb == "down" ? "Thumbs down" : "Thumbs up")
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel", action: cancel) }
            }
            .onAppear {
                reason = target.reason
                focused = true
            }
        }
        .sheetFrame(minWidth: 420, minHeight: showsNotNeeded ? 400 : 300)
        .staysThroughQuit()
        .presentationDetents([.height(compactHeight), .large])
    }

    private var deliveryNote: LocalizedStringKey {
        if target.thumb != "down" { return "Sent, it goes to its inbox for its next cycle." }
        if cycle { return "Sent, it goes to its inbox for its next cycle; kept, it stays with you." }
        return "Sent, it goes with your next message in this chat (or to its inbox); kept, it stays with you."
    }

    /// A rating that waits for its last words is not sent after Cancel. Swiped away, it still is: Send was pressed.
    private func cancel() {
        cancelled = true
        dictation.stopNow()
        dismiss()
    }

    private func finish(send: Bool) {
        guard !busy else { return }
        dictation.hold($reason)
        busy = true
        Task {
            defer { busy = false }
            guard await dictation.finishForSend(timeout: .seconds(4)), !cancelled else { return }
            var result = submission ?? RatingSubmission(target)
            await result.finish(reason: reason, send: send)
            submission = result
            if result.error == nil { dismiss() }
        }
    }

    private func finishNotNeeded() {
        guard !busy else { return }
        busy = true
        dictation.stopNow()
        Task {
            defer { busy = false }
            var result = submission ?? RatingSubmission(target)
            await result.submitNotNeeded()
            submission = result
            if result.error == nil { dismiss() }
        }
    }
}

/// The Archive (§5): every closed thread, newest first, each with its kind, title, date and how many messages; a search
/// field finds one by its title or first line. One opens read-only. Threads land here when the operator closes them and
/// on their own: a reminder's once it is done, a meeting's a week after it went quiet (2026-12-15).
struct EarlierChatsSheet: View {
    let instance: String
    /// Opens the chosen chat by its id.
    var open: (String) -> Void
    var reopen: (ChatRef) -> Void
    @Environment(InstancesStore.self) private var store
    @Environment(\.dismiss) private var dismiss
    @State private var chats: [ChatSummary]?
    @State private var error: String?
    @State private var query = ""
    @State private var canReopen = false
    @State private var reopenError: String?
    private let explanation = String(localized: "Threads you archive come here. A reminder's thread comes on its own once the reminder is done, a meeting's once the meeting is over and the thread is quiet. Nothing is deleted.")

    private func reopenThread(_ chat: ChatSummary) {
        Task {
            let archived = store.archivedChat(instance, cid: chat.id)
            if await archived.reopen() {
                dismiss()
                reopen(.thread(chat.id))
            } else {
                reopenError = archived.actionError?.message
            }
        }
    }

    private var shown: [ChatSummary] {
        (chats ?? []).filter { ThreadSearch.matches(query, $0.shownTitle, $0.excerpt) }
    }

    var body: some View {
        NavigationStack {
            Group {
                if let chats {
                    if chats.isEmpty {
                        MarkMessage("Nothing archived", message: Text(explanation))
                    } else if shown.isEmpty {
                        MarkMessage("No match", message: Text("No archived thread with \(instance) matches \u{201C}\(query)\u{201D}."))
                    } else {
                        List {
                            Text(explanation).font(.footnote).foregroundStyle(Color.textSecondary)
                            ForEach(shown) { chat in
                                Button {
                                    dismiss()
                                    open(chat.id)
                                } label: {
                                    ArchivedChatRow(chat: chat)
                                        .frame(maxWidth: .infinity, alignment: .leading)
                                        .contentShape(Rectangle())
                                }
                                #if os(macOS)
                                .buttonStyle(.plain)
                                #endif
                                .tint(Color.textPrimary)
                                .listRowBackground(Color.clear)
                                .listRowSeparatorTint(Color.hairline)
                                .contextMenu {
                                    if canReopen { Button("Reopen") { reopenThread(chat) } }
                                }
                                #if os(iOS)
                                .swipeActions {
                                    if canReopen { Button("Reopen") { reopenThread(chat) }.tint(Color.brand) }
                                }
                                #endif
                            }
                        }
                        .listStyle(.plain)
                        .scrollContentBackground(.hidden)
                    }
                } else if let error {
                    MarkMessage("Could not load the archive", message: Text(verbatim: error)) {
                        Button("Try Again") { Task { await load() } }.buttonStyle(ProminentAction())
                    }
                } else {
                    LoadPending("Loading archived threads…")
                }
            }
            .alert("Could not reopen thread", isPresented: Binding(get: { reopenError != nil },
                                                                  set: { if !$0 { reopenError = nil } })) {
                Button("OK", role: .cancel) {}
            } message: { Text(reopenError ?? "") }
            .uxSearchable(text: $query, prompt: Text("Search the archive"))
            .uxScreen("archived.chats")
            .navigationTitle("Archived")
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Close") { dismiss() } }
            }
            .background(Color.canvas.ignoresSafeArea())
            .task { if chats == nil { await load() } }
        }
        .sheetFrame()
        .presentationDetents([.medium, .large])
        .presentationBackground(Color.canvas)       // nothing of the chat behind it shows through
    }

    private func load() async {
        let previousError = error
        error = nil
        do {
            let loaded = try await store.client.chats(instance).chats
            guard !Task.isCancelled else {
                error = previousError
                return
            }
            chats = loaded
        } catch {
            self.error = Task.isCancelled ? previousError : APIError.from(error)?.message ?? previousError
            return
        }
        if let first = chats?.first,
           case .value(let feed, _) = try? await store.client.feed(instance, ref: .earlier(first.id), watch: false),
           !Task.isCancelled {
            canReopen = feed.content?.canReopen != nil
        }
    }
}

/// An archived thread's row: its kind's mark, its title (its first line from a server before titles), when it was
/// closed and how many messages it holds.
struct ArchivedChatRow: View {
    let chat: ChatSummary
    /// The instance's name, in search results that list several instances.
    var instance: String? = nil

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            // A reminder's title carries its own ⏰.
            Image(systemName: chat.kind.symbol).font(.system(size: 11)).foregroundStyle(Color.textSecondary)
                .frame(width: 14).accessibilityHidden(true)
                .opacity(chat.shownTitle.hasPrefix("⏰") ? 0 : 1)
            VStack(alignment: .leading, spacing: 3) {
                Text(chat.shownTitle.isEmpty ? String(localized: "(no message)") : chat.shownTitle)
                    .lineLimit(2)
                    .foregroundStyle(Color.textPrimary)
                Text(details)
                    .font(Design.Text.metadata)
                    .foregroundStyle(Color.textSecondary)
            }
        }
        .frame(minHeight: 44, alignment: .leading)
        .accessibilityElement(children: .combine)
    }

    private var details: String {
        let count = chat.messages == 1 ? String(localized: "1 message") : String(localized: "\(chat.messages) messages")
        let closed = String(localized: "archived \(Stamp.short(chat.ended))")
        let reason = chat.why == nil ? nil : String(localized: "archived on its own")
        return [instance, closed, reason, count].compactMap { $0 }.joined(separator: " · ")
    }
}

extension ThreadKind {
    /// Its mark in the sidebar and the Archive.
    var symbol: String {
        switch self {
        case .topic: "bubble.left"
        case .meeting: "calendar"
        case .reminder: "alarm"
        }
    }
}
