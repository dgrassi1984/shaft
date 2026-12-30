import MarkdownUI
import SHAFTKit
import SwiftUI

/// A document as the chat draws Markdown, with its commented passages highlighted (`CommentHighlight`); a tap on one
/// opens its threads. Marking waits for nothing: the page shows the plain text until the marks arrive, and the two read
/// the same, so nothing moves. On the Mac it is drawn as a message is (MessageTextView), so its text selects in place:
/// Comment and dictation beside a selection (`comment`, nil in an earlier chat), with ↩ Reply in its right-click menu.
struct DocumentMarkdown: View {
    let doc: DocumentDetail
    let actions: DocumentActions
    var comment: ((CommentAnchor, Bool) -> Void)?
    var opens: ([String]) -> Void
    /// A place to scroll to in the Mac page.
    var reveal: DocumentReveal?
    /// The instance whose document this is: a link to another instance's web page is not opened as this one's.
    var instance: String? = nil
    /// ⌘F in the document: the Mac searches this text (its MessageTextView).
    var find: PageFind? = nil
    private struct Marks: Equatable {
        struct Thread: Equatable {
            let id: String
            let anchor: CommentAnchor?
            let place: CommentThread.Placement
        }

        let sha: String
        let threads: [Thread]
    }
    @State private var marked: (marks: Marks, source: String)?
    #if os(iOS)
    @Environment(InstancesStore.self) private var instances
    @Environment(FilePreview.self) private var preview
    #endif
    #if os(macOS)
    @State private var problem: String?
    #endif

    private var source: String {
        if let marked, marked.marks == marks { return marked.source }
        return AgentMarkdown.documentBody(doc.text)
    }

    /// What the marks depend on: the text, and which threads are open on what.
    private var marks: Marks {
        Marks(sha: doc.sha, threads: doc.threads.filter { $0.state == "open" }.map {
            Marks.Thread(id: $0.id, anchor: $0.anchor, place: $0.place)
        })
    }

    var body: some View {
        page
            .task(id: marks) {
                let (key, text, threads) = (marks, doc.text, doc.threads)
                let source = await Task.detached(priority: .userInitiated) {
                    let body = AgentMarkdown.documentBody(text)
                    return CommentHighlight.marked(TableColumns.aligned(AgentMarkdown.normalized(body)), threads: threads)
                }.value
                if !Task.isCancelled { marked = (key, source) }
            }
    }

    @ViewBuilder
    private var page: some View {
        #if os(macOS)
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            MessageTextView(source: source, markdown: true, document: MessageDocument(
                actions: actions,
                comment: comment.map { comment in
                    { shown, range, dictate in
                        let rendered = RenderedText.plain(AgentMarkdown.documentBody(doc.text))
                        if let anchor = DocumentSelection.anchor(selecting: range, in: shown, rendered: rendered) {
                            problem = nil
                            comment(anchor, dictate)
                        } else {
                            problem = String(localized: "That selection runs across parts of the page that cannot be commented as one: select within a paragraph, a list item or a table cell, or use Select text.")
                        }
                    }
                },
                opens: opens, reveal: marked?.marks == marks ? reveal : nil, path: doc.path, instance: instance, find: find))
            if let problem {
                Text(problem).font(.footnote).foregroundStyle(Color.warning)
            }
        }
        // Said for a moment, as a write's answer is: left up it outlived a comment made another way.
        .task(id: problem) {
            guard problem != nil else { return }
            try? await Task.sleep(for: .seconds(8))
            if !Task.isCancelled { problem = nil }
        }
        #else
        MarkdownText(source: source, theme: .document)
            .environment(\.fitDocumentTables, true)
            .environment(\.openURL, OpenURLAction { url in
                if let threads = CommentHighlight.threads(in: url) {
                    opens(threads)
                    return .handled
                }
                if Footnotes.number(in: url) != nil {
                    return .handled
                }
                let followed = ChatLink.follow(url, instance: instance, from: doc.path, client: instances.client,
                                               preview: preview, open: actions.openDocument)
                return followed ? .handled : .discarded
            })
        #endif
    }
}

extension Theme {
    /// The chat's theme, reading a document's marks. `CommentHighlight` marks a passage as a strikethrough in a link of
    /// its own, the one place a text style can see which link it is in; a real strikethrough stays one.
    @MainActor fileprivate static let document: Theme = {
        var theme = Theme.shaft
        theme.strikethrough = CommentMark(unmarked: theme.strikethrough)
        theme.code = CommentMark(unmarked: theme.code, keepsStyle: true)
        return theme
    }()
}

/// A passage's soft highlight, with the reading colour the link would otherwise take away.
private struct CommentMark: TextStyle {
    let unmarked: any TextStyle
    var keepsStyle = false

    func _collectAttributes(in attributes: inout AttributeContainer) {
        let marked = CommentHighlight.threads(in: attributes.link) != nil
        if !marked || keepsStyle { unmarked._collectAttributes(in: &attributes) }
        if marked {
            attributes.foregroundColor = .textPrimary
            if CommentHighlight.isLoose(attributes.link) {
                attributes.backgroundColor = nil
                attributes.underlineStyle = .init(pattern: .dot, color: .textSecondary)
            } else {
                attributes.backgroundColor = .passage
            }
        }
    }
}
