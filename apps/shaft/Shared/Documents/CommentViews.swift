import SHAFTKit
import SwiftUI

/// What the comment composer is for: a new thread (on a selection, or the whole document: `anchor` nil), a reply in a
/// thread, or an edit of an unsent post.
struct CommentDraft: Identifiable, Equatable {
    let id = UUID()
    var anchor: CommentAnchor?
    var thread: String?
    var editing: CommentPost?
    /// A new thread on an artifact: on the whole of it, or on text selected in its page (`anchor`).
    var onArtifact = false
    var quoteHeading: String?
    /// The composer starts dictating as it opens (🎙 beside Comment or Reply).
    var dictates = false

    init(anchor: CommentAnchor?) { self.anchor = anchor }
    init(artifact: Void) { onArtifact = true }
    /// A new thread on text selected in an artifact's page.
    init(artifactAnchor: CommentAnchor) {
        anchor = artifactAnchor
        onArtifact = true
    }
    init(thread: String) { self.thread = thread }
    init(editing: CommentPost) { self.editing = editing }
}

/// A comment thread (§10.2): the text it is on (or "text no longer in the document"), its posts with how each went,
/// the turns that answered it without a section, and its actions: one primary (Send for a post not sent yet, otherwise
/// Reply) and a ⋯ menu for the rest.
struct CommentThreadView: View {
    let thread: CommentThread
    /// Nil while the document locations are being calculated.
    var located: Bool? = nil
    /// The live document or artifact store. Archive copies have no writer or outbox.
    let docs: (any CommentWriting)?
    var reply: () -> Void
    var dictateReply: (() -> Void)? = nil
    var edit: (CommentPost) -> Void
    var quoteHeading: String? = nil
    var showAnchor: (() -> Void)? = nil
    var documentArchived: Bool? = nil
    @Environment(ChatScreenModel.self) private var screen: ChatScreenModel?
    @Environment(\.looseCommentPlaces) private var looseCommentPlaces: Set<String>
    @State private var deleting: CommentPost?

    private var archived: Bool { docs == nil || (documentArchived ?? screen?.archived ?? false) }

    /// The operator's own posts not delivered yet: only those can be edited, deleted or sent (§10.2).
    private var unsent: [CommentPost] { thread.posts.filter(\.mineUnsent) }

    private var artifact: Bool { ArtifactTarget.slug(of: thread.doc) != nil }

    private var pageArtifact: Bool {
        artifact && thread.anchor?.isPageText == true && (docs as? ArtifactsStore)?.open?.kind == "page"
    }

    private var placeNote: (label: LocalizedStringKey, quote: String)? {
        guard !artifact || pageArtifact, case .found(let place) = thread.place,
              !place.exact.allSatisfy(\.isWhitespace) else { return nil }
        let how = looseCommentPlaces.contains(thread.id) && !place.loose ? "near" : place.how
        switch how {
        case "same": return nil
        case "rewritten": return ("This text changed. In its place there is now:", place.exact)
        case "removed": return ("This text was removed. It was next to:", place.exact)
        // A page can show something else (another month, a filter) without any change
        case _ where pageArtifact: return ("The page does not show this text as it was. Approximate place:", place.exact)
        default: return ("This text or the text around it changed. Approximate place:", place.exact)
        }
    }

    @ViewBuilder
    private func quote(_ text: String, heading: String? = nil) -> some View {
        if let showAnchor {
            Button(action: showAnchor) {
                QuotedPassage(text: text, heading: heading)
            }
            .buttonStyle(.plain)
            .accessibilityHint(pageArtifact ? Text("Shows the place in the page")
                               : artifact ? Text(String(localized: "Shows this slide", table: "Deck"))
                               : Text("Shows the place in the document"))
            .help(pageArtifact ? String(localized: "Show in Page")
                  : artifact ? "" : String(localized: "Show in Document"))
        } else {
            QuotedPassage(text: text, heading: heading)
        }
    }

