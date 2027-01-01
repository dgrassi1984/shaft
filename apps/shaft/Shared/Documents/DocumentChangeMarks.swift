import MarkdownUI
import SHAFTKit
import SwiftUI

/// How a change reads wherever one is shown in place: what went is struck through, what came is underlined, so
/// neither is told by its colour alone.
enum ChangeLook {
    static var removed: AttributeContainer {
        var look = AttributeContainer()
        look.foregroundColor = .danger
        look.strikethroughStyle = .single
        return look
    }

    static var added: AttributeContainer {
        var look = AttributeContainer()
        look.foregroundColor = .codeString
        look.underlineStyle = .single
        return look
    }
}

/// A version of a document as its history shows it, with or without its changes. Worked out off the main actor
/// (`DocumentVersionText.of`), and cut in parts so that a long one draws only what is near the screen.
struct DocumentVersionText: Sendable, Equatable {
    var clean: [String]
    /// Nil when the changes could not be drawn in the text.
    var marked: [String]?
    var count = 0
    var unseen = false

    static func of(_ text: String, before: String?, labels: DocumentChanges.Labels) -> DocumentVersionText {
        let after = drawn(text)
        var out = DocumentVersionText(clean: DocumentChanges.pages(after))
        guard let before else { return out }
        guard let changes = DocumentChanges.marked(before: drawn(before), after: after, labels: labels) else { return out }
        out.marked = DocumentChanges.pages(changes.source)
        out.count = changes.count
        out.unseen = changes.unseen || changes.count == 0 || frontMatter(before) != frontMatter(text)
        return out
    }

    static func cleanPages(_ text: String) -> [String] {
        DocumentChanges.pages(drawn(text))
    }

    private static func drawn(_ text: String) -> String {
        TableColumns.aligned(AgentMarkdown.normalized(AgentMarkdown.documentBody(text)))
    }

    /// Drawn nowhere, so a change in it is only told.
    private static func frontMatter(_ text: String) -> Substring {
        text.dropLast(AgentMarkdown.documentBody(text).count)
    }
}

/// The document of a version, its parts one under the other.
struct DocumentVersionView: View {
    let pages: [String]
    let marked: Bool

    @Environment(\.openURL) private var openURL

    var body: some View {
        if marked {
            parts.environment(\.openURL, OpenURLAction { url in
                guard let mark = DocumentChanges.mark(in: url) else {
                    openURL(url)
                    return .handled
                }
                // An added link still goes where it says; any other mark is text.
                if mark.kind == .added, let target = mark.target.flatMap({ URL(string: $0) }) { openURL(target) }
                return .handled
            })
        } else {
            parts
        }
    }

    private var parts: some View {
        LazyVStack(alignment: .leading, spacing: Design.Text.paragraphSpacing) {
            ForEach(pages.indices, id: \.self) { index in
                MarkdownText(source: pages[index], theme: marked ? .changes : .shaft, prepared: true)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
    }
}

extension Theme {
    /// The chat's theme, reading the marks `DocumentChanges` writes.
    @MainActor fileprivate static let changes: Theme = {
        var theme = Theme.shaft
        theme.strikethrough = ChangeMark(unmarked: theme.strikethrough)
        return theme
    }()
}

/// A mark's look, over the reading colour its link would otherwise take away. A real strikethrough stays one.
private struct ChangeMark: TextStyle {
    let unmarked: any TextStyle

    func _collectAttributes(in attributes: inout AttributeContainer) {
        guard let mark = DocumentChanges.mark(in: attributes.link) else {
            return unmarked._collectAttributes(in: &attributes)
        }
        switch mark.kind {
        case .added:
            attributes.merge(ChangeLook.added)
            attributes.backgroundColor = Color.codeString.opacity(0.14)
            if mark.struck { unmarked._collectAttributes(in: &attributes) }
        case .removed:
            attributes.merge(ChangeLook.removed)
        case .note:
            attributes.foregroundColor = .codeString
        case .gone:
            attributes.foregroundColor = .danger
        }
    }
}
