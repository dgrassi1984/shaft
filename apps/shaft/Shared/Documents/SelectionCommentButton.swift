import SHAFTKit
import SwiftUI
import WebKit

/// Text selected in a web page (an artifact's, or a document's in the pop out's editor) and where its last line ends on
/// screen, in the web view's own points: what the page's script reports (artifacts.SELECTION_JS, the editor's
/// `selection` message), for 💬 Comment beside it. On the Mac the button floats under the selection; on iPhone and iPad
/// the selection's own menu (Copy, Look Up…) offers Comment and Dictate Comment (`CommentMenuWebView`), and
/// `end` stays nil.
struct PageSelection: Equatable {
    var anchor: CommentAnchor
    var end: CGRect?

    /// The page's `rect` ([x, y, w, h] in its visible viewport's points) as numbers; nil when it sent none (an older
    /// supervisor or editor) or something else.
    nonisolated static func numbers(_ raw: Any?) -> [Double]? {
        guard let values = raw as? [NSNumber], values.count == 4 else { return nil }
        return values.map(\.doubleValue)
    }

    /// That rectangle at the web view's zoom, in its points; nil unless it is one, and on iOS (see above).
    static func end(_ numbers: [Double]?, zoom: CGFloat) -> CGRect? {
        #if os(iOS)
        return nil
        #else
        guard let numbers, numbers.count == 4, numbers.allSatisfy(\.isFinite), numbers[2] >= 0, numbers[3] >= 0
        else { return nil }
        let scale = zoom > 0 ? zoom : 1
        return CGRect(x: numbers[0] * scale, y: numbers[1] * scale, width: numbers[2] * scale, height: numbers[3] * scale)
        #endif
    }
}

#if os(iOS)
/// A web view whose text selection menu offers Comment and Dictate Comment on an artifact page or in the document editor.
final class CommentMenuWebView: WKWebView {
    var comment: (() -> Void)?
    var selectionActionTitle: String?
    var dictateComment: (() -> Void)?

    override func buildMenu(with builder: any UIMenuBuilder) {
        super.buildMenu(with: builder)
        guard let comment else { return }
        let item = UIAction(title: selectionActionTitle ?? String(localized: "Comment"),
                            image: UIImage(systemName: selectionActionTitle == nil ? "text.bubble" : "quote")) { _ in
            comment()
        }
        var items = [item]
        if let dictateComment {
            items.append(UIAction(title: String(localized: "Dictate Comment"), image: UIImage(systemName: "mic")) { _ in
                dictateComment()
            })
        }
        builder.insertChild(UIMenu(options: .displayInline, children: items), atStartOfMenu: .root)
    }
}
#endif

extension View {
    /// Comment and optional dictation float under the selection's end (in this view's points), or above it where
    /// they would leave the view. They disappear when the end scrolls out of sight.
    func selectionCommentButton(at end: CGRect?, action: @escaping () -> Void,
                                dictate: (() -> Void)? = nil) -> some View {
        overlay(alignment: .topLeading) {
            if let end {
                SelectionCommentButton(end: end, action: action, dictate: dictate)
            }
        }
    }
}

struct SelectionCommentButton: View {
    let end: CGRect
    let action: () -> Void
    let dictate: (() -> Void)?
    @State private var size: CGSize?

    var body: some View {
        GeometryReader { proxy in
            let size = self.size ?? CGSize(width: dictate == nil ? 96 : 128, height: 28)
            if let origin = Self.origin(at: end, size: size, in: proxy.size) {
                HStack(spacing: Design.Space.s4) {
                    Button(action: action) {
                        Text("Comment")
                            .font(.footnote.weight(.medium))
                            .foregroundStyle(Color.onAccent)
                            .padding(.horizontal, Design.Space.s12)
                            .padding(.vertical, 5)
                            .background(Color.brand, in: .capsule)
                            .shadow(color: .black.opacity(0.18), radius: 3, y: 1)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("Comment")
                    .accessibilityHint("Comments on the selected text")
                    .help("Comment on the selection")

                    if let dictate {
                        Button(action: dictate) {
                            Image(systemName: "mic")
                                .font(.footnote.weight(.medium))
                                .foregroundStyle(Color.onAccent)
                                .frame(width: 28, height: 28)
                                .background(Color.brand, in: .circle)
                                .shadow(color: .black.opacity(0.18), radius: 3, y: 1)
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("Dictate a comment")
                        .help("Comment on the selection by dictating")
                    }
                }
                .fixedSize()
                .onGeometryChange(for: CGSize.self) { $0.size } action: { self.size = $0 }
                .offset(x: origin.x, y: origin.y)
            }
        }
    }

    /// The position of the whole button row in the viewport.
    nonisolated static func origin(at end: CGRect, size: CGSize, in bounds: CGSize) -> CGPoint? {
        let gap: CGFloat = 4
        let below = end.maxY + gap
        let y = below + size.height <= bounds.height ? below : end.minY - gap - size.height
        guard end.maxY > 0, end.minY < bounds.height, end.maxX >= 0, end.minX <= bounds.width, y >= 0 else {
            return nil
        }
        let x = min(max(0, end.maxX - size.width / 2), max(0, bounds.width - size.width))
        return CGPoint(x: x, y: y)
    }
}