    var body: some View {
        let missing = pageArtifact ? thread.place == .missing : !artifact && thread.anchor != nil && located == false
        let note = placeNote
        VStack(alignment: .leading, spacing: Design.Space.s12) {
            HStack(alignment: .firstTextBaseline, spacing: Design.Space.s8) {
                Text(thread.state == "open" ? thread.id : "\(thread.id) · \(String(localized: "resolved"))")
                    .font(Design.Text.pill)
                    .foregroundStyle(Color.textSecondary)
                Spacer(minLength: 0)
                Text(Stamp.short(thread.created))
                    .font(Design.Text.metadata)
                    .foregroundStyle(Color.textSecondary)
            }
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                if let anchor = thread.anchor {
                    quote(anchor.exact, heading: quoteHeading)
                    if let note {
                        Text(note.label).font(.caption).foregroundStyle(Color.textSecondary)
                        quote(note.quote)
                    } else if missing {
                        let label: LocalizedStringKey = pageArtifact
                            ? "This text could not be recognized for certain on the page as it shows now."
                            : "text no longer in the document"
                        Text(label).font(.caption).foregroundStyle(Color.warning)
                    }
                } else if artifact {
                    Text("on the whole artifact").font(.caption).foregroundStyle(Color.textSecondary)
                } else {
                    Text("on the whole document").font(.caption).foregroundStyle(Color.textSecondary)
                }
                if thread.docChanged, note == nil, !missing {
                    Text(artifact ? "the artifact changed since this comment" : "the document changed since this comment")
                        .font(.caption).foregroundStyle(Color.textSecondary)
                }
            }
            ForEach(thread.posts) { post in
                let store = docs as? DocumentsStore
                PostView(post: post, instance: store?.instance ?? (docs as? ArtifactsStore)?.instance,
                         from: store == nil ? nil : thread.doc)
                // The operator's own suggestions too: the instance decides them, and so may he.
                if store != nil || docs == nil {
                    ForEach(post.suggestions) { suggestion in
                        let item = SuggestionItem(pid: post.pid, n: suggestion.n)
                        SuggestionCard(suggestion: suggestion, item: item, path: thread.doc, docs: store,
                                       writable: !archived)
                            .id(item)
                    }
                }
            }
            if !thread.unsectioned.isEmpty {
                Text("answered in the chat, without a section").font(.caption).foregroundStyle(Color.textSecondary)
            }
            if let docs {
                if !archived { actions(docs) }
                ForEach(docs.outbox.items.filter(belongsToThread)) { item in
                    OutgoingCommentView(item: item, outbox: docs.outbox)
                }
            }
        }
        .padding(Design.Space.s12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .elevatedBlock()
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Comment thread \(thread.id)")
    }

    private func belongsToThread(_ item: OutgoingComment) -> Bool {
        switch item.kind {
        case .newThread:
            return false
        case .reply(let id):
            // Once the server's copy is read back it shows instead, even after a failed answer (written, then lost)
            return id == thread.id && !thread.posts.contains { $0.pid == item.pid }
        case .edit(let pid):
            guard case .failed = item.state else { return false }
            return thread.posts.contains { $0.pid == pid }
        }
    }

