import SHAFTKit
import SwiftUI
#if os(macOS)
import AppKit
#endif

/// Unread (docs/app-api.md §24.2, `GET /app/v1/unread`): every reply not read yet, from every instance's Main and
/// threads, in one place, the newest conversation first. Each conversation shows its unread replies in full, opens in
/// its chat, or is marked read here; Mark All as Read marks everything shown. A reply that arrives after the screen drew
/// stays unread. Opened from the sidebar's Unread row.
struct UnreadScreen: View {
    let client: APIClient
    @Environment(AppModel.self) private var model
    @Environment(InstancesStore.self) private var instances
    #if os(macOS)
    @Environment(\.openWindow) private var openWindow
    #endif
    @Environment(\.pageChrome) private var pageChrome
    #if os(macOS)
    @Environment(\.windowTitle) private var windowTitle
    #endif
    @State private var store: UnreadStore?
    @State private var preview = FilePreview()
    /// Mark All as Read asked for: the conversations on screen when it was, so a reply that arrives while the
    /// confirmation is open stays unread.
    @State private var confirmingAll: [UnreadConversation]?

    var body: some View {
        Group {
            if let store {
                scrolled(store)
            } else {
                ProgressView()
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Color.canvas)
        #if os(macOS)
        .navigationTitle(windowTitle ?? String(localized: "Unread"))
        .pageActions(title: String(localized: "Unread")) {
            if let store, !store.conversations.isEmpty {
                bulkAction(store)
            }
        }
        #else
        .navigationTitle("Unread")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            if let store, !store.conversations.isEmpty {
                ToolbarItem(placement: .primaryAction) { bulkAction(store) }
            }
        }
        #endif
        .environment(preview)
        .filePreview(preview)
        .alert(preview.error ?? "", isPresented: Binding(get: { preview.error != nil },
                                                         set: { if !$0 { preview.error = nil } })) {
            Button("OK", role: .cancel) {}
        }
        .task(id: ObjectIdentifier(client)) {
            store = UnreadStore(client: client)
        }
        // Keep the loaded store while another tab shows.
        .task(id: pageChrome == .hidden ? nil : store.map(ObjectIdentifier.init)) {
            guard pageChrome != .hidden, let store else { return }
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
                if let error = store.error {
                    Label(error, systemImage: "exclamationmark.triangle")
                        .font(.footnote)
                        .foregroundStyle(Color.warning)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if !store.loaded && store.error == nil {
                    ProgressView().frame(maxWidth: .infinity)
                } else if store.loaded && store.conversations.isEmpty {
                    // The leading stack would otherwise place the empty state on the left.
                    ContentUnavailableView("All Caught Up", systemImage: "checkmark.circle",
                                           description: Text("Replies you have not read yet, from every instance and thread, appear here."))
                        .frame(maxWidth: .infinity)
                }
                ForEach(store.conversations) { conversation in
                    UnreadConversationCard(conversation: conversation,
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
        guard let store else { return }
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

/// One conversation's unread replies: a header that opens the chat, the replies in full, Mark as Read.
private struct UnreadConversationCard: View {
    let conversation: UnreadConversation
    let open: () -> Void
    let openDocument: @MainActor @Sendable (String) -> Void
    let markRead: () -> Void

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
                        MarkdownText(source: reply.text)
                            .environment(\.openURL, ChatLink.action(instance: conversation.instance, open: openDocument))
                            .textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    AttachmentsView(attachments: reply.attachments)
                }
                .padding(Design.Space.s12)
                if reply.id != conversation.replies.last?.id { Divider().padding(.leading, Design.Space.s12) }
            }
        }
        .background(RoundedRectangle(cornerRadius: Design.Radius.card).fill(Color.elevated))
        .clipShape(RoundedRectangle(cornerRadius: Design.Radius.card))
        .contextMenu {
            Button("Open", action: open)
            Button("Mark as Read", systemImage: "checkmark.circle", action: markRead)
        }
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
    var open: () -> Void

    var body: some View {
        Button(action: open) {
            HStack {
                Label("Unread", systemImage: count > 0 ? "tray.full" : "tray")
                Spacer()
                if count > 0 {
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
