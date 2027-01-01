import SHAFTKit
import SwiftUI
import WidgetKit

/// One chosen artifact or document on the Home Screen (small, medium, large).
/// The caller attaches `.containerBackground` and `.widgetURL`: the whole widget is a single tap target.
struct ArtifactWidgetView: View {
    let entry: ArtifactEntry
    @Environment(\.widgetFamily) private var family
    @Environment(\.widgetRenderingMode) private var renderingMode

    private var palette: WidgetPalette { WidgetPalette(renderingMode: renderingMode) }

    private var entryName: String? {
        guard let trimmed = entry.name?.trimmingCharacters(in: .whitespacesAndNewlines),
              !trimmed.isEmpty else { return nil }
        return trimmed
    }

    var body: some View {
        contentBody
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            .accessibilityElement(children: .combine)
    }

    @ViewBuilder
    private var contentBody: some View {
        switch entry.content {
        case .page(let page, let fetchedAt, let failure):
            ArtifactPageBody(
                page: page,
                fallbackName: entryName ?? entry.ref?.pin.title,
                fetchedAt: fetchedAt,
                now: entry.date,
                failure: failure,
                family: family,
                palette: palette
            )
        case .gone:
            ArtifactNoticeView(
                title: nil,
                symbol: "doc.questionmark",
                message: "Not there any more. Choose another in this widget's settings.",
                isWarning: false,
                family: family,
                palette: palette
            )
        case .notChosen:
            ArtifactNoticeView(
                title: nil,
                symbol: "doc.text",
                message: "Touch and hold, then Edit Widget to choose an artifact or document.",
                isWarning: false,
                accentSymbol: true,
                family: family,
                palette: palette
            )
        case .notPaired:
            ArtifactNoticeView(
                title: entryName,
                symbol: nil,
                message: "Open SHAFT to pair this iPhone",
                isWarning: false,
                family: family,
                palette: palette
            )
        case .unavailable(let failure):
            ArtifactNoticeView(
                title: entryName,
                symbol: nil,
                message: failure.message,
                isWarning: true,
                family: family,
                palette: palette
            )
        }
    }
}

private extension WidgetPageFailure {
    var message: String {
        switch self {
        case .notReachable: "Mac not reachable"
        case .outdatedServer: "Update SHAFT on the Mac"
        case .couldNotRead: "The Mac could not read this page"
        }
    }
}

private struct WidgetPalette {
    let renderingMode: WidgetRenderingMode

    private var isFullColor: Bool { renderingMode == .fullColor }

    var primary: Color { isFullColor ? Color.textPrimary : .primary }
    var secondary: Color { isFullColor ? Color.textSecondary : .secondary }
    var accent: Color { isFullColor ? Color.brand : .primary }
    var warning: Color { isFullColor ? Color.warning : .primary }
    var warningSubtle: Color { isFullColor ? Color.warning : .secondary }
    var elevated: Color { isFullColor ? Color.elevated : Color.primary.opacity(0.12) }
    var hairline: Color { isFullColor ? Color.hairline : Color.primary.opacity(0.25) }
}

private enum PageKindState {
    case problem
    case openList(open: Int)
    case allDone(done: Int?)
    case textOnly
    case empty
}

private struct ArtifactPageBody: View {
    let page: WidgetPage
    let fallbackName: String?
    let fetchedAt: Date
    let now: Date
    let failure: WidgetPageFailure?
    let family: WidgetFamily
    let palette: WidgetPalette

    private var title: String {
        let trimmed = page.title.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmed.isEmpty { return trimmed }
        if let fallbackName, !fallbackName.isEmpty { return fallbackName }
        return "Artifact"
    }

    private var trimmedText: String? {
        let trimmed = page.text.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? nil : trimmed
    }