    private func actions(_ docs: any CommentWriting) -> some View {
        HStack(spacing: Design.Space.s12) {
            if let first = unsent.first {
                Button("Send") { Task { await docs.sendPost(pid: first.pid, when: .now) } }.compactPrimary()
            } else {
                HStack(spacing: Design.Space.s4) {
                    Button("Reply", action: reply).compactPrimary()
                    if let dictateReply {
                        Button(action: dictateReply) { Image(systemName: "mic") }
                            .compactPrimary()
                            .accessibilityLabel("Dictate a reply")
                            .help("Reply by dictating")
                    }
                }
            }
            Spacer(minLength: 0)
            // Resolve one click away, as a word processor's ✓ on a comment (Reopen the same way once resolved).
            Button {
                Task { await docs.setState(thread: thread.id, resolved: thread.state == "open") }
            } label: {
                Image(systemName: thread.state == "open" ? "checkmark.circle" : "arrow.uturn.backward.circle")
                    .foregroundStyle(thread.state == "open" ? Color.brand : Color.textSecondary)
                    .frame(width: 32, height: 28)
                    .contentShape(Rectangle().inset(by: -6))
            }
            .buttonStyle(.plain)
            .accessibilityLabel(thread.state == "open" ? "Resolve" : "Reopen")
            .help(thread.state == "open" ? "Resolve" : "Reopen")
            // What is left in the menu is about posts not sent yet: with none, there is no menu.
            if !unsent.isEmpty {
            Menu {
                ForEach(unsent) { post in
                    if unsent.count > 1 {
                        Section(String(post.text.prefix(40))) { postActions(post, docs: docs) }
                    } else {
                        postActions(post, docs: docs)
                    }
                }
                if !unsent.isEmpty {
                    Divider()
                    Button(action: reply) { Label("Reply", systemImage: "arrowshape.turn.up.left") }
                    if let dictateReply {
                        Button(action: dictateReply) { Label("Reply by Dictating", systemImage: "mic") }
                    }
                }
            } label: {
                // Drawn at the row's height, as the footers are; the shape keeps the 44 pt target.
                Image(systemName: "ellipsis")
                    .foregroundStyle(Color.textSecondary)
                    .frame(width: 44, height: 28, alignment: .trailing)   // in line with the card's time above it
                    .contentShape(Rectangle().inset(by: -8))
            }
            .iconMenu()
            .accessibilityLabel("Comment actions")
            }
        }
        .confirmationDialog("Delete this comment?",
                            isPresented: Binding(get: { deleting != nil }, set: { if !$0 { deleting = nil } }),
                            presenting: deleting) { post in
            Button("Delete", role: .destructive) { Task { await docs.deletePost(pid: post.pid) } }
        }
    }

    /// What the menu holds for a post not sent yet. The first one's Send is the primary button.
    @ViewBuilder
    private func postActions(_ post: CommentPost, docs: any CommentWriting) -> some View {
        if post.pid != unsent.first?.pid {
            Button { Task { await docs.sendPost(pid: post.pid, when: .now) } } label: {
                Label("Send", systemImage: "paperplane")
            }
        }
        Button { Task { await docs.sendPost(pid: post.pid, when: .cycle) } } label: {
            Label("Next cycle", systemImage: "moon")
        }
        Button { edit(post) } label: { Label("Edit", systemImage: "pencil") }
        Button(role: .destructive) { deleting = post } label: { Label("Delete", systemImage: "trash") }
    }
}

extension CommentPost {
    fileprivate var mineUnsent: Bool { unsent && by == "operator" }
}

extension CommentOutbox {
    /// New threads for this target not read back from the server yet: once its copy is there (also after a failed
    /// answer, the write done and the answer lost), that copy shows instead, never both.
    func newThreads(target: String, threads: [CommentThread]) -> [OutgoingComment] {
        items.filter { item in
            guard case .newThread(_, let itemTarget) = item.kind, itemTarget == target else { return false }
            return !threads.contains { thread in thread.posts.contains { $0.pid == item.pid } }
        }
    }
}

