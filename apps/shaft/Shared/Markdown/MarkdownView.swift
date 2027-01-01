import MarkdownUI
import SHAFTKit
import SwiftUI
#if os(iOS)
import UIKit
#endif

/// An answer, a message or a document, rendered: GFM on the feed's type and tokens (spec §2.2, §3), with tables that
/// fit the page in documents and scroll sideways in chat, task lists with a checkbox before the text, and code blocks with their
/// language, syntax colours and a Copy in a header that stays put while the code scrolls.
/// Agent bullets, lines of points and sequential numbered sections are normalized only for drawing.
struct MarkdownText: View {
    let source: String
    var theme: Theme = .shaft
    /// The source is already what is drawn (`AgentMarkdown`, `TableColumns`): a mark in it must stay where it is.
    var prepared = false
    private var style = ReadingStyle()
    /// A reply still arriving: nothing here may cost a frame per token, so its code stays plain and its tables as sent.
    @Environment(\.markdownStreaming) private var streaming
    /// A document pop out's zoom, over the reading size.
    @Environment(\.documentZoom) private var zoom

    private var scale: CGFloat {
        #if os(macOS)
        style.size.scale * zoom
        #else
        zoom
        #endif
    }

    private var drawn: String {
        if prepared { return source }
        return streaming ? AgentMarkdown.normalized(source) : TableColumns.aligned(AgentMarkdown.normalized(source))
    }

    init(source: String, theme: Theme = .shaft, prepared: Bool = false) {
        self.source = source
        self.theme = theme
        self.prepared = prepared
    }

    var body: some View {
        Markdown(drawn)
            .markdownTheme(theme)
            .markdownCodeSyntaxHighlighter(CodeColours(plain: streaming))
            .markdownTextStyle {
                FontFamily(.system(style.font.design))
                FontSize(.em(scale))
            }
            .environment(\.markdownTextScale, scale)
    }
}

extension EnvironmentValues {
    /// The Markdown below is a reply as it streams, not a finished text.
    @Entry var markdownStreaming = false
    /// The reading scale over the type's own size (the Mac's reading size, a pop out's zoom) also sizes the inline-code pills.
    @Entry var markdownTextScale: CGFloat = 1
    /// Documents give a wide table the page's width to share among its columns.
    @Entry var fitDocumentTables = false
    @Entry var fittedTableColumns: [CGFloat] = []
}

extension Theme {
    /// The feed's reading type: body text with its leading and paragraph gaps, headings that step down by level and
    /// stay at least as large as a paragraph, quotes on a hairline bar, tables and code in `elevated` blocks.
    @MainActor static let shaft = Theme.basic
        .text { ForegroundColor(.textPrimary) }
        .link { ForegroundColor(.brand) }
        .code {
            FontFamilyVariant(.monospaced)
            FontSize(.em(0.88))
            BackgroundColor(.elevated)
        }
        .heading1 { configuration in
            ShaftHeading(configuration: configuration, size: 1.25, weight: .bold)
        }
        .heading2 { configuration in
            ShaftHeading(configuration: configuration, size: 1.12, weight: .semibold)
        }
        .heading3 { configuration in
            ShaftHeading(configuration: configuration, size: 1.02, weight: .semibold)
        }
        .heading4 { configuration in
            ShaftHeading(configuration: configuration, size: 1.02, weight: .semibold)
        }
        .heading5 { configuration in
            ShaftHeading(configuration: configuration, size: 1.02, weight: .semibold)
        }
        .heading6 { configuration in
            ShaftHeading(configuration: configuration, size: 1.02, weight: .semibold, colour: .textSecondary)
        }
        .paragraph { configuration in
            ShaftParagraph(configuration: configuration)
                .markdownMargin(top: 0, bottom: Design.Text.paragraphSpacing)
        }
        .blockquote { configuration in
            configuration.label
                .markdownTextStyle { ForegroundColor(.textSecondary) }
                .padding(.leading, Design.Space.s12)
                .overlay(alignment: .leading) { AccentBar(color: .hairline) }
                .markdownMargin(top: 0, bottom: Design.Text.paragraphSpacing)
        }
        .codeBlock { configuration in
            CodeBlock(configuration: configuration)
                .markdownMargin(top: Design.Space.s4, bottom: Design.Space.s12)
        }
        .table { configuration in
            MarkdownTable(configuration: configuration)
                .markdownMargin(top: Design.Space.s4, bottom: Design.Space.s12)
        }
        .tableCell { configuration in
            configuration.label
                .markdownTextStyle {
                    // Tables keep the system's type whatever the reading typeface (Settings → Appearance).
                    FontFamily(.system())
                    FontSize(.em(MarkdownTable.textScale))
                    FontDigitVariant(.monospaced)
                    if configuration.row == 0 {
                        FontWeight(.semibold)
                        ForegroundColor(.textSecondary)
                    }
                }
                .fixedSize(horizontal: false, vertical: true)
                .modifier(MarkdownTable.Capped(column: configuration.column))
                .padding(.vertical, Design.Space.s8)
        }
        .listItem { configuration in
            configuration.label.markdownMargin(top: .em(0.2))
        }
        .thematicBreak {
            Rectangle().fill(Color.hairline).frame(height: 1)
                .markdownMargin(top: Design.Space.s12, bottom: Design.Space.s12)
        }
}

