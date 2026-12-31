import SHAFTKit
import SwiftUI
#if os(macOS)
import AppKit
#endif

/// Unread (docs/app-api.md §24.2, `GET /app/v1/unread`): every reply not read yet, from every instance's Main and
/// threads, in one place, the newest conversation first. Each conversation shows its unread replies in full, opens in
/// its chat, or is marked read here; Mark All as Read marks everything shown. A reply that arrives after the screen drew
/// stays unread. Each reply can be answered in place: ↩ Reply quotes it (🎙 beside it starts dictating the answer), and
/// a selection in it is quoted the same way (the Mac's pill, iOS's Quote…); the answer is the chat's own draft, sent
/// from the card, which then marks the conversation read. Opened from the sidebar's Unread row.
struct UnreadScreen: View {
    let client: APIClient
    @Environment(AppModel.self) private var model
    @Environment(InstancesStore.self) private var instances
    #if os(macOS)
    @Environment(\.openWindow) private var openWindow
    #endif
    private var store: UnreadStore { instances.unread }
    @Environment(\.pageChrome) private var pageChrome
    #if os(macOS)
    @Environment(\.windowTitle) private var windowTitle
    #endif
    @State private var preview = FilePreview()
    /// Mark All as Read asked for: the conversations on screen when it was, so a reply that arrives while the
    /// confirmation is open stays unread.
    @State private var confirmingAll: [UnreadConversation]?

    var body: some View {
        scrolled(store)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .uxScreen("unread")
        .background(Color.canvas)
        #if os(macOS)
        .navigationTitle(windowTitle ?? String(localized: "Unread"))
        .pageActions(title: String(localized: "Unread")) {
            if !store.conversations.isEmpty {
                bulkAction(store)
            }
        }
        #else
        .navigationTitle("Unread")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            if !store.conversations.isEmpty {
                ToolbarItem(placement: .primaryAction) { bulkAction(store) }
            }
        }
        #endif
        .environment(preview)
        .filePreview(preview)
        .attachmentZips(preview.zipper)
        // Kept behind another tab, it waits; shown again, it asks at once.
        .task(id: pageChrome == .hidden ? nil : ObjectIdentifier(client)) {
            guard pageChrome != .hidden else { return }
            while !Task.isCancelled {
                await store.refresh()
                try? await Task.sleep(for: .seconds(10))
            }
        }
    }

    private func bulkAction(_ store: UnreadStore) -> some View {
        Button {
            confirmingAll = store.conversations
        } label: {
            Label("Mark All as Read", systemImage: "checkmark.circle")
        }
        .help("Mark every reply shown here as read")
        .confirmationDialog(UnreadLabels.markAllTitle((confirmingAll ?? []).reduce(0) { $0 + $1.count }),
                            isPresented: Binding(get: { confirmingAll != nil },
                                                 set: { if !$0 { confirmingAll = nil } }),
                            titleVisibility: .visible) {
            Button("Mark All as Read") {
                if let shown = confirmingAll { markRead(shown) }
                confirmingAll = nil
            }
        } message: {
            Text("Replies that arrive after this stay unread.")
        }
    }

    private func scrolled(_ store: UnreadStore) -> some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: Design.Space.s16) {
                let hasRows = !store.conversations.isEmpty
                if let failure = store.listRead.failure {
                    LoadWarnings(failure) { await store.refresh() }
                }
                if let error = store.actionError, error != store.listRead.failure {
                    Label(error, systemImage: "exclamationmark.triangle")
                        .font(.footnote)
                        .foregroundStyle(Color.warning)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if store.listRead.isPending(hasRows: hasRows) {
                    LoadPending("Loading unread conversations…")
                } else if store.listRead.isUpdating(hasRows: hasRows) {
                    LoadUpdating()
                } else if store.listRead.isEmpty(hasRows: hasRows) {
                    // The leading stack would otherwise place the empty state on the left.
                    ContentUnavailableView("All Caught Up", systemImage: "checkmark.circle",
                                           description: Text("Replies you have not read yet, from every instance and thread, appear here."))
                        .frame(maxWidth: .infinity)
                }
                ForEach(store.conversations) { conversation in
                    UnreadConversationCard(conversation: conversation, client: client,
                                           chat: instances.replyChat(for: conversation),
                                           open: { open(conversation) },
                                           openDocument: documentOpener(conversation),
                                           markRead: { markRead([conversation]) })
                }
            }
            .frame(maxWidth: 760, alignment: .leading)
            .padding(Design.Space.gutter)
            .frame(maxWidth: .infinity)
        }
        .refreshable {
            UXLog.shared.record(.control, "refresh", at: UXPlace(file: #fileID, line: #line, function: #function))
            await store.refresh()
            await instances.refresh()
        }
    }

    private func open(_ conversation: UnreadConversation) {
        model.openChat = conversation.chat
    }

    /// A link to a document or an artifact in a reply: on the Mac a plain click opens its chat with it in a tab, and
    /// Command or Option open it without leaving Unread (`LinkClick`); elsewhere its chat with it in the side panel.
    private func documentOpener(_ conversation: UnreadConversation) -> @MainActor @Sendable (String) -> Void {
        let model = model
        #if os(macOS)
        let openWindow = openWindow
        #endif
        return { path in
            #if os(macOS)
            let click = LinkWindows.click
            if click != .tab {
                LinkWindows.follow(path, instance: conversation.instance, cid: conversation.cid, archived: false,
                                   click: click, using: openWindow)
                return
            }
            #endif
            Self.openInChat(path, chat: conversation.chat, model: model)
        }
    }

    /// The document opens in the side panel of the chat that linked it, once that chat is on screen.
    static func openInChat(_ path: String, chat: ChatTarget, model: AppModel) {
        model.openDocument = DocumentFocus(chat: chat, path: path)
        model.openChat = chat
    }

    private func markRead(_ conversations: [UnreadConversation]) {
        Task {
            await store.markRead(conversations)
            await instances.refresh()
            await instances.refreshMovedThreads()     // the threads' own dots go now, not at the next poll
        }
    }
}

