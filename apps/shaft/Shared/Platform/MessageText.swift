import SHAFTKit
import SwiftUI

// The platform seam of a message's text in the feed. iOS draws it with MarkdownUI (MarkdownText, OperatorTextView) and
// selects through the long-press menu's Select text; the Mac draws it in AppKit text views that select natively,
// in place, with ↩ Reply / + Quote on the selection (macOS/MessageTextView.swift).

/// What a message's menu offers: its whole Markdown source (Copy, Reply), and its thumbs where they apply. The
/// `messageMenu` modifier puts it in the environment of the message's text, whose own menu (the Mac's right-click
/// on the text view) draws from it.
struct MessageMenuContext {
    var source: String
    var rating: Rating?
    var k: Int?
    var file: String?
    var rateable: Bool
    var cancel: (() -> Void)? = nil
    var key: String? = nil
    var reactionItem: FeedItem? = nil
}

/// A message's text shown outside its chat (Unread): what ↩ Reply, + Quote and their 🎙 do there, and where a link to a
/// document goes, since no chat screen is in the environment to take them.
struct QuoteInPlace {
    var instance: String
    /// The conversation takes an answer: false once its thread has ended, where only its links work.
    var canReply = true
    /// A card already waits in that chat's draft: a selection is quoted with + Quote rather than ↩ Reply.
    var hasQuotes: () -> Bool
    /// The selected text, and whether its answer starts dictating at once.
    var quote: (_ text: String, _ dictate: Bool) -> Void
    /// The whole message (the right-click's Reply to message).
    var reply: (_ source: String, _ dictate: Bool) -> Void
    var openDocument: (_ path: String) -> Void
}

extension EnvironmentValues {
    @Entry var messageMenu: MessageMenuContext? = nil
    @Entry var quoteInPlace: QuoteInPlace? = nil
    /// Where the text is from when it is not a message ("From your plans"): a selection quoted in place says so.
    @Entry var quoteSource = ""
}

#if os(iOS)

/// An answer or a message the instance sent: rendered Markdown.
struct MessageMarkdown: View {
    let source: String
    @Environment(ChatScreenModel.self) private var screen
    @Environment(InstancesStore.self) private var instances: InstancesStore?
    @Environment(FilePreview.self) private var preview: FilePreview?

    var body: some View {
        MarkdownText(source: source)
            .environment(\.openURL, ChatLink.action(instance: screen.instance, client: instances?.client,
                                               preview: preview) { screen.openDocument($0) })
    }
}

/// The operator's own message: its quotes, code and plain text.
struct MessageOperatorText: View {
    let text: String

    var body: some View {
        OperatorTextView(text: text)
    }
}

#endif
