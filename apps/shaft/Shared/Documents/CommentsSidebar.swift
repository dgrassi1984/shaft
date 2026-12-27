import SHAFTKit
import SwiftUI

/// A thread whose passage the page scrolls to; `count` tells one ask from the next for the same thread.
struct DocumentReveal: Equatable {
    let thread: String
    let count: Int
}

/// A pop out's comments beside the document, as a word processor's margin: the open threads in the order of their
/// passages, then those without one, the resolved in their fold. A card's quoted passage scrolls the page to it (Mac); a
/// passage clicked in the page brings its card forward here (`focused`). Shown or hidden from the toolbar, kept.
struct CommentsSidebar: View {
    let doc: DocumentDetail
    let rendered: String
    let archived: Bool
    @Binding var focused: String?
    var reveal: (String) -> Void
    var reply: (String) -> Void
    var dictateReply: ((String) -> Void)? = nil
    var edit: (CommentPost) -> Void
    var commentWhole: () -> Void
    var dictateWhole: (() -> Void)? = nil
    @Environment(DocumentsStore.self) private var docs
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var showResolved = false

    /// Open threads by where their passage starts in the page; a thread whose passage is gone (or the whole document's)
    /// after them, newest last.
    private var open: [CommentThread] {
        let placed = doc.threads.filter { $0.state == "open" }.map { thread in
            (thread, thread.anchor.flatMap { Anchoring.locate($0, in: rendered)?.location })
        }
        return placed.sorted { a, b in
            switch (a.1, b.1) {
            case let (x?, y?): x < y
            case (.some, nil): true
            case (nil, .some): false
            case (nil, nil): a.0.created < b.0.created
            }
        }.map(\.0)
    }

    private var resolved: [CommentThread] { doc.threads.filter { $0.state != "open" } }

    var body: some View {
        let pending = docs.outbox.newThreads(target: doc.path, threads: doc.threads)
        ScrollViewReader { proxy in
            ScrollView {
                VStack(alignment: .leading, spacing: Design.Space.s12) {
                    HStack {
                        Text(open.isEmpty ? String(localized: "Comments")
                                          : String(localized: "Comments (\(open.count))"))
                            .font(.headline)
                            .foregroundStyle(Color.textPrimary)
                            .accessibilityAddTraits(.isHeader)
                        Spacer()
                        if !archived {
                            Button { commentWhole() } label: { Label("Comment", systemImage: "text.bubble") }
                                .labelStyle(.iconOnly)
                                .help("Comment on the whole document")
                            if let dictateWhole {
                                Button { dictateWhole() } label: { Label("Dictate a comment", systemImage: "mic") }
                                    .labelStyle(.iconOnly)
                                    .accessibilityLabel("Dictate a comment")
                                    .help("Comment on the whole document by dictating")
                            }
                        }
                    }
                    if let failure = docs.followFailure {
                        LoadWarnings(failure) { await docs.followDocument(doc.path) }
                    } else if open.isEmpty && resolved.isEmpty && pending.isEmpty {
                        Text(archived ? "No comments." : "No comments yet. Select text in the document to comment on it.")
                            .font(.subheadline)
                            .foregroundStyle(Color.textSecondary)
                    }
                    ForEach(pending) { OutgoingCommentView(item: $0, outbox: docs.outbox) }
                    ForEach(open) { thread in card(thread).id(thread.id) }
                    if !resolved.isEmpty {
                        DisclosureGroup(isExpanded: $showResolved.uxDisclosure()) {
                            VStack(spacing: Design.Space.s12) {
                                ForEach(resolved) { thread in card(thread).id(thread.id) }
                            }
                            .padding(.top, Design.Space.s8)
                        } label: {
                            Text("Resolved (\(resolved.count))").font(.subheadline).foregroundStyle(Color.textSecondary)
                        }
                        .tint(Color.textSecondary)
                    }
                }
                .padding(Design.Space.s12)
            }
            .onChange(of: focused) { _, thread in
                guard let thread else { return }
                if resolved.contains(where: { $0.id == thread }) { showResolved = true }
                withAnimation(reduceMotion ? nil : Design.Motion.spring) { proxy.scrollTo(thread, anchor: .top) }
            }
        }
        .uxScreen("comments")
        .background(Color.canvas)
    }

    private func card(_ thread: CommentThread) -> some View {
        let located = thread.state == "open" && thread.anchor.flatMap { Anchoring.locate($0, in: rendered) } != nil
        // The quoted passage is the way to it in the page (Mac): the page scrolls there and bounces it.
        #if os(macOS)
        let show: (() -> Void)? = located ? { reveal(thread.id) } : nil
        #else
        let show: (() -> Void)? = nil
        #endif
        let dictate: (() -> Void)?
        if let dictateReply { dictate = { dictateReply(thread.id) } } else { dictate = nil }
        return CommentThreadView(thread: thread, rendered: rendered, docs: docs,
                                 reply: { reply(thread.id) }, dictateReply: dictate,
                                 edit: edit, showAnchor: show, documentArchived: archived)
        .overlay {
            RoundedRectangle(cornerRadius: Design.Radius.card)
                .strokeBorder(focused == thread.id ? Color.accentColor : .clear, lineWidth: 2)
        }
    }
}