/// A paragraph: body text with its leading, and inline code on rounded pills. Text attributes can only fill a square
/// behind a run, so finished text draws the pills itself; a reply still streaming keeps the theme's square fill, as
/// nothing per token may go through a custom renderer.
private struct ShaftParagraph: View {
    let configuration: BlockConfiguration
    @Environment(\.markdownStreaming) private var streaming
    @ScaledMetric(relativeTo: .body) private var bodySize = FontProperties.defaultSize
    @Environment(\.markdownTextScale) private var textScale

    var body: some View {
        let text = configuration.label
            .fixedSize(horizontal: false, vertical: true)
            .lineSpacing(Design.Text.lineSpacing)
        // Only the few paragraphs that have inline code leave the system's text drawing.
        if streaming || !configuration.content.renderMarkdown().contains("`") {
            text
        } else {
            text
                .markdownTextStyle(\.code) {
                    FontFamilyVariant(.monospaced)
                    FontSize(.em(0.88))
                }
                .textRenderer(InlineCodePills(bodySize: bodySize * textScale))
        }
    }
}

/// Draws an `elevated` pill behind each run of inline code. A renderer is not told a run's attributes; in a paragraph
/// only code is set smaller than the body, so a run's ascent tells it apart (bold, italics and links keep the body's).
private struct InlineCodePills: TextRenderer {
    let bodySize: CGFloat
    /// Into the gap either side of the run: more would slide under the comma that follows it.
    private let inset: CGFloat = 1

    var displayPadding: EdgeInsets {
        EdgeInsets(top: 0, leading: inset, bottom: 0, trailing: inset)
    }

    func draw(layout: Text.Layout, in context: inout GraphicsContext) {
        for line in layout {
            for run in line where run.typographicBounds.ascent < bodySize * 0.92 {
                let shape = run.typographicBounds.rect.insetBy(dx: -inset, dy: 0)
                context.fill(Path(roundedRect: shape, cornerRadius: Design.Radius.pill, style: .continuous),
                             with: .color(.elevated))
            }
        }
        for line in layout { context.draw(line) }
    }
}

/// A heading in prose (spec §2.2): 1 em above, 0.35 em below, a header to VoiceOver.
private struct ShaftHeading: View {
    let configuration: BlockConfiguration
    let size: CGFloat
    let weight: Font.Weight
    var colour = Color.textPrimary

    var body: some View {
        configuration.label
            .markdownMargin(top: .em(Design.Text.headingSpaceAbove), bottom: .em(Design.Text.headingSpaceBelow))
            .markdownTextStyle {
                FontWeight(weight)
                FontSize(.em(size))
                ForegroundColor(colour)
            }
            .accessibilityAddTraits(.isHeader)
    }
}

/// A table: an `elevated` block with hairlines between its rows only. It hugs a table that fits the column and scrolls
/// sideways if its columns cannot fit. A document shares its available width among the cells first.
private struct MarkdownTable: View {
    let configuration: BlockConfiguration
    #if os(iOS)
    @Environment(\.fitDocumentTables) private var fitDocumentTables
    @Environment(\.markdownTextScale) private var textScale
    @ScaledMetric(relativeTo: .body) private var bodySize = FontProperties.defaultSize
    @State private var pageWidth: CGFloat?
    #endif
    /// `.subheadline` over `.body`, as MarkdownUI sizes text in ems of the paragraph.
    static let textScale = 0.88
    /// A cell of a paragraph wraps here rather than make a line a screen wide.
    static let widestCell: CGFloat = 280

    var body: some View {
        #if os(iOS)
        if fitDocumentTables {
            block
                .environment(\.fittedTableColumns, fittedColumns)
                // The initial geometry pass establishes the cap before displaying the table.
                .opacity(pageWidth == nil ? 0 : 1)
                // Measure the full proposed width, independent of how much room the table actually takes.
                .frame(maxWidth: .infinity, alignment: .leading)
                .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { pageWidth = $0 }
        } else {
            block
        }
        #else
        block
        #endif
    }

    private var block: some View {
        ViewThatFits(in: .horizontal) {
            table
            ScrollView(.horizontal) { table }.sidewaysFade()
        }
        .elevatedBlock()
        .clipShape(.rect(cornerRadius: Design.Radius.card, style: .continuous))
    }