    private var state: PageKindState {
        if !page.problem.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return .problem
        }
        if let open = page.open {
            return open == 0 ? .allDone(done: page.done) : .openList(open: open)
        }
        if !page.items.isEmpty {
            return .openList(open: page.items.count)
        }
        return trimmedText != nil ? .textOnly : .empty
    }

    private var refreshStamp: String {
        WidgetStamp.dateTime(fetchedAt, relativeTo: now)
    }

    private var failureNotice: String? {
        guard let failure else { return nil }
        if failure == .notReachable { return WidgetStamp.unreachable(fetchedAt, relativeTo: now) }
        return "\(failure.message) · \(refreshStamp)"
    }

    private var contentOpacity: Double { failure == nil ? 1 : 0.6 }

    var body: some View {
        switch family {
        case .systemSmall:
            smallBody
        case .systemLarge:
            largeBody
        default:
            mediumBody
        }
    }

    // MARK: - Small

    @ViewBuilder
    private var smallBody: some View {
        switch state {
        case .openList(let open):
            ViewThatFits(in: .vertical) {
                smallOpenList(open: open, maxRows: 3, rowFont: .caption, rowSpacing: 4, showTimestamp: true)
                smallOpenList(open: open, maxRows: 3, rowFont: .caption2, rowSpacing: 3, showTimestamp: true)
                smallOpenList(open: open, maxRows: 2, rowFont: .caption, rowSpacing: 4, showTimestamp: true)
                smallOpenList(open: open, maxRows: 2, rowFont: .caption2, rowSpacing: 3, showTimestamp: true)
                smallOpenList(open: open, maxRows: 1, rowFont: .caption2, rowSpacing: 2, showTimestamp: true)
                smallOpenList(open: open, maxRows: 0, rowFont: .caption2, rowSpacing: 2, showTimestamp: true)
                smallOpenList(open: open, maxRows: 0, rowFont: .caption2, rowSpacing: 2, showTimestamp: false)
            }
        case .allDone(let done):
            ViewThatFits(in: .vertical) {
                smallAllDone(done: done, showText: true, showSymbol: true, showTimestamp: true)
                smallAllDone(done: done, showText: false, showSymbol: true, showTimestamp: true)
                smallAllDone(done: done, showText: false, showSymbol: false, showTimestamp: true)
                smallAllDone(done: done, showText: false, showSymbol: false, showTimestamp: false)
            }
        case .textOnly:
            ViewThatFits(in: .vertical) {
                smallTextOnly(lines: 5, font: .footnote, showTimestamp: true)
                smallTextOnly(lines: 4, font: .caption, showTimestamp: true)
                smallTextOnly(lines: 3, font: .caption, showTimestamp: true)
                smallTextOnly(lines: 2, font: .caption2, showTimestamp: true)
                smallTextOnly(lines: 1, font: .caption2, showTimestamp: false)
            }
        case .empty:
            ViewThatFits(in: .vertical) {
                smallMessageBody(symbol: nil, message: "Tap to open", font: .subheadline, showTimestamp: true)
                smallMessageBody(symbol: nil, message: "Tap to open", font: .footnote, showTimestamp: true)
                smallMessageBody(symbol: nil, message: "Tap to open", font: .caption, showTimestamp: false)
            }
        case .problem:
            ViewThatFits(in: .vertical) {
                smallMessageBody(symbol: "exclamationmark.triangle", message: "Its summary can't be read. Tap to open.",
                                 font: .footnote, showTimestamp: true)
                smallMessageBody(symbol: "exclamationmark.triangle", message: "Its summary can't be read. Tap to open.",
                                 font: .caption, showTimestamp: true)
                smallMessageBody(symbol: nil, message: "Its summary can't be read. Tap to open.",
                                 font: .caption, showTimestamp: true)
                smallMessageBody(symbol: nil, message: "Its summary can't be read. Tap to open.",
                                 font: .caption2, showTimestamp: false)
            }
        }
    }

    private func smallOpenList(open: Int, maxRows: Int, rowFont: Font, rowSpacing: CGFloat, showTimestamp: Bool) -> some View {
        let shown = Array(page.items.prefix(maxRows))
        let remaining = max(0, open - shown.count)
        let showMore = !shown.isEmpty && remaining > 0
        // On small, `text` only appears when there are no items to render.
        let showFallbackText = page.items.isEmpty && trimmedText != nil

        return VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: 1) {
                Text(title)
                    .font(.footnote.weight(.semibold))
                    .foregroundStyle(palette.primary)
                    .lineLimit(1)
                    .privacySensitive()
                Text("\(open) open")
                    .font(.caption2.weight(.semibold).monospacedDigit())
                    .foregroundStyle(palette.accent)
                    .lineLimit(1)
                    .widgetAccentable()
            }
            .opacity(contentOpacity)

            if !shown.isEmpty {
                Spacer(minLength: 5)
                VStack(alignment: .leading, spacing: rowSpacing) {
                    ForEach(Array(shown.enumerated()), id: \.offset) { _, item in
                        OpenItemRow(text: item, font: rowFont, palette: palette)
                    }
                }
                .opacity(contentOpacity)
            } else if showFallbackText, let text = trimmedText {
                Spacer(minLength: 4)
                Text(text)
                    .font(.caption)
                    .foregroundStyle(palette.secondary)
                    .lineLimit(2)
                    .fixedSize(horizontal: false, vertical: true)
                    .privacySensitive()
                    .opacity(contentOpacity)
            } else if page.items.isEmpty {
                Spacer(minLength: 4)
                Text("Tap to open")
                    .font(.caption)
                    .foregroundStyle(palette.secondary)
                    .lineLimit(1)
                    .opacity(contentOpacity)
            }

            Spacer(minLength: 4)

            if let failureNotice {
                VStack(alignment: .leading, spacing: 2) {
                    if showMore {
                        moreLabel(remaining, font: .caption2)
                            .opacity(contentOpacity)
                    }
                    failureFooter(failureNotice, lines: 2)
                }
            } else if showMore || showTimestamp {
                HStack(alignment: .firstTextBaseline, spacing: 4) {
                    if showMore {
                        moreLabel(remaining, font: .caption2)
                        if showTimestamp {
                            Spacer(minLength: 4)
                        }
                    }
                    if showTimestamp {
                        quietRefreshLabel
                    }
                }
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }

    private func smallAllDone(done: Int?, showText: Bool, showSymbol: Bool, showTimestamp: Bool) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title)
                .font(.footnote.weight(.semibold))
                .foregroundStyle(palette.primary)
                .lineLimit(1)
                .privacySensitive()
                .opacity(contentOpacity)

            if showText, let text = trimmedText {
                Text(text)
                    .font(.caption2)
                    .foregroundStyle(palette.secondary)
                    .lineLimit(2)
                    .fixedSize(horizontal: false, vertical: true)
                    .privacySensitive()
                    .opacity(contentOpacity)
            }

            Spacer(minLength: 4)

            AllDoneBadge(done: done, compact: true, showSymbol: showSymbol, palette: palette)
                .opacity(contentOpacity)

            Spacer(minLength: 4)

            smallFooter(showTimestamp: showTimestamp)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }

    private func smallTextOnly(lines: Int, font: Font, showTimestamp: Bool) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title)
                .font(.footnote.weight(.semibold))
                .foregroundStyle(palette.primary)
                .lineLimit(1)
                .privacySensitive()
                .opacity(contentOpacity)

            if let text = trimmedText {
                Text(text)
                    .font(font)
                    .foregroundStyle(palette.primary)
                    .lineLimit(lines)
                    .multilineTextAlignment(.leading)
                    .fixedSize(horizontal: false, vertical: true)
                    .privacySensitive()
                    .opacity(contentOpacity)
            }

            Spacer(minLength: 4)

            smallFooter(showTimestamp: showTimestamp)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }

    private func smallMessageBody(symbol: String?, message: String, font: Font, showTimestamp: Bool) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title)
                .font(.footnote.weight(.semibold))
                .foregroundStyle(palette.primary)
                .lineLimit(1)
                .privacySensitive()
                .opacity(contentOpacity)

            Spacer(minLength: 4)

            VStack(alignment: .leading, spacing: 4) {
                if let symbol {
                    Image(systemName: symbol)
                        .font(.footnote)
                        .foregroundStyle(palette.warning)
                        .accessibilityHidden(true)
                }
                Text(message)
                    .font(font)
                    .foregroundStyle(palette.secondary)
                    .multilineTextAlignment(.leading)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .opacity(contentOpacity)

            Spacer(minLength: 4)

            smallFooter(showTimestamp: showTimestamp)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }

    @ViewBuilder
    private func smallFooter(showTimestamp: Bool) -> some View {
        if let failureNotice {
            failureFooter(failureNotice, lines: 2)
        } else if showTimestamp {
            quietRefreshLabel
        }
    }

    // MARK: - Medium

    @ViewBuilder
    private var mediumBody: some View {
        switch state {
        case .openList(let open):
            ViewThatFits(in: .vertical) {
                wideOpenList(open: open, maxRows: 4, showText: true, textLines: 1, rowFont: .footnote,
                             rowSpacing: 4, divider: false)
                wideOpenList(open: open, maxRows: 4, showText: true, textLines: 1, rowFont: .caption,
                             rowSpacing: 3, divider: false)
                wideOpenList(open: open, maxRows: 3, showText: true, textLines: 1, rowFont: .footnote,
                             rowSpacing: 4, divider: false)
                wideOpenList(open: open, maxRows: 3, showText: true, textLines: 1, rowFont: .caption,
                             rowSpacing: 3, divider: false)
                wideOpenList(open: open, maxRows: 2, showText: true, textLines: 1, rowFont: .footnote,
                             rowSpacing: 3, divider: false)
                wideOpenList(open: open, maxRows: 2, showText: false, textLines: 0, rowFont: .caption,
                             rowSpacing: 3, divider: false)
                wideOpenList(open: open, maxRows: 1, showText: false, textLines: 0, rowFont: .caption,
                             rowSpacing: 2, divider: false)
                wideOpenList(open: open, maxRows: 0, showText: false, textLines: 0, rowFont: .caption,
                             rowSpacing: 2, divider: false)
            }
        case .allDone(let done):
            ViewThatFits(in: .vertical) {
                wideAllDone(done: done, showText: true, textLines: 1, card: false)
                wideAllDone(done: done, showText: false, textLines: 0, card: false)
            }
        case .textOnly:
            ViewThatFits(in: .vertical) {
                wideTextOnly(lines: 4, font: .subheadline)
                wideTextOnly(lines: 4, font: .footnote)
                wideTextOnly(lines: 3, font: .footnote)
                wideTextOnly(lines: 2, font: .caption)
                wideTextOnly(lines: 1, font: .caption)
            }
        case .empty:
            wideMessageBody(symbol: nil, message: "Tap to open")
        case .problem:
            wideMessageBody(symbol: "exclamationmark.triangle", message: "Its summary can't be read. Tap to open.")
        }
    }

    // MARK: - Large

    @ViewBuilder
    private var largeBody: some View {
        switch state {
        case .openList(let open):
            ViewThatFits(in: .vertical) {
                wideOpenList(open: open, maxRows: 12, showText: true, textLines: 2, rowFont: .subheadline,
                             rowSpacing: 6, divider: true)
                wideOpenList(open: open, maxRows: 12, showText: true, textLines: 2, rowFont: .footnote,
                             rowSpacing: 5, divider: true)
                wideOpenList(open: open, maxRows: 12, showText: true, textLines: 1, rowFont: .footnote,
                             rowSpacing: 3, divider: true)
                wideOpenList(open: open, maxRows: 10, showText: true, textLines: 1, rowFont: .footnote,
                             rowSpacing: 4, divider: true)
                wideOpenList(open: open, maxRows: 8, showText: true, textLines: 1, rowFont: .footnote,
                             rowSpacing: 4, divider: true)
                wideOpenList(open: open, maxRows: 6, showText: true, textLines: 1, rowFont: .footnote,
                             rowSpacing: 4, divider: true)
                wideOpenList(open: open, maxRows: 4, showText: false, textLines: 0, rowFont: .footnote,
                             rowSpacing: 3, divider: false)
                wideOpenList(open: open, maxRows: 2, showText: false, textLines: 0, rowFont: .caption,
                             rowSpacing: 2, divider: false)
                wideOpenList(open: open, maxRows: 0, showText: false, textLines: 0, rowFont: .caption,
                             rowSpacing: 2, divider: false)
            }
        case .allDone(let done):
            ViewThatFits(in: .vertical) {
                wideAllDone(done: done, showText: true, textLines: 3, card: true)
                wideAllDone(done: done, showText: true, textLines: 1, card: true)
                wideAllDone(done: done, showText: false, textLines: 0, card: false)
            }
        case .textOnly:
            ViewThatFits(in: .vertical) {
                wideTextOnly(lines: 14, font: .subheadline)
                wideTextOnly(lines: 12, font: .footnote)
                wideTextOnly(lines: 8, font: .footnote)
                wideTextOnly(lines: 5, font: .caption)
                wideTextOnly(lines: 2, font: .caption)
            }
        case .empty:
            wideMessageBody(symbol: nil, message: "Tap to open")
        case .problem:
            wideMessageBody(symbol: "exclamationmark.triangle", message: "Its summary can't be read. Tap to open.")
        }
    }

    // MARK: - Shared Medium / Large Layouts

    private var wideTitleFont: Font {
        family == .systemLarge ? .headline.weight(.semibold) : .subheadline.weight(.semibold)
    }

    @ViewBuilder
    private func wideHeader(openCount: Int?) -> some View {
        if let failureNotice {
            ViewThatFits(in: .horizontal) {
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Text(title)
                        .font(wideTitleFont)
                        .foregroundStyle(palette.primary)
                        .lineLimit(1)
                        .fixedSize(horizontal: true, vertical: false)
                        .privacySensitive()
                        .opacity(contentOpacity)
                    if let openCount {
                        Text("\(openCount) open")
                            .font(.caption.weight(.semibold).monospacedDigit())
                            .foregroundStyle(palette.accent)
                            .lineLimit(1)
                            .fixedSize(horizontal: true, vertical: false)
                            .widgetAccentable()
                            .opacity(contentOpacity)
                    }
                    Spacer(minLength: 4)
                    Text(failureNotice)
                        .font(.caption2.monospacedDigit())
                        .foregroundStyle(palette.warning)
                        .lineLimit(1)
                        .fixedSize(horizontal: true, vertical: false)
                }
                VStack(alignment: .leading, spacing: 2) {
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        Text(title)
                            .font(wideTitleFont)
                            .foregroundStyle(palette.primary)
                            .lineLimit(1)
                            .privacySensitive()
                        Spacer(minLength: 4)
                        if let openCount {
                            Text("\(openCount) open")
                                .font(.caption.weight(.semibold).monospacedDigit())
                                .foregroundStyle(palette.accent)
                                .lineLimit(1)
                                .fixedSize(horizontal: true, vertical: false)
                                .widgetAccentable()
                        }
                    }
                    .opacity(contentOpacity)
                    Text(failureNotice)
                        .font(.caption2.monospacedDigit())
                        .foregroundStyle(palette.warning)
                        .lineLimit(1)
                        .minimumScaleFactor(0.85)
                }
            }
        } else {
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Text(title)
                    .font(wideTitleFont)
                    .foregroundStyle(palette.primary)
                    .lineLimit(1)
                    .privacySensitive()
                Spacer(minLength: 4)
                HStack(alignment: .firstTextBaseline, spacing: 4) {
                    if let openCount {
                        Text("\(openCount) open")
                            .font(.caption.weight(.semibold).monospacedDigit())
                            .foregroundStyle(palette.accent)
                            .widgetAccentable()
                        Text("·")
                            .font(.caption)
                            .foregroundStyle(palette.secondary)
                            .accessibilityHidden(true)
                    }
                    quietRefreshLabel
                }
                .lineLimit(1)
                .minimumScaleFactor(0.85)
                .layoutPriority(1)
            }
        }
    }

    private func wideOpenList(
        open: Int,
        maxRows: Int,
        showText: Bool,
        textLines: Int,
        rowFont: Font,
        rowSpacing: CGFloat,
        divider: Bool
    ) -> some View {
        let shown = Array(page.items.prefix(maxRows))
        let remaining = max(0, open - shown.count)
        let showMore = !shown.isEmpty && remaining > 0

        return VStack(alignment: .leading, spacing: 0) {
            wideHeader(openCount: open)

            if showText, textLines > 0, let text = trimmedText {
                Text(text)
                    .font(.caption)
                    .foregroundStyle(palette.secondary)
                    .lineLimit(textLines)
                    .multilineTextAlignment(.leading)
                    .fixedSize(horizontal: false, vertical: true)
                    .privacySensitive()
                    .opacity(contentOpacity)
                    .padding(.top, 2)
            }

            if divider, !shown.isEmpty {
                Rectangle()
                    .fill(palette.hairline)
                    .frame(height: 0.5)
                    .padding(.vertical, 6)
                    .accessibilityHidden(true)
                    .opacity(contentOpacity)
            } else if !shown.isEmpty || page.items.isEmpty {
                Spacer(minLength: 5)
            }

            if !shown.isEmpty {
                VStack(alignment: .leading, spacing: rowSpacing) {
                    ForEach(Array(shown.enumerated()), id: \.offset) { _, item in
                        OpenItemRow(text: item, font: rowFont, palette: palette)
                    }
                }
                .opacity(contentOpacity)
            } else if page.items.isEmpty {
                Text("Tap to open")
                    .font(.footnote)
                    .foregroundStyle(palette.secondary)
                    .lineLimit(1)
                    .opacity(contentOpacity)
            }

            if showMore {
                Spacer(minLength: 4)
                moreLabel(remaining, font: .caption)
                    .opacity(contentOpacity)
            } else {
                Spacer(minLength: 0)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }

    private func wideAllDone(done: Int?, showText: Bool, textLines: Int, card: Bool) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            wideHeader(openCount: nil)

            if showText, textLines > 0, let text = trimmedText {
                Text(text)
                    .font(.footnote)
                    .foregroundStyle(palette.secondary)
                    .lineLimit(textLines)
                    .multilineTextAlignment(.leading)
                    .fixedSize(horizontal: false, vertical: true)
                    .privacySensitive()
                    .opacity(contentOpacity)
            }

            Spacer(minLength: 4)

            if card {
                AllDoneBadge(done: done, compact: false, showSymbol: true, palette: palette)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(14)
                    .background {
                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                            .fill(palette.elevated)
                    }
                    .overlay {
                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                            .strokeBorder(palette.hairline, lineWidth: palette.renderingMode == .fullColor ? 0.5 : 1)
                    }
                    .opacity(contentOpacity)
            } else {
                AllDoneBadge(done: done, compact: false, showSymbol: true, palette: palette)
                    .opacity(contentOpacity)
            }

            Spacer(minLength: 0)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }

    private func wideTextOnly(lines: Int, font: Font) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            wideHeader(openCount: nil)

            if let text = trimmedText {
                Text(text)
                    .font(font)
                    .foregroundStyle(palette.primary)
                    .lineLimit(lines)
                    .multilineTextAlignment(.leading)
                    .fixedSize(horizontal: false, vertical: true)
                    .privacySensitive()
                    .opacity(contentOpacity)
            }

            Spacer(minLength: 0)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }

    private func wideMessageBody(symbol: String?, message: String) -> some View {
        ViewThatFits(in: .vertical) {
            wideMessageLayout(symbol: symbol, message: message, font: .subheadline)
            wideMessageLayout(symbol: symbol, message: message, font: .footnote)
            wideMessageLayout(symbol: nil, message: message, font: .caption)
            wideMessageLayout(symbol: nil, message: message, font: .caption2)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }

    private func wideMessageLayout(symbol: String?, message: String, font: Font) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            wideHeader(openCount: nil)
            Spacer(minLength: 4)
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                if let symbol {
                    Image(systemName: symbol)
                        .font(font)
                        .foregroundStyle(palette.warning)
                        .accessibilityHidden(true)
                }
                Text(message)
                    .font(font)
                    .foregroundStyle(palette.secondary)
                    .multilineTextAlignment(.leading)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .opacity(contentOpacity)
            Spacer(minLength: 0)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }

    // MARK: - Shared Pieces

    private var quietRefreshLabel: some View {
        Text(refreshStamp)
            .font(.caption2.monospacedDigit())
            .foregroundStyle(palette.secondary)
            .lineLimit(1)
            .accessibilityLabel("Refreshed \(refreshStamp)")
    }

    private func failureFooter(_ notice: String, lines: Int) -> some View {
        Text(notice)
            .font(.caption2.monospacedDigit())
            .foregroundStyle(palette.warning)
            .lineLimit(lines)
            .minimumScaleFactor(0.85)
            .fixedSize(horizontal: false, vertical: true)
    }

    private func moreLabel(_ count: Int, font: Font) -> some View {
        Text("+\(count) more")
            .font(font.weight(.medium).monospacedDigit())
            .foregroundStyle(palette.secondary)
            .lineLimit(1)
            .accessibilityLabel("\(count) more open")
    }
}