/// A comment on its way: shown at once when the composer closes, with "Sending…" until the server's copy replaces it,
/// or why it failed, its text kept, with Retry (the same post id: the server writes it once) and Discard.
struct OutgoingCommentView: View {
    let item: OutgoingComment
    let outbox: CommentOutbox

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            if case .newThread(let anchor?, _) = item.kind {
                QuotedPassage(text: anchor.exact)
            }
            Text(item.text).foregroundStyle(Color.textPrimary)
            switch item.state {
            case .sending:
                HStack(spacing: Design.Space.s8) {
                    ProgressView().controlSize(.small)
                    Text("Sending…").font(.footnote).foregroundStyle(Color.textSecondary)
                }
            case .failed(let message):
                Text(message).font(.footnote).foregroundStyle(Color.danger)
                HStack(spacing: Design.Space.s12) {
                    Button("Retry") { outbox.retry(item.pid) }.compactPrimary()
                    Button("Discard", role: .destructive) { outbox.discard(item.pid) }
                        .buttonStyle(.plain).font(.subheadline).foregroundStyle(Color.danger)
                }
            }
        }
        .padding(Design.Space.s12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .elevatedBlock()
        .accessibilityElement(children: .contain)
    }
}

/// The text a comment is on: a quiet quote with the same accent the page's highlight has.
struct QuotedPassage: View {
    let text: String
    var heading: String? = nil

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            if let heading {
                Text(heading).font(Design.Text.pill)
            }
            Text(text)
                .font(.callout)
                .lineLimit(4)
        }
        .foregroundStyle(Color.textSecondary)
        .padding(.leading, Design.Space.s12)
        .overlay(alignment: .leading) { AccentBar() }
        .accessibilityElement(children: .combine)
    }
}

extension EnvironmentValues {
    @Entry var looseCommentPlaces: Set<String> = []
    @Entry var openCommentDocument: (@MainActor @Sendable (String) -> Void)? = nil
}

/// One post: who, when, how it went, its Markdown.
struct PostView: View {
    let post: CommentPost
    let instance: String?
    let from: String?
    @Environment(ChatScreenModel.self) private var screen: ChatScreenModel?
    @Environment(InstancesStore.self) private var instances: InstancesStore?
    @Environment(FilePreview.self) private var preview: FilePreview?
    @Environment(\.openCommentDocument) private var openDocument

    var status: String? {
        if post.mineUnsent { return String(localized: "not sent") }
        if let sent = post.sent {
            if sent.hasPrefix("inbox/") { return String(localized: "for its next cycle") }
            if sent.hasPrefix("message:") { return String(localized: "in a message") }
            return String(localized: "sent in the chat")
        }
        if post.seen != nil { return String(localized: "answered from its copy") }
        return nil
    }

    private var author: Text {
        Text(post.by == "operator" ? String(localized: "You") : post.by)
            .font(Design.Text.pill)
            .foregroundStyle(Color.textPrimary)
    }

    private var time: Text {
        Text(Stamp.short(post.ts))
            .font(Design.Text.metadata)
            .foregroundStyle(Color.textSecondary)
    }

    private var state: Text {
        Text(status.map { " · \($0)" } ?? "")
            .font(Design.Text.metadata)
            .foregroundStyle(post.mineUnsent ? Color.warning : Color.textSecondary)
    }

    private var opener: (@MainActor @Sendable (String) -> Void)? {
        if let openDocument { return openDocument }
        if let screen { return { path in screen.openLinked(path) } }
        return nil
    }

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            // One Text, so at the largest sizes it wraps as a line rather than as columns.
            Text("\(author) \(time)\(state)")
            if !post.text.isEmpty {
                MarkdownText(source: post.text)
                    .environment(\.openURL, ChatLink.action(instance: instance, from: from, client: instances?.client,
                                                       preview: preview, open: opener))
            }
        }
        .accessibilityElement(children: .contain)
    }
}

private struct SuggestionCard: View {
    let suggestion: DocumentSuggestion
    let item: SuggestionItem
    let path: String
    let docs: DocumentsStore?
    let writable: Bool