/// The words of the Unread screen and row, in one place for both and the tests.
enum UnreadLabels {
    /// "wisp · Main", "wisp · Ledger fix".
    static func heading(_ conversation: UnreadConversation) -> String {
        let place = conversation.isMain ? String(localized: "Main") : (conversation.title ?? String(localized: "Thread"))
        return "\(conversation.instance) · \(place)"
    }

    static func symbol(_ conversation: UnreadConversation) -> String {
        switch conversation.kind {
        case "main": "bubble.left"
        case "meeting": "calendar"
        case "reminder": "bell"
        default: conversation.isMain ? "bubble.left" : "text.bubble"
        }
    }

    /// The card's second line: how many replies, and when the newest came.
    static func subtitle(_ conversation: UnreadConversation, now: Date = Date()) -> String {
        var parts = [replies(conversation.count)]
        if let last = conversation.lastDate { parts.append(SidebarStamp.text(last, now: now)) }
        return parts.joined(separator: " · ")
    }

    static func replies(_ count: Int) -> String {
        count == 1 ? String(localized: "1 unread reply") : String(localized: "\(count) unread replies")
    }

    static func earlier(_ count: Int) -> String {
        count == 1 ? String(localized: "1 earlier unread reply is in the chat.")
                   : String(localized: "\(count) earlier unread replies are in the chat.")
    }

    static func markAllTitle(_ count: Int) -> String {
        count == 1 ? String(localized: "Mark 1 reply as read?") : String(localized: "Mark \(count) replies as read?")
    }

    /// The sidebar row's count, spoken.
    static func rowAccessibility(_ count: Int) -> String {
        count == 1 ? String(localized: "1 conversation with unread replies")
                   : String(localized: "\(count) conversations with unread replies")
    }
}

