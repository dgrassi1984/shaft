import SHAFTKit
import SwiftUI
import WidgetKit

/// One chosen artifact or document on the Home Screen (small, medium, large).
/// The caller attaches `.containerBackground` and `.widgetURL` for taps outside the checklist toggles.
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
        Group {
            if case .page = entry.content {
                contentBody
            } else {
                contentBody.accessibilityElement(children: .combine)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }

    @ViewBuilder
    private var contentBody: some View {
        switch entry.content {
        case .page(let page, let fetchedAt, let failure):
            ArtifactPageBody(
                page: page,
                ref: entry.ref,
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
                message: String(localized: "Not there any more. Choose another in this widget's settings.", table: "ArtifactWidget"),
                isWarning: false,
                family: family,
                palette: palette
            )
        case .notChosen:
            ArtifactNoticeView(
                title: nil,
                symbol: "doc.text",
                message: String(localized: "Touch and hold, then Edit Widget to choose an artifact or document.", table: "ArtifactWidget"),
                isWarning: false,
                accentSymbol: true,
                family: family,
                palette: palette
            )
        case .notPaired:
            ArtifactNoticeView(
                title: entryName,
                symbol: nil,
                message: String(localized: "Open SHAFT to pair this iPhone", table: "ArtifactWidget"),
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
        case .notReachable: String(localized: "Mac not reachable", table: "ArtifactWidget")
        case .outdatedServer: String(localized: "Update SHAFT on the Mac", table: "ArtifactWidget")
        case .couldNotRead: String(localized: "Page not readable", table: "ArtifactWidget")
        }
    }
}

// Local timestamp formatter so WaitingWidget and InstanceWidget keep their English WidgetStamp strings unchanged.
private enum ArtifactStamp {
    static func dateTime(_ date: Date, relativeTo now: Date, calendar: Calendar = .current) -> String {
        let style = Date.FormatStyle(calendar: calendar, timeZone: calendar.timeZone).hour().minute()
        let time = date.formatted(style)
        let days = calendar.dateComponents([.day], from: calendar.startOfDay(for: now),
                                           to: calendar.startOfDay(for: date)).day
        if days == 0 { return time }
        if days == 1 { return String(localized: "tomorrow, \(time)", table: "ArtifactWidget") }
        if days == -1 { return String(localized: "yesterday, \(time)", table: "ArtifactWidget") }
        if let days, (-6...6).contains(days) {
            return date.formatted(style.weekday(.abbreviated))
        }
        if calendar.isDate(date, equalTo: now, toGranularity: .year) {
            return date.formatted(style.month(.abbreviated).day())
        }
        return date.formatted(style.year().month(.abbreviated).day())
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
    let ref: WidgetPageRef?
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
        return String(localized: "Artifact", table: "ArtifactWidget")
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
        if !page.doneItems.isEmpty {
            return .allDone(done: page.done ?? page.doneItems.count)
        }
        return trimmedText != nil ? .textOnly : .empty
    }

    private var reasonCopy: (symbol: String, message: String) {
        switch page.reason {
        case "empty":
            ("doc", String(localized: "This page has no text to show here.", table: "ArtifactWidget"))
        case "no_browser":
            ("globe", String(localized: "To read this page, the Mac needs SHAFT's browser: shaft browser install", table: "ArtifactWidget"))
        case "no_summary":
            ("doc.richtext", String(localized: "This kind of page has no summary. Tap to open it.", table: "ArtifactWidget"))
        default:
            ("doc.badge.clock", String(localized: "No summary for this page yet. Tap to open it.", table: "ArtifactWidget"))
        }
    }

    private var problemMessage: String {
        String(localized: "Its summary can't be read. Tap to open.", table: "ArtifactWidget")
    }

    private var refreshStamp: String {
        ArtifactStamp.dateTime(fetchedAt, relativeTo: now)
    }

    private var failureNotice: String? {
        guard let failure else {
            return page.tickFailed ? String(localized: "Not ticked. Tap to open.", table: "ArtifactWidget") : nil
        }
        return "\(failure.message) · \(refreshStamp)"
    }

    private var contentOpacity: Double { failure == nil ? 1 : 0.6 }

    var body: some View {
        if case .openList = state {
            familyBody
        } else {
            familyBody.accessibilityElement(children: .combine)
        }
    }

    @ViewBuilder
    private var familyBody: some View {
        switch family {
        case .systemSmall:
            smallBody
        case .systemLarge:
            largeBody
        default:
            mediumBody
        }
    }

    private func canTick(_ text: String) -> Bool {
        WidgetPageContent.page(page, fetchedAt: fetchedAt, failure: failure).canTick(text, for: ref)
    }

    private func openItem(_ text: String, font: Font) -> some View {
        var intent: TickArtifactItemIntent?
        if canTick(text), let ref, case .artifact(let slug) = ref.target {
            intent = TickArtifactItemIntent(instance: ref.instance, slug: slug, text: text, rev: page.rev)
        }
        return OpenItemRow(text: text, font: font, palette: palette, intent: intent)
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
            let info = reasonCopy
            ViewThatFits(in: .vertical) {
                smallMessageBody(symbol: info.symbol, symbolColor: palette.secondary, message: info.message,
                                 font: .footnote, showTimestamp: true)
                smallMessageBody(symbol: info.symbol, symbolColor: palette.secondary, message: info.message,
                                 font: .caption, showTimestamp: true)
                smallMessageBody(symbol: info.symbol, symbolColor: palette.secondary, message: info.message,
                                 font: .caption2, showTimestamp: true)
                smallMessageBody(symbol: nil, symbolColor: palette.secondary, message: info.message,
                                 font: .caption, showTimestamp: true)
                smallMessageBody(symbol: nil, symbolColor: palette.secondary, message: info.message,
                                 font: .caption2, showTimestamp: true)
                smallMessageBody(symbol: nil, symbolColor: palette.secondary, message: info.message,
                                 font: .caption2, showTimestamp: false)
                smallMessageBody(symbol: nil, symbolColor: palette.secondary, message: info.message,
                                 font: .caption2, showTimestamp: false, allowShrink: true)
            }
        case .problem:
            let message = problemMessage
            ViewThatFits(in: .vertical) {
                smallMessageBody(symbol: "exclamationmark.triangle", symbolColor: palette.warning, message: message,
                                 font: .footnote, showTimestamp: true)
                smallMessageBody(symbol: "exclamationmark.triangle", symbolColor: palette.warning, message: message,
                                 font: .caption, showTimestamp: true)
                smallMessageBody(symbol: nil, symbolColor: palette.warning, message: message,
                                 font: .caption, showTimestamp: true)
                smallMessageBody(symbol: nil, symbolColor: palette.warning, message: message,
                                 font: .caption2, showTimestamp: false)
                smallMessageBody(symbol: nil, symbolColor: palette.warning, message: message,
                                 font: .caption2, showTimestamp: false, allowShrink: true)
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
                Text("\(open) open", tableName: "ArtifactWidget")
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
                        openItem(item, font: rowFont)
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
                let info = reasonCopy
                reasonLine(symbol: showTimestamp ? info.symbol : nil, symbolColor: palette.secondary,
                           message: info.message, font: rowFont, spacing: 5,
                           allowShrink: maxRows == 0 && !showTimestamp)
                    .padding(.top, 5)
                    .opacity(contentOpacity)
            }

            Spacer(minLength: 4)

            if let failureNotice {
                VStack(alignment: .leading, spacing: 2) {
                    if showMore {
                        moreLabel(remaining, font: .caption2)
                            .opacity(contentOpacity)
                    }
                    failureFooter(failureNotice)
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
        .accessibilityElement(children: shown.contains(where: canTick) ? .contain : .combine)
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

    private func smallMessageBody(
        symbol: String?,
        symbolColor: Color,
        message: String,
        font: Font,
        showTimestamp: Bool,
        allowShrink: Bool = false
    ) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title)
                .font(.footnote.weight(.semibold))
                .foregroundStyle(palette.primary)
                .lineLimit(1)
                .privacySensitive()
                .opacity(contentOpacity)

            reasonLine(symbol: symbol, symbolColor: symbolColor, message: message, font: font,
                       spacing: 5, allowShrink: allowShrink)
                .opacity(contentOpacity)

            Spacer(minLength: 4)

            smallFooter(showTimestamp: showTimestamp)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }

    @ViewBuilder
    private func smallFooter(showTimestamp: Bool) -> some View {
        if let failureNotice {
            failureFooter(failureNotice)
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
            if page.doneItems.isEmpty {
                ViewThatFits(in: .vertical) {
                    wideAllDone(done: done, showText: true, textLines: 1, card: false,
                                maxDoneRows: 0, rowFont: .footnote, rowSpacing: 4, divider: false)
                    wideAllDone(done: done, showText: false, textLines: 0, card: false,
                                maxDoneRows: 0, rowFont: .footnote, rowSpacing: 4, divider: false)
                }
            } else {
                ViewThatFits(in: .vertical) {
                    wideAllDone(done: done, showText: true, textLines: 1, card: false,
                                maxDoneRows: 4, rowFont: .footnote, rowSpacing: 3, divider: false)
                    wideAllDone(done: done, showText: true, textLines: 1, card: false,
                                maxDoneRows: 3, rowFont: .footnote, rowSpacing: 3, divider: false)
                    wideAllDone(done: done, showText: true, textLines: 1, card: false,
                                maxDoneRows: 3, rowFont: .caption, rowSpacing: 2, divider: false)
                    wideAllDone(done: done, showText: true, textLines: 1, card: false,
                                maxDoneRows: 2, rowFont: .footnote, rowSpacing: 3, divider: false)
                    wideAllDone(done: done, showText: true, textLines: 1, card: false,
                                maxDoneRows: 2, rowFont: .caption, rowSpacing: 2, divider: false)
                    wideAllDone(done: done, showText: false, textLines: 0, card: false,
                                maxDoneRows: 2, rowFont: .caption, rowSpacing: 2, divider: false)
                    wideAllDone(done: done, showText: false, textLines: 0, card: false,
                                maxDoneRows: 1, rowFont: .caption, rowSpacing: 2, divider: false)
                    wideAllDone(done: done, showText: false, textLines: 0, card: false,
                                maxDoneRows: 0, rowFont: .caption, rowSpacing: 2, divider: false)
                }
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
            let info = reasonCopy
            wideMessageBody(symbol: info.symbol, symbolColor: palette.secondary, message: info.message)
        case .problem:
            wideMessageBody(symbol: "exclamationmark.triangle", symbolColor: palette.warning, message: problemMessage)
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
            if page.doneItems.isEmpty {
                ViewThatFits(in: .vertical) {
                    wideAllDone(done: done, showText: true, textLines: 3, card: true,
                                maxDoneRows: 0, rowFont: .footnote, rowSpacing: 4, divider: false)
                    wideAllDone(done: done, showText: true, textLines: 1, card: true,
                                maxDoneRows: 0, rowFont: .footnote, rowSpacing: 4, divider: false)
                    wideAllDone(done: done, showText: false, textLines: 0, card: false,
                                maxDoneRows: 0, rowFont: .footnote, rowSpacing: 4, divider: false)
                }
            } else {
                ViewThatFits(in: .vertical) {
                    wideAllDone(done: done, showText: true, textLines: 2, card: false,
                                maxDoneRows: 12, rowFont: .subheadline, rowSpacing: 5, divider: true)
                    wideAllDone(done: done, showText: true, textLines: 2, card: false,
                                maxDoneRows: 12, rowFont: .footnote, rowSpacing: 4, divider: true)
                    wideAllDone(done: done, showText: true, textLines: 1, card: false,
                                maxDoneRows: 10, rowFont: .footnote, rowSpacing: 4, divider: true)
                    wideAllDone(done: done, showText: true, textLines: 1, card: false,
                                maxDoneRows: 8, rowFont: .footnote, rowSpacing: 4, divider: true)
                    wideAllDone(done: done, showText: true, textLines: 1, card: false,
                                maxDoneRows: 6, rowFont: .footnote, rowSpacing: 3, divider: true)
                    wideAllDone(done: done, showText: true, textLines: 1, card: false,
                                maxDoneRows: 4, rowFont: .footnote, rowSpacing: 3, divider: true)
                    wideAllDone(done: done, showText: false, textLines: 0, card: false,
                                maxDoneRows: 3, rowFont: .caption, rowSpacing: 2, divider: false)
                    wideAllDone(done: done, showText: false, textLines: 0, card: false,
                                maxDoneRows: 1, rowFont: .caption, rowSpacing: 2, divider: false)
                    wideAllDone(done: done, showText: false, textLines: 0, card: false,
                                maxDoneRows: 0, rowFont: .caption, rowSpacing: 2, divider: false)
                }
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
            let info = reasonCopy
            wideMessageBody(symbol: info.symbol, symbolColor: palette.secondary, message: info.message)
        case .problem:
            wideMessageBody(symbol: "exclamationmark.triangle", symbolColor: palette.warning, message: problemMessage)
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
                        Text("\(openCount) open", tableName: "ArtifactWidget")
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
                            Text("\(openCount) open", tableName: "ArtifactWidget")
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
                        Text("\(openCount) open", tableName: "ArtifactWidget")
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
        let shownOpen = Array(page.items.prefix(maxRows))
        let remaining = max(0, open - shownOpen.count)
        let showMore = !shownOpen.isEmpty && remaining > 0
        // Finished rows fill only the slots left once every open item is shown.
        let doneSlots = remaining == 0 ? max(0, maxRows - shownOpen.count) : 0
        let shownDone = Array(page.doneItems.prefix(doneSlots))
        let hasRows = !shownOpen.isEmpty || !shownDone.isEmpty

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

            if divider, hasRows {
                Rectangle()
                    .fill(palette.hairline)
                    .frame(height: 0.5)
                    .padding(.vertical, 6)
                    .accessibilityHidden(true)
                    .opacity(contentOpacity)
            } else if hasRows {
                Spacer(minLength: 5)
            }

            if hasRows {
                VStack(alignment: .leading, spacing: rowSpacing) {
                    ForEach(Array(shownOpen.enumerated()), id: \.offset) { _, item in
                        openItem(item, font: rowFont)
                    }
                    ForEach(Array(shownDone.enumerated()), id: \.offset) { _, item in
                        DoneItemRow(text: item, font: rowFont, palette: palette)
                    }
                }
                .opacity(contentOpacity)
            } else if page.items.isEmpty && page.doneItems.isEmpty {
                let info = reasonCopy
                reasonLine(symbol: maxRows > 0 ? info.symbol : nil, symbolColor: palette.secondary,
                           message: info.message, font: rowFont, spacing: 6, allowShrink: maxRows == 0)
                    .padding(.top, 6)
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
        .accessibilityElement(children: shownOpen.contains(where: canTick) ? .contain : .combine)
    }

    private func wideAllDone(
        done: Int?,
        showText: Bool,
        textLines: Int,
        card: Bool,
        maxDoneRows: Int,
        rowFont: Font,
        rowSpacing: CGFloat,
        divider: Bool
    ) -> some View {
        let shownDone = Array(page.doneItems.prefix(maxDoneRows))
        let listingDone = !shownDone.isEmpty
        return VStack(alignment: .leading, spacing: listingDone ? 0 : 6) {
            wideHeader(openCount: nil)

            if showText, textLines > 0, let text = trimmedText {
                Text(text)
                    .font(listingDone ? .caption : .footnote)
                    .foregroundStyle(palette.secondary)
                    .lineLimit(textLines)
                    .multilineTextAlignment(.leading)
                    .fixedSize(horizontal: false, vertical: true)
                    .privacySensitive()
                    .opacity(contentOpacity)
                    .padding(.top, listingDone ? 2 : 0)
            }

            if listingDone {
                AllDoneBadge(done: done, compact: true, showSymbol: true, inline: true, palette: palette)
                    .opacity(contentOpacity)
                    .padding(.top, 5)

                if divider {
                    Rectangle()
                        .fill(palette.hairline)
                        .frame(height: 0.5)
                        .padding(.vertical, 6)
                        .accessibilityHidden(true)
                        .opacity(contentOpacity)
                }

                VStack(alignment: .leading, spacing: rowSpacing) {
                    ForEach(Array(shownDone.enumerated()), id: \.offset) { _, item in
                        DoneItemRow(text: item, font: rowFont, palette: palette)
                    }
                }
                .padding(.top, divider ? 0 : 5)
                .opacity(contentOpacity)
            } else {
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

    private func wideMessageBody(symbol: String?, symbolColor: Color, message: String) -> some View {
        ViewThatFits(in: .vertical) {
            wideMessageLayout(symbol: symbol, symbolColor: symbolColor, message: message, font: .subheadline)
            wideMessageLayout(symbol: symbol, symbolColor: symbolColor, message: message, font: .footnote)
            wideMessageLayout(symbol: symbol, symbolColor: symbolColor, message: message, font: .caption)
            wideMessageLayout(symbol: nil, symbolColor: symbolColor, message: message, font: .caption)
            wideMessageLayout(symbol: nil, symbolColor: symbolColor, message: message, font: .caption2)
            wideMessageLayout(symbol: nil, symbolColor: symbolColor, message: message, font: .caption2, allowShrink: true)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }

    private func wideMessageLayout(
        symbol: String?,
        symbolColor: Color,
        message: String,
        font: Font,
        allowShrink: Bool = false
    ) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            wideHeader(openCount: nil)
            reasonLine(symbol: symbol, symbolColor: symbolColor, message: message, font: font,
                       spacing: 6, allowShrink: allowShrink)
                .opacity(contentOpacity)
            Spacer(minLength: 0)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }

    // MARK: - Shared Pieces

    private func reasonLine(
        symbol: String?,
        symbolColor: Color,
        message: String,
        font: Font,
        spacing: CGFloat,
        allowShrink: Bool
    ) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: spacing) {
            if let symbol {
                Image(systemName: symbol)
                    .font(font)
                    .foregroundStyle(symbolColor)
                    .accessibilityHidden(true)
            }
            if allowShrink {
                Text(message)
                    .font(font)
                    .foregroundStyle(palette.secondary)
                    .multilineTextAlignment(.leading)
                    .minimumScaleFactor(0.75)
            } else {
                Text(message)
                    .font(font)
                    .foregroundStyle(palette.secondary)
                    .multilineTextAlignment(.leading)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private var quietRefreshLabel: some View {
        Text(refreshStamp)
            .font(.caption2.monospacedDigit())
            .foregroundStyle(palette.secondary)
            .lineLimit(1)
            .accessibilityLabel(Text("Refreshed \(refreshStamp)", tableName: "ArtifactWidget"))
    }

    private func failureFooter(_ notice: String) -> some View {
        Text(notice)
            .font(.caption2.monospacedDigit())
            .foregroundStyle(palette.warning)
            .lineLimit(3)
            .minimumScaleFactor(0.85)
            .fixedSize(horizontal: false, vertical: true)
    }

    private func moreLabel(_ count: Int, font: Font) -> some View {
        Text("+\(count) more", tableName: "ArtifactWidget")
            .font(font.weight(.medium).monospacedDigit())
            .foregroundStyle(palette.secondary)
            .lineLimit(1)
            .accessibilityLabel(Text("\(count) more open", tableName: "ArtifactWidget"))
    }
}

private struct OpenItemRow: View {
    let text: String
    let font: Font
    let palette: WidgetPalette
    let intent: TickArtifactItemIntent?
    @ScaledMetric(relativeTo: .footnote) private var markSize: CGFloat = 7

    var body: some View {
        let diameter = min(max(markSize, 6), 10)
        let column = min(max(markSize + 3, 9), 13)
        let spacing: CGFloat = 7
        let hitWidth: CGFloat = 32
        let hitSpacing = spacing - 1
        HStack(alignment: .center, spacing: spacing) {
            OpenItemMark(diameter: diameter, palette: palette, isOn: false)
                .frame(width: column, height: column)
                .opacity(intent == nil ? 1 : 0)
                .accessibilityHidden(true)
            Text(text)
                .font(font)
                .foregroundStyle(palette.primary)
                .lineLimit(1)
                .privacySensitive()
                .accessibilityHidden(intent != nil)       // the toggle says it
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .overlay(alignment: .leading) {
            if let intent {
                // Use the row's height. End before the text and extend into the leading margin.
                Toggle(isOn: false, intent: intent) {
                    Text(verbatim: text)
                }
                .toggleStyle(ArtifactTickStyle(diameter: diameter, column: column, palette: palette,
                                               width: hitWidth, trailing: hitSpacing))
                .padding(.leading, column + hitSpacing - hitWidth)
                .accessibilityLabel(Text(verbatim: text))
                .privacySensitive()
            }
        }
    }
}

private struct OpenItemMark: View {
    let diameter: CGFloat
    let palette: WidgetPalette
    let isOn: Bool

    var body: some View {
        Group {
            if isOn {
                Image(systemName: "checkmark.circle.fill")
                    .resizable()
                    .scaledToFit()
                    .foregroundStyle(palette.secondary)
            } else {
                Circle()
                    .strokeBorder(palette.secondary.opacity(0.75), lineWidth: 1.2)
            }
        }
        .frame(width: diameter, height: diameter)
    }
}

private struct ArtifactTickStyle: ToggleStyle {
    let diameter: CGFloat
    let column: CGFloat
    let palette: WidgetPalette
    let width: CGFloat
    let trailing: CGFloat

    func makeBody(configuration: Configuration) -> some View {
        // The Toggle runs the intent: a widget runs no closure of its own.
        Label {
            configuration.label
        } icon: {
            OpenItemMark(diameter: diameter, palette: palette, isOn: configuration.isOn)
        }
        .labelStyle(.iconOnly)
        .frame(width: column)
        .padding(.trailing, trailing)
        .frame(width: width, alignment: .trailing)
        .frame(maxHeight: .infinity)
        .contentShape(Rectangle())
    }
}

private struct DoneItemRow: View {
    let text: String
    let font: Font
    let palette: WidgetPalette
    @ScaledMetric(relativeTo: .footnote) private var markSize: CGFloat = 7

    var body: some View {
        let column = min(max(markSize + 3, 9), 13)
        HStack(alignment: .center, spacing: 7) {
            Image(systemName: "checkmark.circle.fill")
                .resizable()
                .scaledToFit()
                .frame(width: column, height: column)
                .foregroundStyle(palette.secondary)
                .accessibilityLabel(Text("done", tableName: "ArtifactWidget"))
            Text(text)
                .font(font)
                .foregroundStyle(palette.secondary)
                .strikethrough(true, color: palette.secondary)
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
    var inline: Bool = false
    let palette: WidgetPalette

    @ViewBuilder
    private var heading: some View {
        // An empty list has nothing open and nothing done.
        if done == 0 {
            Text("Nothing on the list", tableName: "ArtifactWidget")
        } else {
            Text("All done", tableName: "ArtifactWidget")
        }
    }

    var body: some View {
        if inline {
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                if showSymbol {
                    Image(systemName: "checkmark.circle.fill")
                        .font(.footnote)
                        .foregroundStyle(palette.accent)
                        .widgetAccentable()
                        .accessibilityHidden(true)
                }
                heading
                    .font(.footnote.weight(.semibold))
                    .foregroundStyle(palette.primary)
                    .lineLimit(1)
                if let done, done > 0 {
                    Text("·")
                        .font(.caption)
                        .foregroundStyle(palette.secondary)
                        .accessibilityHidden(true)
                    Text("\(done) done", tableName: "ArtifactWidget")
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(palette.secondary)
                        .lineLimit(1)
                }
            }
        } else {
            HStack(alignment: .center, spacing: compact ? 6 : 8) {
                if showSymbol {
                    Image(systemName: "checkmark.circle.fill")
                        .font(compact ? .subheadline : .title3)
                        .foregroundStyle(palette.accent)
                        .widgetAccentable()
                        .accessibilityHidden(true)
                }
                VStack(alignment: .leading, spacing: 1) {
                    heading
                        .font(compact ? .subheadline.weight(.semibold) : .headline.weight(.semibold))
                        .foregroundStyle(palette.primary)
                        .lineLimit(1)
                        .minimumScaleFactor(0.7)
                    if let done, done > 0 {
                        Text("\(done) done", tableName: "ArtifactWidget")
                            .font((compact ? Font.caption : .subheadline).monospacedDigit())
                            .foregroundStyle(palette.secondary)
                            .lineLimit(1)
                            .minimumScaleFactor(0.7)
                    }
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
            layout(messageFont: .caption2, showSymbol: false, allowShrink: true)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }

    private func layout(messageFont: Font, showSymbol: Bool, allowShrink: Bool = false) -> some View {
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
            if allowShrink {
                Text(message)
                    .font(messageFont)
                    .foregroundStyle(messageColor)
                    .multilineTextAlignment(.leading)
                    .minimumScaleFactor(0.75)
            } else {
                Text(message)
                    .font(messageFont)
                    .foregroundStyle(messageColor)
                    .multilineTextAlignment(.leading)
                    .fixedSize(horizontal: false, vertical: true)
            }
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
        doneItems: ["Free-range eggs", "Olive oil", "Coffee beans"],
        open: 2,
        done: 3,
        updated: recent
    )

    static let allDone = page(
        kind: .artifact,
        title: "Weekend list",
        text: "Saturday market and errands",
        items: [],
        doneItems: ["Milk", "Sourdough bread", "Free-range eggs", "Olive oil", "Coffee beans", "Fresh basil"],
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
        updated: recent,
        reason: "empty"
    )

    static let noBrowserPage = page(
        kind: .artifact,
        title: "Weekend map",
        updated: recent,
        reason: "no_browser"
    )

    static let noSummaryPage = page(
        kind: .artifact,
        title: "Trip slides",
        updated: recent,
        reason: "no_summary"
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
        doneItems: [String] = [],
        open: Int? = nil,
        done: Int? = nil,
        updated: Date? = nil,
        problem: String = "",
        reason: String = ""
    ) -> WidgetPage {
        WidgetPage(kind: kind, title: title, text: text, items: items, doneItems: doneItems,
                   open: open, done: done, updated: updated, problem: problem, reason: reason)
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
    ArtifactEntry(date: ArtifactPreviewData.now, content: .page(ArtifactPreviewData.noBrowserPage, fetchedAt: ArtifactPreviewData.recent, failure: nil), ref: ArtifactPreviewData.listRef, name: "Weekend map")
    ArtifactEntry(date: ArtifactPreviewData.now, content: .page(ArtifactPreviewData.noSummaryPage, fetchedAt: ArtifactPreviewData.recent, failure: nil), ref: ArtifactPreviewData.listRef, name: "Trip slides")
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
    ArtifactEntry(date: ArtifactPreviewData.now, content: .page(ArtifactPreviewData.noBrowserPage, fetchedAt: ArtifactPreviewData.recent, failure: nil), ref: ArtifactPreviewData.listRef, name: "Weekend map")
    ArtifactEntry(date: ArtifactPreviewData.now, content: .page(ArtifactPreviewData.noSummaryPage, fetchedAt: ArtifactPreviewData.recent, failure: nil), ref: ArtifactPreviewData.listRef, name: "Trip slides")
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
    ArtifactEntry(date: ArtifactPreviewData.now, content: .page(ArtifactPreviewData.noBrowserPage, fetchedAt: ArtifactPreviewData.recent, failure: nil), ref: ArtifactPreviewData.listRef, name: "Weekend map")
    ArtifactEntry(date: ArtifactPreviewData.now, content: .page(ArtifactPreviewData.noSummaryPage, fetchedAt: ArtifactPreviewData.recent, failure: nil), ref: ArtifactPreviewData.listRef, name: "Trip slides")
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