    private var diff: AttributedString {
        var before = ""
        return suggestion.diff.reduce(into: AttributedString()) { result, part in
            if before == "-", part.op == "+" { result += AttributedString("\u{2009}") }
            before = part.op
            var text = AttributedString(part.text)
            switch part.op {
            case "-": text.mergeAttributes(ChangeLook.removed)
            case "+": text.mergeAttributes(ChangeLook.added)
            default:
                break
            }
            result += text
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            Text(diff)
                .foregroundStyle(Color.textPrimary)             // the words that stay: a change has its own colour
                .accessibilityLabel(suggestion.new.isEmpty
                                    ? Text("Replace \(suggestion.old) with nothing")
                                    : Text("Replace \(suggestion.old) with \(suggestion.new)"))
            switch suggestion.state {
            case "open":
                if !suggestion.applies {
                    Text("The text has changed: ask for it again")
                        .font(.footnote).foregroundStyle(Color.warning)
                }
                if writable, let docs {
                    ViewThatFits(in: .horizontal) {
                        HStack(spacing: Design.Space.s12) { actions }
                        VStack(alignment: .leading, spacing: Design.Space.s8) { actions }
                    }
                    .disabled(docs.loading)
                }
            case "accepted":
                Text("Accepted").font(.footnote).foregroundStyle(Color.textSecondary)
            case "rejected":
                Text("Rejected").font(.footnote).foregroundStyle(Color.textSecondary)
            default:
                EmptyView()
            }
        }
        .padding(Design.Space.s12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.canvas, in: .rect(cornerRadius: Design.Radius.card))
        .accessibilityElement(children: .contain)
    }

    @ViewBuilder
    private var actions: some View {
        if suggestion.applies {
            Button("Accept") { decide(.accept) }.compactPrimary()
        }
        Button("Reject") { decide(.reject) }.buttonStyle(.bordered).controlSize(.small)
    }

    private func decide(_ action: SuggestionAction) {
        Task { await docs?.decideSuggestions(path: path, items: [item], action: action) }
    }
}

/// The threads on a tapped passage, shown over the document so the reading place stays.
struct CommentThreadsSheet: View {
    let ids: [String]
    let threads: [CommentThread]
    let locations: [String: NSRange]?
    let archived: Bool
    var showQuote: (String) -> Void
    @Environment(DocumentsStore.self) private var docs
    @Environment(\.dismiss) private var dismiss
    @State private var composing: CommentDraft?
    @State private var preview = FilePreview()

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: Design.Space.s12) {
                    ForEach(threads.filter { ids.contains($0.id) }) { thread in
                        let located = locations.map { $0[thread.id] != nil }
                        let show: (() -> Void)? = thread.state == "open" && located == true
                            ? { showQuote(thread.id) } : nil
                        CommentThreadView(thread: thread, located: located, docs: docs,
                                          reply: { reply(to: thread.id, dictate: false) },
                                          dictateReply: { reply(to: thread.id, dictate: true) },
                                          edit: { post in composing = CommentDraft(editing: post) },
                                          showAnchor: show, documentArchived: archived)
                    }
                }
                .readingColumn()
                .padding(.vertical, Design.Space.s8)
            }
            .background(Color.canvas.ignoresSafeArea())
            .uxScreen("comments")
            .navigationTitle(ids.count == 1 ? "Comment" : "Comments")
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Done") { dismiss() } }
            }
            .safeAreaBar(edge: .bottom) {
                if let error = docs.error { DocumentStatus(text: error.message, color: Color.danger) }
            }
        }
        .environment(preview)
        .filePreview(preview)
        .sheetFrame()
        .presentationDetents([.medium, .large])
        #if os(macOS)
        // Closing this sheet would also close the comment composer above it.
        .presentationPreventsAppTermination(composing == nil ? nil : true)
        #endif
        .sheet(item: $composing) { draft in
            CommentComposer(draft: draft, docs: docs, target: docs.open?.path)
        }
    }

    /// A reply in `thread`, dictating at once when 🎙 asked for it.
    private func reply(to thread: String, dictate: Bool) {
        var draft = CommentDraft(thread: thread)
        draft.dictates = dictate
        composing = draft
    }
}