/// One conversation's unread replies: a header that opens the chat, the replies in full with ↩ Reply and 🎙 under each,
/// the answer being written, Mark as Read.
private struct UnreadConversationCard: View {
    let conversation: UnreadConversation
    let client: APIClient
    @Environment(FilePreview.self) private var preview
    /// Where an answer goes; nil once the thread has ended (no Reply then).
    let chat: ChatStore?
    let open: () -> Void
    let openDocument: @MainActor @Sendable (String) -> Void
    let markRead: () -> Void
    /// The answer box is open under the replies.
    @State private var replying = false
    /// The card whose answer starts dictating as it is drawn (🎙), and the one whose answer takes the keyboard.
    @State private var dictateAnswer: Int?
    @State private var focusAnswer: Int?
    #if os(iOS)
    /// Quote…: the reply whose text is being selected.
    @State private var selecting: UnreadReply?
    #endif

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            header
            Divider()
            if conversation.more > 0 {
                Button(action: open) {
                    Text(UnreadLabels.earlier(conversation.more))
                        .font(.footnote)
                        .foregroundStyle(Color.brand)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.horizontal, Design.Space.s12)
                        .padding(.vertical, Design.Space.s8)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                Divider()
            }
            if conversation.replies.isEmpty && conversation.more == 0 {
                Text("Nothing new to read here, such as an answer that failed. Open the chat to see it.")
                    .font(.footnote)
                    .foregroundStyle(Color.textSecondary)
                    .padding(Design.Space.s12)
            }
            ForEach(conversation.replies) { reply in
                VStack(alignment: .leading, spacing: Design.Space.s4) {
                    if let ts = reply.ts {
                        Text(SidebarStamp.text(ts))
                            .font(Design.Text.metadata)
                            .foregroundStyle(Color.textSecondary)
                    }
                    if !reply.text.isEmpty {
                        let display = MailLinks.split(reply.text)
                        if display.boxes.isEmpty {
                            text(of: reply, display: reply.text)
                        } else {
                            MailReplyContent(display: display, instance: conversation.instance, client: client) {
                                text(of: reply, display: display.text)
                            }
                            .contextMenu {
                                Button("Copy message") { Clipboard.copy(reply.text) }
                                if chat != nil {
                                    Button("Reply to message") { quote(reply.text, dictate: false) }
                                    Button("Reply by Dictating") { quote(reply.text, dictate: true) }
                                }
                                Button("Open", action: open)
                                Button("Mark as Read", systemImage: "checkmark.circle", action: markRead)
                            }
                        }
                    }
                    AttachmentsView(attachments: reply.attachments, instance: conversation.instance,
                                    ts: reply.ts, message: "\(conversation.id)/\(reply.key)")
                    ForEach(reply.maps) { map in
                        MapCard(map: map, instance: conversation.instance)
                    }
                    if chat != nil { replyActions(reply) }
                }
                .padding(Design.Space.s12)
                if reply.id != conversation.replies.last?.id { Divider().padding(.leading, Design.Space.s12) }
            }
            if replying, let chat {
                Divider()
                UnreadReplyBox(chat: chat, instance: conversation.instance, dictateAnswer: $dictateAnswer,
                               focusAnswer: $focusAnswer, open: open,
                               sent: {
                                   replying = false
                                   markRead()
                               },
                               close: { replying = false })
            }
        }
        .background(RoundedRectangle(cornerRadius: Design.Radius.card).fill(Color.elevated))
        .clipShape(RoundedRectangle(cornerRadius: Design.Radius.card))
        .contextMenu {
            Button("Open", action: open)
            Button("Mark as Read", systemImage: "checkmark.circle", action: markRead)
        }
        #if os(iOS)
        .sheet(item: $selecting) { reply in
            UnreadSelectSheet(text: RenderedText.plain(reply.text), quoteTitle: quoteTitle) { text, dictate in
                quote(text, dictate: dictate)
            }
        }
        #endif
    }

    /// The reply's text. On the Mac it selects in place, with ↩ Reply / + Quote and 🎙 beside the selection and Reply
    /// to message in its right-click menu, as in the chat; on iOS the long-press menu's Quote… selects from it.
    @ViewBuilder
    private func text(of reply: UnreadReply, display: String) -> some View {
        #if os(macOS)
        MessageMarkdown(source: display)
            .environment(\.messageMenu, MessageMenuContext(source: reply.text, rateable: false))
            // Always set, so links open even in a thread that has ended (`canReply` false there).
            .environment(\.quoteInPlace,
                         QuoteInPlace(instance: conversation.instance, canReply: chat != nil,
                                      hasQuotes: { chat?.draft.quotes.isEmpty == false },
                                      quote: { quote($0, dictate: $1) }, reply: { quote($0, dictate: $1) },
                                      openDocument: { openDocument($0) }))
            .frame(maxWidth: .infinity, alignment: .leading)
        #else
        MarkdownText(source: display)
            .environment(\.openURL, ChatLink.action(instance: conversation.instance, client: client,
                                               preview: preview, open: openDocument))
            .textSelection(.enabled)
            .frame(maxWidth: .infinity, alignment: .leading)
        #endif
    }

    /// ↩ Reply and its 🎙 (always beside it), and on iOS Quote… for a part of it.
    private func replyActions(_ reply: UnreadReply) -> some View {
        let source = reply.text.isEmpty ? (reply.attachments.isEmpty && !reply.maps.isEmpty ? "(a map)" : "(a file)") : reply.text
        return HStack(spacing: Design.Space.s8) {
            Spacer(minLength: 0)
            #if os(iOS)
            if !reply.text.isEmpty {
                Button { selecting = reply } label: {
                    Label("Quote…", systemImage: "text.quote")
                        .font(Design.Text.pill)
                        .foregroundStyle(Color.brand)
                        .frame(minHeight: Design.Space.s24 + Design.Space.s4)
                        .quietHitArea()
                }
                .help("Select a part of this reply to quote")
            }
            #endif
            Button { quote(source, dictate: false) } label: {
                Label("Reply", systemImage: "arrowshape.turn.up.left")
                    .font(Design.Text.pill)
                    .foregroundStyle(Color.brand)
                    .frame(minHeight: Design.Space.s24 + Design.Space.s4)
                    .quietHitArea()
            }
            .help("Reply to this here")
            Button { quote(source, dictate: true) } label: {
                Image(systemName: "mic")
                    .font(Design.Text.pill)
                    .foregroundStyle(Color.brand)
                    .frame(minHeight: Design.Space.s24 + Design.Space.s4)
                    .quietHitArea()
            }
            .help("Reply by dictating")
            .accessibilityLabel("Reply by dictating")
        }
        .buttonStyle(.plain)
    }

    private var quoteTitle: String {
        chat?.draft.quotes.isEmpty != false ? String(localized: "\u{21A9}\u{FE0E} Reply") : String(localized: "+ Quote")
    }

    /// A card with `text` in the chat's draft and the answer box open: its answer dictates (🎙) or takes the keyboard.
    private func quote(_ text: String, dictate: Bool) {
        guard let chat else { return }
        let passage = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !passage.isEmpty else { return }
        let index = chat.addQuote(passage)
        if dictate { dictateAnswer = index }
        focusAnswer = index
        replying = true
    }

    private var header: some View {
        HStack(alignment: .center, spacing: Design.Space.s8) {
            Button(action: open) {
                HStack(alignment: .firstTextBaseline, spacing: Design.Space.s8) {
                    Image(systemName: UnreadLabels.symbol(conversation))
                        .foregroundStyle(Color.brand)
                        .frame(width: 22)
                    VStack(alignment: .leading, spacing: 2) {
                        Text(verbatim: UnreadLabels.heading(conversation))
                            .font(.headline)
                            .foregroundStyle(Color.textPrimary)
                            .lineLimit(2)
                        Text(UnreadLabels.subtitle(conversation))
                            .font(.footnote)
                            .foregroundStyle(Color.textSecondary)
                    }
                    Spacer(minLength: 0)
                    Image(systemName: "chevron.right").font(.footnote).foregroundStyle(Color.textTertiary)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityElement(children: .combine)
            .accessibilityHint("Opens the chat")
            .help("Open the chat")
            Button(action: markRead) {
                Image(systemName: "checkmark.circle")
                    .font(.body)
                    .foregroundStyle(Color.textSecondary)
                    .frame(width: 32, height: 32)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel("Mark as Read")
            .help("Mark these replies as read")
        }
        .padding(.leading, Design.Space.s12)
        .padding(.trailing, Design.Space.s4)
        .padding(.vertical, Design.Space.s8)
    }
}

/// The sidebar's Unread row: every conversation with replies not read yet, across instances, one click away.
struct UnreadRow: View {
    let count: Int
    var loading = false
    var open: () -> Void

    var body: some View {
        Button(action: open) {
            HStack {
                Label("Unread", systemImage: count > 0 ? "tray.full" : "tray")
                Spacer()
                if loading {
                    ProgressView().controlSize(.mini).accessibilityLabel("Loading unread count")
                } else if count > 0 {
                    Text("\(count)")
                        .font(.caption.weight(.semibold).monospacedDigit())
                        .foregroundStyle(Color.onAccent)
                        .padding(.horizontal, 6).padding(.vertical, 1)
                        .background(Capsule().fill(Color.brand))
                        .accessibilityLabel(UnreadLabels.rowAccessibility(count))
                }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help("Every reply you have not read yet")
    }
}

/// The answer written from Unread: the chat's own draft (its ↩ Reply cards with their answers and 🎙, and its text when
/// it has any), sent from here. What is left unsent stays the chat's draft.
private struct UnreadReplyBox: View {
    let chat: ChatStore
    let instance: String
    @Binding var dictateAnswer: Int?
    @Binding var focusAnswer: Int?
    let open: () -> Void
    let sent: () -> Void
    let close: () -> Void
    @State private var sending = false
    @State private var error: String?
    @FocusState private var focused: Int?
    /// The main field's place in `focused`.
    private static let mainField = -1

    private var mainText: Binding<String> {
        let chat = chat
        return Binding(get: { chat.draft.text }, set: { chat.draft.text = $0 })
    }

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            ForEach(chat.draft.quotes.indices, id: \.self) { index in
                UnreadQuoteRow(chat: chat, index: index, instance: instance, focused: $focused,
                               dictates: dictateAnswer == index, sending: sending, send: send)
                    .onAppear {
                        // Read once by its 🎙 as it is made: cleared after, so a card drawn again does not start anew.
                        if dictateAnswer == index { DispatchQueue.main.async { dictateAnswer = nil } }
                    }
            }
            if chat.draft.quotes.isEmpty || !chat.draft.text.isEmpty {
                HStack(alignment: .bottom, spacing: Design.Space.s4) {
                    ReplyField(placeholder: "Message", text: mainText, focused: $focused, index: Self.mainField, send: send)
                        .padding(Design.Space.s8)
                    DictateButton(FieldDictation.of(chat), text: mainText, instance: instance)
                        .id(ObjectIdentifier(FieldDictation.of(chat)))
                        .disabled(sending)
                }
                .background(Color.canvas, in: RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous))
            }
            if !chat.draft.attachments.isEmpty {
                Text(chat.draft.attachments.count == 1 ? "1 file from the chat's draft goes with it."
                                                       : "\(chat.draft.attachments.count) files from the chat's draft go with it.")
                    .font(.footnote)
                    .foregroundStyle(Color.textSecondary)
            }
            if let error {
                Label(error, systemImage: "exclamationmark.triangle")
                    .font(.footnote)
                    .foregroundStyle(Color.warning)
                    .fixedSize(horizontal: false, vertical: true)
            }
            HStack(spacing: Design.Space.s12) {
                Button("Open Chat", action: open)
                    .buttonStyle(.plain)
                    .font(.footnote)
                    .foregroundStyle(Color.brand)
                    .help("Open the chat, with this answer in its composer")
                Spacer(minLength: 0)
                Button("Close", action: close)
                    .help("Keep the answer as the chat's draft")
                // ⌘↩ only in the box that has the keyboard: with two boxes open, the other's draft never goes.
                if focused != nil {
                    sendButton.keyboardShortcut(.return, modifiers: .command)
                } else {
                    sendButton
                }
            }
        }
        .padding(Design.Space.s12)
        .onChange(of: focusAnswer, initial: true) { _, index in
            guard let index else { return }
            focused = index
            focusAnswer = nil
        }
    }

    private var canSend: Bool {
        !sending && (!chat.draft.isEmpty || FieldDictation.hasPendingAudio(in: chat))
    }

    private var sendButton: some View {
        Button("Send", action: send)
            .compactPrimary()
            .disabled(!canSend)
    }

    /// As the composer sends: dictation stops first (its refinement waited for briefly), its last words kept; the
    /// conversation is marked read once it has gone.
    private func send() {
        guard canSend else { return }
        sending = true
        error = nil
        Task {
            defer { sending = false }
            guard await FieldDictation.finishForSend(in: chat, timeout: .seconds(4)) else { return }
            guard !chat.draft.isEmpty else { return }
            switch await chat.send() {
            case .success: sent()
            case .failure(let failure): error = failure.message
            }
        }
    }
}

/// One ↩ Reply card in the answer box: the quoted text, ×, and its answer with its 🎙.
private struct UnreadQuoteRow: View {
    let chat: ChatStore
    let index: Int
    let instance: String
    var focused: FocusState<Int?>.Binding
    /// Its answer starts dictating as it is drawn.
    let dictates: Bool
    /// Send is under way (waiting for dictation's last words): no new dictation and no card taken out, which would
    /// shift the answers under it.
    let sending: Bool
    let send: () -> Void

    private var quote: Quote? { chat.draft.quotes.indices.contains(index) ? chat.draft.quotes[index] : nil }

    private var answer: Binding<String> {
        let chat = chat, index = index
        return Binding(get: { chat.draft.quotes.indices.contains(index) ? chat.draft.quotes[index].answer : "" },
                       set: { if chat.draft.quotes.indices.contains(index) { chat.draft.quotes[index].answer = $0 } })
    }

    var body: some View {
        let dictation = FieldDictation.of(chat, answer: index)
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            HStack(alignment: .top, spacing: Design.Space.s4) {
                Text(quote?.quote ?? "")
                    .font(.callout)
                    .foregroundStyle(Color.textSecondary)
                    .lineLimit(3)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.leading, Design.Space.s8)
                    .overlay(alignment: .leading) { AccentBar() }
                Button {
                    // The cards after it move up a place: no dictation follows into another card's answer.
                    FieldDictation.stopAnswers(in: chat)
                    chat.removeQuote(at: index)
                } label: {
                    Image(systemName: "xmark").font(.footnote).foregroundStyle(Color.textSecondary).touchTarget()
                }
                .buttonStyle(.plain)
                .disabled(sending)
                .accessibilityLabel("Remove this quote")
            }
            HStack(alignment: .bottom, spacing: Design.Space.s4) {
                ReplyField(placeholder: "Your answer to this", text: answer, focused: focused, index: index, send: send)
                    .padding(Design.Space.s8)
                DictateButton(dictation, text: answer, instance: instance, startsAtOnce: dictates)
                    .id(ObjectIdentifier(dictation))
                    .disabled(sending)
            }
            .background(Color.canvas, in: RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous))
        }
    }
}