/// One open checklist item: a small quiet ring that reads as a mark, never as a tappable checkbox.
private struct OpenItemRow: View {
    let text: String
    let font: Font
    let palette: WidgetPalette
    @ScaledMetric(relativeTo: .footnote) private var markSize: CGFloat = 7

    var body: some View {
        let diameter = min(max(markSize, 6), 10)
        HStack(alignment: .center, spacing: 7) {
            Circle()
                .strokeBorder(palette.secondary.opacity(0.75), lineWidth: 1.2)
                .frame(width: diameter, height: diameter)
                .accessibilityHidden(true)
            Text(text)
                .font(font)
                .foregroundStyle(palette.primary)
                .lineLimit(1)
                .privacySensitive()
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

private struct AllDoneBadge: View {
    let done: Int?
    let compact: Bool
    let showSymbol: Bool
    let palette: WidgetPalette

    var body: some View {
        HStack(alignment: .center, spacing: compact ? 6 : 8) {
            if showSymbol {
                Image(systemName: "checkmark.circle.fill")
                    .font(compact ? .subheadline : .title3)
                    .foregroundStyle(palette.accent)
                    .widgetAccentable()
                    .accessibilityHidden(true)
            }
            VStack(alignment: .leading, spacing: 1) {
                // An empty list has nothing open and nothing done.
                Text(done == 0 ? "Nothing on the list" : "All done")
                    .font(compact ? .subheadline.weight(.semibold) : .headline.weight(.semibold))
                    .foregroundStyle(palette.primary)
                    .lineLimit(1)
                if let done, done > 0 {
                    Text("\(done) done")
                        .font((compact ? Font.caption : .subheadline).monospacedDigit())
                        .foregroundStyle(palette.secondary)
                        .lineLimit(1)
                }
            }
        }
    }
}

private struct ArtifactNoticeView: View {
    let title: String?
    let symbol: String?
    let message: String
    let isWarning: Bool
    var accentSymbol: Bool = false
    let family: WidgetFamily
    let palette: WidgetPalette

    private var messageColor: Color {
        isWarning ? palette.warningSubtle : palette.secondary
    }

    var body: some View {
        ViewThatFits(in: .vertical) {
            layout(messageFont: family == .systemSmall ? .footnote : .subheadline, showSymbol: symbol != nil)
            layout(messageFont: .footnote, showSymbol: symbol != nil)
            layout(messageFont: .caption, showSymbol: false)
            layout(messageFont: .caption2, showSymbol: false)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }

    private func layout(messageFont: Font, showSymbol: Bool) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            if let title {
                Text(title)
                    .font((family == .systemSmall ? Font.footnote : .subheadline).weight(.semibold))
                    .foregroundStyle(palette.primary)
                    .lineLimit(1)
                    .privacySensitive()
            } else if showSymbol, let symbol {
                Image(systemName: symbol)
                    .font(family == .systemSmall ? .subheadline : .title3)
                    .foregroundStyle(accentSymbol ? palette.accent : palette.secondary)
                    .widgetAccentable(accentSymbol)
                    .accessibilityHidden(true)
            }
            Spacer(minLength: 0)
            Text(message)
                .font(messageFont)
                .foregroundStyle(messageColor)
                .multilineTextAlignment(.leading)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }
}

#if DEBUG
private enum ArtifactPreviewData {
    static let now = Date(timeIntervalSinceReferenceDate: 819_470_000)
    static let recent = now.addingTimeInterval(-180)
    static let stale = now.addingTimeInterval(-26 * 3600)

    static let listRef = WidgetPageRef(id: "wisp/weekend-list")
    static let docRef = WidgetPageRef(id: "wisp/doc:trip-notes.md")

    static let longList = page(
        kind: .artifact,
        title: "Weekend list",
        text: "Saturday market and errands",
        items: [
            "Milk",
            "Sourdough bread",
            "Free-range eggs",
            "Olive oil",
            "Roast coffee beans",
            "Cherry tomatoes",
            "Fresh basil",
            "Lemon",
            "Sparkling water",
            "Dish soap",
            "Return library books",
            "Pick up dry cleaning",
        ],
        open: 16,
        done: 4,
        updated: recent
    )

    static let shortList = page(
        kind: .artifact,
        title: "Weekend list",
        items: ["Milk", "Sourdough bread"],
        open: 2,
        done: 3,
        updated: recent
    )

    static let allDone = page(
        kind: .artifact,
        title: "Weekend list",
        text: "Saturday market and errands",
        items: [],
        open: 0,
        done: 6,
        updated: recent
    )

    static let textOnly = page(
        kind: .document,
        title: "Trip notes",
        text: "Train leaves at 09:15 from platform 4. Bring rain jackets, chargers, and the printed map.",
        updated: recent
    )

    static let emptyPage = page(
        kind: .artifact,
        title: "Weekend map",
        updated: recent
    )

    static let brokenPage = page(
        kind: .artifact,
        title: "Weekend list",
        problem: "widget.json is not valid JSON"
    )

    private static func page(
        kind: SidebarPin.Kind = .artifact,
        title: String,
        text: String = "",
        items: [String] = [],
        open: Int? = nil,
        done: Int? = nil,
        updated: Date? = nil,
        problem: String = ""
    ) -> WidgetPage {
        WidgetPage(kind: kind, title: title, text: text, items: items, open: open, done: done, updated: updated, problem: problem)
    }
}

#Preview("Small", as: .systemSmall) {
    ArtifactWidget()
} timeline: {
    ArtifactEntry(date: ArtifactPreviewData.now, content: .page(ArtifactPreviewData.longList, fetchedAt: ArtifactPreviewData.recent, failure: nil), ref: ArtifactPreviewData.listRef, name: "Weekend list")
    ArtifactEntry(date: ArtifactPreviewData.now, content: .page(ArtifactPreviewData.shortList, fetchedAt: ArtifactPreviewData.recent, failure: nil), ref: ArtifactPreviewData.listRef, name: "Weekend list")
    ArtifactEntry(date: ArtifactPreviewData.now, content: .page(ArtifactPreviewData.allDone, fetchedAt: ArtifactPreviewData.recent, failure: nil), ref: ArtifactPreviewData.listRef, name: "Weekend list")
    ArtifactEntry(date: ArtifactPreviewData.now, content: .page(ArtifactPreviewData.textOnly, fetchedAt: ArtifactPreviewData.recent, failure: nil), ref: ArtifactPreviewData.docRef, name: "Trip notes")
    ArtifactEntry(date: ArtifactPreviewData.now, content: .page(ArtifactPreviewData.emptyPage, fetchedAt: ArtifactPreviewData.recent, failure: nil), ref: ArtifactPreviewData.listRef, name: "Weekend map")
    ArtifactEntry(date: ArtifactPreviewData.now, content: .page(ArtifactPreviewData.brokenPage, fetchedAt: ArtifactPreviewData.recent, failure: nil), ref: ArtifactPreviewData.listRef, name: "Weekend list")
    ArtifactEntry(date: ArtifactPreviewData.now, content: .page(ArtifactPreviewData.longList, fetchedAt: ArtifactPreviewData.stale, failure: .notReachable), ref: ArtifactPreviewData.listRef, name: "Weekend list")
    ArtifactEntry(date: ArtifactPreviewData.now, content: .gone, ref: ArtifactPreviewData.listRef, name: "Weekend list")
    ArtifactEntry(date: ArtifactPreviewData.now, content: .notChosen)
    ArtifactEntry(date: ArtifactPreviewData.now, content: .notPaired, ref: ArtifactPreviewData.listRef, name: "Weekend list")
    ArtifactEntry(date: ArtifactPreviewData.now, content: .unavailable(.notReachable), ref: ArtifactPreviewData.listRef, name: "Weekend list")
}

#Preview("Medium", as: .systemMedium) {
    ArtifactWidget()
} timeline: {
    ArtifactEntry(date: ArtifactPreviewData.now, content: .page(ArtifactPreviewData.longList, fetchedAt: ArtifactPreviewData.recent, failure: nil), ref: ArtifactPreviewData.listRef, name: "Weekend list")
    ArtifactEntry(date: ArtifactPreviewData.now, content: .page(ArtifactPreviewData.shortList, fetchedAt: ArtifactPreviewData.recent, failure: nil), ref: ArtifactPreviewData.listRef, name: "Weekend list")
    ArtifactEntry(date: ArtifactPreviewData.now, content: .page(ArtifactPreviewData.allDone, fetchedAt: ArtifactPreviewData.recent, failure: nil), ref: ArtifactPreviewData.listRef, name: "Weekend list")
    ArtifactEntry(date: ArtifactPreviewData.now, content: .page(ArtifactPreviewData.textOnly, fetchedAt: ArtifactPreviewData.recent, failure: nil), ref: ArtifactPreviewData.docRef, name: "Trip notes")
    ArtifactEntry(date: ArtifactPreviewData.now, content: .page(ArtifactPreviewData.emptyPage, fetchedAt: ArtifactPreviewData.recent, failure: nil), ref: ArtifactPreviewData.listRef, name: "Weekend map")
    ArtifactEntry(date: ArtifactPreviewData.now, content: .page(ArtifactPreviewData.brokenPage, fetchedAt: ArtifactPreviewData.recent, failure: nil), ref: ArtifactPreviewData.listRef, name: "Weekend list")
    ArtifactEntry(date: ArtifactPreviewData.now, content: .page(ArtifactPreviewData.longList, fetchedAt: ArtifactPreviewData.stale, failure: .notReachable), ref: ArtifactPreviewData.listRef, name: "Weekend list")
    ArtifactEntry(date: ArtifactPreviewData.now, content: .gone, ref: ArtifactPreviewData.listRef, name: "Weekend list")
    ArtifactEntry(date: ArtifactPreviewData.now, content: .notChosen)
    ArtifactEntry(date: ArtifactPreviewData.now, content: .notPaired, ref: ArtifactPreviewData.listRef, name: "Weekend list")
    ArtifactEntry(date: ArtifactPreviewData.now, content: .unavailable(.notReachable), ref: ArtifactPreviewData.listRef, name: "Weekend list")
}

#Preview("Large", as: .systemLarge) {
    ArtifactWidget()
} timeline: {
    ArtifactEntry(date: ArtifactPreviewData.now, content: .page(ArtifactPreviewData.longList, fetchedAt: ArtifactPreviewData.recent, failure: nil), ref: ArtifactPreviewData.listRef, name: "Weekend list")
    ArtifactEntry(date: ArtifactPreviewData.now, content: .page(ArtifactPreviewData.shortList, fetchedAt: ArtifactPreviewData.recent, failure: nil), ref: ArtifactPreviewData.listRef, name: "Weekend list")
    ArtifactEntry(date: ArtifactPreviewData.now, content: .page(ArtifactPreviewData.allDone, fetchedAt: ArtifactPreviewData.recent, failure: nil), ref: ArtifactPreviewData.listRef, name: "Weekend list")
    ArtifactEntry(date: ArtifactPreviewData.now, content: .page(ArtifactPreviewData.textOnly, fetchedAt: ArtifactPreviewData.recent, failure: nil), ref: ArtifactPreviewData.docRef, name: "Trip notes")
    ArtifactEntry(date: ArtifactPreviewData.now, content: .page(ArtifactPreviewData.emptyPage, fetchedAt: ArtifactPreviewData.recent, failure: nil), ref: ArtifactPreviewData.listRef, name: "Weekend map")
    ArtifactEntry(date: ArtifactPreviewData.now, content: .page(ArtifactPreviewData.brokenPage, fetchedAt: ArtifactPreviewData.recent, failure: nil), ref: ArtifactPreviewData.listRef, name: "Weekend list")
    ArtifactEntry(date: ArtifactPreviewData.now, content: .page(ArtifactPreviewData.longList, fetchedAt: ArtifactPreviewData.stale, failure: .notReachable), ref: ArtifactPreviewData.listRef, name: "Weekend list")
    ArtifactEntry(date: ArtifactPreviewData.now, content: .gone, ref: ArtifactPreviewData.listRef, name: "Weekend list")
    ArtifactEntry(date: ArtifactPreviewData.now, content: .notChosen)
    ArtifactEntry(date: ArtifactPreviewData.now, content: .notPaired, ref: ArtifactPreviewData.listRef, name: "Weekend list")
    ArtifactEntry(date: ArtifactPreviewData.now, content: .unavailable(.notReachable), ref: ArtifactPreviewData.listRef, name: "Weekend list")
}

#Preview("Read failures", as: .systemSmall) {
    ArtifactWidget()
} timeline: {
    ArtifactEntry(date: ArtifactPreviewData.now, content: .page(ArtifactPreviewData.longList, fetchedAt: ArtifactPreviewData.stale, failure: .outdatedServer), ref: ArtifactPreviewData.listRef)
    ArtifactEntry(date: ArtifactPreviewData.now, content: .unavailable(.outdatedServer), ref: ArtifactPreviewData.listRef)
    ArtifactEntry(date: ArtifactPreviewData.now, content: .page(ArtifactPreviewData.longList, fetchedAt: ArtifactPreviewData.stale, failure: .couldNotRead), ref: ArtifactPreviewData.listRef)
    ArtifactEntry(date: ArtifactPreviewData.now, content: .unavailable(.couldNotRead), ref: ArtifactPreviewData.listRef)
}
#endif