/// Writing a comment: its text and how it goes — now (the default: a message of its own, or an interjection while it
/// replies), in its next cycle, or not at all (it can read it); editing an unsent post saves it as a note.
struct CommentComposer: View {
    let draft: CommentDraft
    /// Where it writes: the document's store, or the artifact's.
    let docs: any CommentWriting
    let target: String?
    @Environment(ChatScreenModel.self) private var screen: ChatScreenModel?
    @Environment(\.dismiss) private var dismiss
    @State private var entry = Entry()
    @Environment(\.dynamicTypeSize) private var typeSize
    @State private var sending = CommentDelivery.now
    @State private var dictation = FieldDictation()
    @FocusState private var focused: Bool
    #if os(iOS)
    /// A line of the text.
    @ScaledMetric(relativeTo: .body) private var line: CGFloat = 22
    @State private var focusRequest = 0
    #endif

    /// What is written, kept until it is sent even when the sheet goes first: Send may be waiting for dictation's last words.
    @MainActor @Observable
    final class Entry {
        var text = ""
        /// Sent once: a second tap or ⌘↩ before the sheet is gone would post it twice (each with its own post id).
        var submitted = false
        /// Send found that dictation had heard nothing: the first one says so, the next sends what is written.
        var heardNothing = false
        /// Not on screen: it comes back from under something that covered it, or it was closed.
        @ObservationIgnored var gone = false
        @ObservationIgnored var started = false
    }

    private var text: String { entry.text }
    private var submitted: Bool { entry.submitted }

    private var instance: String {
        (docs as? DocumentsStore)?.instance ?? screen?.instance ?? (docs as? ArtifactsStore)?.instance ?? ""
    }

    private var title: String {
        if draft.editing != nil { return String(localized: "Edit comment") }
        if draft.thread != nil { return String(localized: "Reply") }
        if draft.onArtifact { return String(localized: "Comment") }      // its quote, or a line saying it is on all of it
        return draft.anchor == nil ? String(localized: "Comment on the document") : String(localized: "Comment")
    }

    private var action: String {
        if draft.editing != nil { return String(localized: "Save note") }
        switch sending {
        case .now: return String(localized: "Send comment")
        case .cycle: return String(localized: "Send for its next cycle")
        case .keep: return String(localized: "Save without sending")
        }
    }

    private var empty: Bool { text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }

    var body: some View {
        #if os(macOS)
        // A compact sheet sized to what it holds (no scroll view, no minimum height): its title in line with the
        // fields, the field growing as it is written, the actions at its foot.
        VStack(alignment: .leading, spacing: 0) {
            Text(title)
                .font(.headline)
                .foregroundStyle(Color.textPrimary)
                .accessibilityAddTraits(.isHeader)
                .padding(.top, Design.Space.s16)
                .padding(.bottom, Design.Space.s12)
            fields
            SheetFooter {
                Button("Cancel", action: cancel).keyboardShortcut(.cancelAction)
                sendButton.compactPrimary()
            }
            .background { sendShortcut }
            .padding(.horizontal, -Design.Space.gutter)
            .padding(.top, Design.Space.s4)
        }
        .padding(.horizontal, Design.Space.gutter)
        .frame(width: 540)
        .fixedSize(horizontal: false, vertical: true)
        .uxScreen("comment.compose")
        .background(Color.canvas)
        .onAppear(perform: start)
        .onAppear { entry.gone = false }
        .onDisappear { entry.gone = true }
        .staysThroughQuit()
        #else
        NavigationStack {
            ScrollView {
                fields
                    .readingColumn()
                    .padding(.vertical, Design.Space.s8)
            }
            .scrollBounceBehavior(.basedOnSize)
            .background(Color.canvas.ignoresSafeArea())
            .uxScreen("comment.compose")
            .navigationTitle(title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel", action: cancel) }
                ToolbarItem(placement: .confirmationAction) { sendButton }
            }
            .background { sendShortcut }
            .onAppear(perform: start)
        }
        .presentationDetents([.medium, .large])
        .onAppear { entry.gone = false }
        .onDisappear { entry.gone = true }
        #endif
    }