    private var table: some View {
        configuration.label
            .fixedSize(horizontal: false, vertical: true)
            .markdownTableBorderStyle(.init(.insideHorizontalBorders, color: .hairline, width: 1))
    }

    #if os(iOS)
    /// Measure the formatted cell text at the same scaled system font sizes that MarkdownUI uses.
    private var fittedColumns: [CGFloat] {
        guard let pageWidth, pageWidth > 0 else { return [] }
        let options = AttributedString.MarkdownParsingOptions(interpretedSyntax: .full,
                                                               failurePolicy: .returnPartiallyParsedIfPossible)
        guard let parsed = try? AttributedString(markdown: configuration.content.renderMarkdown(), options: options)
        else { return [] }
        let size = (bodySize * textScale * Self.textScale).rounded()
        var cells: [Int: NSMutableAttributedString] = [:]
        var cellColumns: [Int: Int] = [:]
        var count = 0
        for run in parsed.runs {
            guard let components = run.presentationIntent?.components,
                  let cell = components.first(where: { if case .tableCell = $0.kind { true } else { false } }),
                  case .tableCell(let column) = cell.kind else { continue }
            if let table = components.first(where: { if case .table = $0.kind { true } else { false } }),
               case .table(let columns) = table.kind {
                count = max(count, columns.count)
            }
            let header = components.contains { if case .tableHeaderRow = $0.kind { true } else { false } }
            let inline = run.inlinePresentationIntent ?? []
            let weight: UIFont.Weight = inline.contains(.stronglyEmphasized) ? .bold : (header ? .semibold : .regular)
            var font = UIFont.monospacedDigitSystemFont(ofSize: size, weight: weight)
            if inline.contains(.code) {
                font = .monospacedSystemFont(ofSize: (bodySize * textScale * Self.textScale * 0.88).rounded(),
                                             weight: weight)
            }
            if inline.contains(.emphasized),
               let descriptor = font.fontDescriptor.withSymbolicTraits(font.fontDescriptor.symbolicTraits.union(.traitItalic)) {
                font = UIFont(descriptor: descriptor, size: font.pointSize)
            }
            let text = cells[cell.identity] ?? NSMutableAttributedString(string: "")
            text.append(NSAttributedString(string: String(parsed[run.range].characters), attributes: [.font: font]))
            cells[cell.identity] = text
            cellColumns[cell.identity] = column
            count = max(count, column + 1)
        }
        var natural = [CGFloat](repeating: 1, count: count)
        var least = natural
        for (identity, text) in cells {
            guard let column = cellColumns[identity] else { continue }
            natural[column] = max(natural[column], min(Self.widestCell, text.size().width.rounded(.up) + 1))
            for word in TableColumns.words(in: text.string) {
                least[column] = max(least[column], text.attributedSubstring(from: word).size().width.rounded(.up) + 1)
            }
        }
        // MarkdownUI's Grid has a one-point gap between columns and a one-point inset on either side.
        func fitted(side: CGFloat) -> [CGFloat] {
            let padding = (side * 2 + 1) * CGFloat(count) + 1
            return TableColumns.fitted(natural: natural, least: least, floor: size * 2.5,
                                       width: pageWidth.rounded(.down) - padding)
        }
        // A squeezed table gives half of its cells' padding to their words.
        return fitted(side: Design.Space.s12) == natural ? [] : fitted(side: Design.Space.s12 / 2)
    }
    #endif

    /// A cell's sides, and its text: it wraps at its cap and stays as wide as its text, so Grid keeps the column's alignment.
    struct Capped: ViewModifier {
        let column: Int
        @Environment(\.fittedTableColumns) private var columns

        func body(content: Content) -> some View {
            CappedLayout(cap: columns.indices.contains(column) ? columns[column] : MarkdownTable.widestCell) { content }
                .padding(.horizontal, columns.isEmpty ? Design.Space.s12 : Design.Space.s12 / 2)
        }
    }

    private struct CappedLayout: Layout {
        let cap: CGFloat

        private func proposal(_ proposal: ProposedViewSize) -> ProposedViewSize {
            ProposedViewSize(width: min(proposal.width ?? .infinity, cap), height: nil)
        }

        func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
            subviews.first?.sizeThatFits(self.proposal(proposal)) ?? .zero
        }

        func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
            subviews.first?.place(at: bounds.origin, proposal: self.proposal(proposal))
        }
    }
}

