import SHAFTKit
import SwiftUI
import WebKit

/// Text selected in a web page (an artifact's, or a document's in the pop out's editor) and where its last line ends on
/// screen, in the web view's own points: what the page's script reports (artifacts.SELECTION_JS, the editor's
/// `selection` message), for 💬 Comment beside it. On the Mac the button floats under the selection; on iPhone and iPad
/// the selection's own menu (Copy, Look Up…) would sit over it there, so Comment is that menu's first item instead
/// (`CommentMenuWebView`) and `end` stays nil.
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
/// A web view whose text selection menu starts with 💬 Comment while `comment` is set (an artifact's page, the
/// document pop out's editor), the way a long press on a pinned card offers Reply.
final class CommentMenuWebView: WKWebView {
    var comment: (() -> Void)?

    override func buildMenu(with builder: any UIMenuBuilder) {
        super.buildMenu(with: builder)
        guard let comment else { return }
        let item = UIAction(title: String(localized: "Comment"), image: UIImage(systemName: "text.bubble")) { _ in
            comment()
        }
        builder.insertChild(UIMenu(options: .displayInline, children: [item]), atStartOfMenu: .root)
    }
}
#endif

extension View {
    /// 💬 Comment floating just under the end of the selection (`end`, in this view's points), as the Mac's document text
    /// shows it (MessageTextView's SelectionReplyButton); above it where under it would leave the view, and nowhere while
    /// the end is scrolled out of sight.
    func selectionCommentButton(at end: CGRect?, action: @escaping () -> Void) -> some View {
        overlay(alignment: .topLeading) {
            if let end {
                SelectionCommentButton(end: end, action: action)
            }
        }
    }
}

private struct SelectionCommentButton: View {
    let end: CGRect
    let action: () -> Void
    @State private var size = CGSize(width: 96, height: 28)

    var body: some View {
        GeometryReader { proxy in
            let bounds = proxy.size
            let gap: CGFloat = 4
            let below = end.maxY + gap
            let y = below + size.height <= bounds.height ? below : end.minY - gap - size.height
            let x = min(max(0, end.maxX - size.width / 2), max(0, bounds.width - size.width))
            if end.maxY > 0, end.minY < bounds.height, end.maxX >= 0, end.minX <= bounds.width, y >= 0 {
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
                .fixedSize()
                .onGeometryChange(for: CGSize.self) { $0.size } action: { size = $0 }
                .offset(x: x, y: y)
                .accessibilityLabel("Comment")
                .accessibilityHint("Comments on the selected text")
                .help("Comment on the selection")
            }
        }
    }
}