    /// The passage, the field and where it goes: the same on every platform.
    private var fields: some View {
        VStack(alignment: .leading, spacing: Design.Space.s16) {
            if let anchor = draft.anchor { QuotedPassage(text: anchor.exact, heading: draft.quoteHeading) }
            if draft.onArtifact && draft.anchor == nil {
                Text("On the whole artifact: say which part you mean, or select it in the page first.")
                    .font(.footnote).foregroundStyle(Color.textSecondary)
            }
            HStack(alignment: .bottom, spacing: Design.Space.s4) {
                field
                DictateButton(dictation, text: $entry.text, instance: instance, startsAtOnce: draft.dictates)
            }
                .padding(Design.Space.s12)
                .elevatedBlock()
                .overlay {
                    // One ring of its own, in the accent while it has the focus (the Mac's bezel drew a second
                    // frame inside the block).
                    RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous)
                        .strokeBorder(focused ? Color.brand.opacity(0.8) : Color.hairline, lineWidth: focused ? 1.5 : 1)
                }
                .contentShape(Rectangle())
                .onTapGesture(perform: focus)
                .disabled(submitted)
                .onChange(of: text) { entry.heardNothing = false }
                .onChange(of: dictation.phase) { _, phase in if phase == .starting { entry.heardNothing = false } }
            if entry.heardNothing {
                Text(empty ? "I heard nothing. Dictate again, or write your comment."
                     : "I heard nothing, so the comment was not sent. Dictate again, or send it as it is.",
                     tableName: "PageMessage")
                    .font(.footnote).foregroundStyle(Color.danger)
            }
            if draft.editing == nil {
                #if os(macOS)
                // One row, as a Mac form lays a labelled control out: the Mac's segments keep their own width.
                HStack(spacing: Design.Space.s12) {
                    sendLabel
                    delivery.fixedSize()
                    Spacer(minLength: 0)
                }
                #else
                VStack(alignment: .leading, spacing: Design.Space.s8) {
                    sendLabel
                    delivery
                }
                #endif
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// The comment's text, 5 lines tall at first and growing to 12 as it is written. Return sends and Option-Return is a
    /// new line, as in the chat; on the on-screen keyboard Return is a new line. A text view on both: a text field's
    /// Return ends the editing, and what is typed next is lost or replaces the whole text.
    @ViewBuilder
    private var field: some View {
        #if os(macOS)
        // The text, hidden, sizes the box the editor fills: a text view has no height of its own.
        Text(text + "\n")
            .font(.body)
            .padding(.horizontal, 5)                                  // the text view's line fragment padding
            .hidden()
            .frame(maxWidth: .infinity, minHeight: 92, maxHeight: 216, alignment: .topLeading)
            .overlay {
                TextEditor(text: $entry.text)
                    .font(.body)
                    .foregroundStyle(Color.textPrimary)
                    .scrollContentBackground(.hidden)
                    .focused($focused)
                    .returnSends(submitIfAny)
                    .accessibilityLabel("Your comment")
            }
            .overlay(alignment: .topLeading) {
                if text.isEmpty {
                    Text("Your comment")
                        .font(.body)
                        .foregroundStyle(Color.textTertiary)
                        .padding(.horizontal, 5)
                        .allowsHitTesting(false)
                        .accessibilityHidden(true)                  // the editor's own label says it
                }
            }
        #else
        ReplyField(placeholder: "Your comment", text: $entry.text, minHeight: line * 5, maxHeight: line * 12,
                   focusRequest: focusRequest, send: submitIfAny)
            .focused($focused)
        #endif
    }

    private var sendLabel: some View {
        Text("Send to \(instance)")
            .font(Design.Text.pill)
            .foregroundStyle(Color.textSecondary)
    }

    /// Sends (or saves) the comment.
    private var sendButton: some View {
        Button(action) { submit() }
            .disabled(submitted || (empty && !dictation.hasPendingAudio))
            .help(String(localized: "\(action) (↩)"))
    }

    /// ⌘↩, on the Mac and with a keyboard on iPad: sends as the button does, and takes the key even while there is
    /// nothing to send. A disabled button lets it through to the menu bar, where Chat → Send sent the chat's own draft.
    private var sendShortcut: some View {
        Button("") {
            #if os(macOS)
            if NSApp.keyRepeats { return }
            #endif
            submitIfAny()
        }
            .keyboardShortcut(.return, modifiers: .command)
            .opacity(0)
            .frame(width: 0, height: 0)
            .accessibilityHidden(true)
    }

    private func submitIfAny() {
        if !empty || dictation.hasPendingAudio { submit() }
    }

    private func start() {
        if !entry.started, let editing = draft.editing { entry.text = editing.text }
        entry.started = true
        focus()
    }

    private func focus() {
        focused = true
        #if os(iOS)
        focusRequest += 1
        #endif
    }

    /// Also when Send is waiting for dictation's last words: nothing goes after it.
    private func cancel() {
        entry.submitted = false
        dictation.stopNow()
        dismiss()
    }

    /// The three ways it can go, side by side; a menu at accessibility sizes, where the segments would cut their words.
    @ViewBuilder
    private var delivery: some View {
        let picker = Picker("Send", selection: $sending) {
            Text("now").tag(CommentDelivery.now)
            Text("in its next cycle").tag(CommentDelivery.cycle)
            Text("don't send").tag(CommentDelivery.keep)
        }
        .labelsHidden()
        if typeSize.isAccessibilitySize {
            picker.pickerStyle(.menu)
        } else {
            picker.pickerStyle(.segmented)
        }
    }

    /// Hand off the draft before dismissing. The outbox keeps the same post ID on retry.
    private func submit() {
        guard !submitted else { return }
        let dictating = dictation.phase != .idle
        if dictating { dictation.hold($entry.text) }
        entry.submitted = true
        entry.heardNothing = false
        // At once: an iPhone accepts its suggestion for the last words when the field is disabled.
        guard dictating else { return submitFinished() }
        Task {
            let finished = await dictation.finishForSend(timeout: .seconds(4))
            guard submitted else { return }                     // cancelled
            let heard = !dictating || finished && dictation.wroteWords
            // Swiped away, the comment still goes: Send was pressed, and nobody can press it again. Only Cancel stops it.
            guard !empty, heard || entry.gone else {
                entry.heardNothing = !heard
                entry.submitted = false
                return
            }
            submitFinished()
        }
    }

    private func submitFinished() {
        let kind: OutgoingComment.Kind
        if let post = draft.editing {
            kind = .edit(pid: post.pid)
        } else if let thread = draft.thread {
            kind = .reply(thread: thread)
        } else {
            kind = .newThread(anchor: draft.anchor, target: target)
        }
        let item = OutgoingComment(pid: APIClient.newPid(), kind: kind, text: text,
                                   send: draft.editing == nil ? sending : .keep)
        // The store is held until the write ends: a pop out's own store may close meanwhile.
        docs.outbox.submit(item) { [docs] in
            let ok: Bool
            switch item.kind {
            case .edit(let pid):
                ok = await docs.edit(pid: pid, text: item.text)
            case .reply(let thread):
                ok = await docs.reply(thread: thread, text: item.text, send: item.send, pid: item.pid)
            case .newThread(let anchor, let target):
                let openTarget = (docs as? DocumentsStore)?.open?.path ?? (docs as? ArtifactsStore)?.open?.slug
                guard let target, openTarget == target else {
                    return (false, String(localized: "Not sent: open it again to retry."))
                }
                ok = await docs.comment(anchor: anchor, text: item.text, send: item.send, pid: item.pid)
            }
            return (ok, docs.error?.message)          // a failed write always says why in `error`
        }
        if !entry.gone { dismiss() }
    }
}