/// A fenced code block: its language and Copy in a header row that stays in place, the code below scrolling sideways.
struct CodeBlock: View {
    let configuration: CodeBlockConfiguration

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: Design.Space.s8) {
                Text(CodeColours.label(configuration.language))
                    .font(Design.Text.pill)
                    .foregroundStyle(Color.textSecondary)
                    .lineLimit(1)
                Spacer(minLength: 0)
                CopyButton(text: configuration.content, label: "Copy code")
            }
            .padding(.leading, Design.Space.s12)
            .padding(.trailing, Design.Space.s4)
            .frame(minHeight: Design.Space.s24 + Design.Space.s8)
            Rectangle().fill(Color.hairline).frame(height: 1)
            if CodeColours.language(configuration.language) == AgentMarkdown.literalBlock {
                code.frame(maxWidth: .infinity, alignment: .leading)
            } else {
                ScrollView(.horizontal) { code }
                    .sidewaysFade()
            }
        }
        .elevatedBlock()
        .clipShape(.rect(cornerRadius: Design.Radius.card, style: .continuous))
    }

    private var code: some View {
        configuration.label
            .fixedSize(horizontal: false, vertical: true)
            .relativeLineSpacing(.em(0.15))
            .markdownTextStyle {
                FontFamilyVariant(.monospaced)
                FontSize(.em(0.88))
            }
            .padding(Design.Space.s12)
    }
}

/// Syntax colours from SHAFTKit's tokeniser, for a finished block; an unknown language stays plain.
struct CodeColours: CodeSyntaxHighlighter {
    var plain = false

    /// A fence's language: the first word of its info string ("python title=x").
    static func language(_ info: String?) -> String? {
        info?.split(whereSeparator: \.isWhitespace).first.map(String.init)
    }

    /// What a block's header says: its language, "text" when it names none or holds an action's values.
    static func label(_ info: String?) -> String {
        guard let language = language(info), language != AgentMarkdown.literalBlock else {
            return String(localized: "text")
        }
        return language
    }

    func highlightCode(_ code: String, language: String?) -> Text {
        guard !plain else { return Text(code) }
        let language = Self.language(language)
        let diff = language?.lowercased() == "diff"
        var out = AttributedString()
        for token in CodeTokens.tokens(in: code, language: language) {
            var piece = AttributedString(code[token.range])
            switch token.kind {
            case .keyword: piece.foregroundColor = diff ? .codeNumber : .codeKeyword   // a removed line, in a diff
            case .string: piece.foregroundColor = .codeString
            case .comment: piece.foregroundColor = .codeComment
            case .number: piece.foregroundColor = .codeNumber
            case .plain: break
            }
            out += piece
        }
        return Text(out)
    }
}

/// A footer's icon: scales with the metadata from its footnote size, its 44 pt target taking no layout (`quietHitArea`).
struct QuietIcon: View {
    let symbol: String
    var colour = Color.textTertiary
    @ScaledMetric(relativeTo: .caption2) private var size = Design.Footer.icon

    var body: some View {
        Image(systemName: symbol)
            .font(.system(size: size))
            .foregroundStyle(colour)
            .frame(minWidth: Design.Space.s24 + Design.Space.s12, minHeight: Design.Space.s24 + Design.Space.s4)
            .quietHitArea()
    }
}

/// A Copy icon that says "Copied" for a moment.
struct CopyButton: View {
    let text: String
    var label: LocalizedStringKey = "Copy"
    @State private var copied = false

    var body: some View {
        Button {
            Clipboard.copy(text)
            copied = true
            Task {
                try? await Task.sleep(for: .seconds(1.5))
                copied = false
            }
        } label: {
            QuietIcon(symbol: copied ? "checkmark" : "doc.on.doc")
        }
        .buttonStyle(.plain)
        .accessibilityLabel(copied ? Text("Copied") : Text(label))
    }
}

/// What the operator wrote (§4.4 `user.text`): not Markdown. Quoted lines as a quote, fenced code as code, the rest as
/// plain text with its line breaks.
struct OperatorTextView: View {
    let text: String
    private var style = ReadingStyle()

    init(text: String) { self.text = text }

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            ForEach(Array(OperatorText.blocks(text).enumerated()), id: \.offset) { _, block in
                switch block {
                case .quote(let body):
                    Text(body)
                        .foregroundStyle(Color.textSecondary)
                        .padding(.leading, Design.Space.s12)
                        .overlay(alignment: .leading) { AccentBar(color: .textSecondary) }
                        .fixedSize(horizontal: false, vertical: true)
                case .code(let body):
                    ScrollView(.horizontal) {
                        Text(body)
                            .font(Design.Text.code)
                            .padding(Design.Space.s8)
                    }
                    .sidewaysFade()
                    .elevatedBlock()
                    .clipShape(.rect(cornerRadius: Design.Radius.card, style: .continuous))
                case .text(let body):
                    Text(body)
                        .lineSpacing(Design.Text.lineSpacing)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
        .fontDesign(style.font.design)
    }
}