#if os(iOS)
/// Quote… in Unread: the reply's text to select from; its menu's ↩ Reply (or + Quote) and Dictate Reply quote the
/// selection, as the buttons below do (the whole reply when nothing is selected).
private struct UnreadSelectSheet: View {
    let text: String
    let quoteTitle: String
    let quote: (String, Bool) -> Void
    @State private var selection = NSRange(location: 0, length: 0)
    @Environment(\.dismiss) private var dismiss

    private var selected: String {
        let all = text as NSString
        guard selection.length > 0, NSMaxRange(selection) <= all.length else { return text }
        return all.substring(with: selection)
    }

    var body: some View {
        NavigationStack {
            SelectableTextView(text: text, selection: $selection, quoteTitle: quoteTitle,
                               onQuote: { picked, dictate in
                                   quote(picked, dictate)
                                   dismiss()
                               }, onComment: nil)
                .uxScreen("select.text")
                .navigationTitle("Quote")
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                    ToolbarItemGroup(placement: .primaryAction) {
                        Button(quoteTitle) {
                            quote(selected, false)
                            dismiss()
                        }
                        Button {
                            quote(selected, true)
                            dismiss()
                        } label: { Image(systemName: "mic") }
                        .accessibilityLabel("Reply by dictating")
                    }
                }
        }
    }
}
#endif
