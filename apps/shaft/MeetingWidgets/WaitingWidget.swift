import SHAFTKit
import SwiftUI
import WidgetKit

/// Everything that waits for the operator: the Home Screen (small, medium) and the Lock Screen.
struct WaitingWidget: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "Waiting", provider: WaitingProvider()) { entry in
            WaitingWidgetView(entry: entry)
                .containerBackground(Color.canvas, for: .widget)
        }
        .configurationDisplayName("Waiting for You")
        .description("Approvals, questions and due reminders. Complete a reminder without opening SHAFT.")
        .supportedFamilies([.systemSmall, .systemMedium, .accessoryRectangular, .accessoryCircular, .accessoryInline])
        .pushHandler(SHAFTWidgetPush.self)
    }
}

struct WaitingWidgetView: View {
    let entry: SHAFTEntry
    @Environment(\.widgetFamily) private var family
    @Environment(\.widgetRenderingMode) private var renderingMode

    var body: some View {
        switch entry.content {
        case .snapshot(let snapshot, let unreachable):
            snapshotBody(snapshot, unreachable: unreachable)
        case .notPaired:
            statusBody(message: "Open SHAFT to pair this iPhone", shortCircular: "Pair", isWarning: false)
        case .unavailable:
            statusBody(message: "Mac not reachable", shortCircular: "Offline", isWarning: true)
        }
    }

    @ViewBuilder
    private func snapshotBody(_ snapshot: WidgetSnapshot, unreachable: Bool) -> some View {
        switch family {
        case .systemSmall:
            WaitingSmallView(snapshot: snapshot, now: entry.date, unreachable: unreachable)
                .widgetURL(AppLinks.waiting)
        case .systemMedium:
            WaitingMediumView(snapshot: snapshot, now: entry.date, unreachable: unreachable)
                .widgetURL(AppLinks.waiting)
        case .accessoryRectangular:
            WaitingAccessoryRectangularView(snapshot: snapshot, now: entry.date, unreachable: unreachable)
                .widgetURL(AppLinks.waiting)
        case .accessoryCircular:
            WaitingAccessoryCircularView(count: snapshot.waiting.count, unreachable: unreachable)
                .widgetURL(AppLinks.waiting)
        case .accessoryInline:
            Text(unreachable ? "Mac not reachable" : snapshot.waiting.isEmpty ? "Nothing waiting"
                : "\(snapshot.waiting.count) waiting")
                .widgetURL(AppLinks.waiting)
        default:
            WaitingMediumView(snapshot: snapshot, now: entry.date, unreachable: unreachable)
                .widgetURL(AppLinks.waiting)
        }
    }

    @ViewBuilder
    private func statusBody(message: String, shortCircular: String, isWarning: Bool) -> some View {
        let primary = renderingMode == .fullColor ? Color.textPrimary : Color.primary
        let secondary = renderingMode == .fullColor ? Color.textSecondary : Color.secondary
        let tone = isWarning && renderingMode == .fullColor ? Color.warning : secondary

        switch family {
        case .accessoryInline:
            Text(message)
        case .accessoryCircular:
            ZStack {
                AccessoryWidgetBackground()
                Text(shortCircular)
                    .font(.caption2.weight(.medium))
                    .lineLimit(1)
                    .minimumScaleFactor(0.7)
                    .padding(4)
            }
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(message)
        case .accessoryRectangular:
            VStack(alignment: .leading, spacing: 2) {
                Text("Waiting for You")
                    .font(.caption.weight(.semibold))
                    .lineLimit(1)
                Text(message)
                    .font(.caption)
                    .foregroundStyle(tone)
                    .lineLimit(2)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .accessibilityElement(children: .combine)
        default:
            VStack(alignment: .leading, spacing: 6) {
                Text(family == .systemSmall ? "Waiting" : "Waiting for You")
                    .font(.footnote.weight(.semibold))
                    .foregroundStyle(primary)
                    .lineLimit(1)
                Spacer(minLength: 0)
                Text(message)
                    .font(.subheadline)
                    .foregroundStyle(tone)
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 0)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading)
            .accessibilityElement(children: .combine)
        }
    }
}

/// Locale-aware timestamps shared by the widgets; never hard-codes 24-hour clocks.
enum WidgetStamp {
    static func time(_ date: Date) -> String {
        date.formatted(.dateTime.hour().minute())
    }

    static func dateTime(_ date: Date, relativeTo now: Date, calendar: Calendar = .current) -> String {
        let style = Date.FormatStyle(calendar: calendar, timeZone: calendar.timeZone).hour().minute()
        let time = date.formatted(style)
        let days = calendar.dateComponents([.day], from: calendar.startOfDay(for: now),
                                           to: calendar.startOfDay(for: date)).day
        if days == 0 { return time }
        if days == 1 { return "tomorrow, \(time)" }
        if days == -1 { return "yesterday, \(time)" }
        if let days, (-6...6).contains(days) {
            return date.formatted(style.weekday(.abbreviated))
        }
        if calendar.isDate(date, equalTo: now, toGranularity: .year) {
            return date.formatted(style.month(.abbreviated).day())
        }
        return date.formatted(style.year().month(.abbreviated).day())
    }

    static func nextReminder(_ date: Date, relativeTo now: Date, calendar: Calendar = .current) -> String {
        if calendar.isDate(date, inSameDayAs: now) {
            let style = Date.FormatStyle(calendar: calendar, timeZone: calendar.timeZone).hour().minute()
            return "Next reminder today, \(date.formatted(style))"
        }
        return "Next reminder \(dateTime(date, relativeTo: now, calendar: calendar))"
    }

    static func unreachable(_ fetchedAt: Date, relativeTo now: Date, calendar: Calendar = .current) -> String {
        "Mac not reachable · \(dateTime(fetchedAt, relativeTo: now, calendar: calendar))"
    }
}

private enum WaitingWidgetCopy {
    static func kindCount(_ kind: WaitingItem.Kind?, count: Int) -> String {
        switch kind {
        case .approval: count == 1 ? "1 approval" : "\(count) approvals"
        case .question: count == 1 ? "1 question" : "\(count) questions"
        case .ask: count == 1 ? "1 ask" : "\(count) asks"
        case .draft: count == 1 ? "1 draft" : "\(count) drafts"
        case .reminder: count == 1 ? "1 reminder" : "\(count) reminders"
        case .contact: count == 1 ? "1 message" : "\(count) messages"
        case .login: count == 1 ? "1 login" : "\(count) logins"
        case .ssh: count == 1 ? "1 SSH host" : "\(count) SSH hosts"
        case .meeting: count == 1 ? "1 meeting" : "\(count) meetings"
        case nil: "\(count) other"
        }
    }

    static func kindAccessibilityName(_ kind: WaitingItem.Kind?) -> String {
        switch kind {
        case .approval: "Approval"
        case .question, .ask: "Question"
        case .draft: "Draft"
        case .reminder: "Reminder"
        case .contact: "Message"
        case .login: "Login"
        case .ssh: "SSH host"
        case .meeting: "Meeting"
        case nil: "Waiting item"
        }
    }

    static func symbol(for kind: WaitingItem.Kind?) -> String {
        switch kind {
        case .approval: "checkmark.seal"
        case .question: "questionmark.bubble"
        case .ask: "text.bubble"
        case .draft: "envelope"
        case .reminder: "circle"
        case .contact: "person"
        case .login: "key"
        case .ssh: "terminal"
        case .meeting: "waveform"
        case nil: "ellipsis.circle"
        }
    }

    static func detail(for item: WaitingItem, now: Date) -> String? {
        var parts: [String] = []
        if let instance = item.instance, !instance.isEmpty {
            parts.append(instance)
        }
        switch item.knownKind {
        case .reminder:
            if let at = item.at {
                parts.append("due \(WidgetStamp.dateTime(at, relativeTo: now))")
            }
        case .approval:
            if let until = item.until {
                parts.append("until \(WidgetStamp.dateTime(until, relativeTo: now))")
            }
        case .login, .ssh, .meeting:
            if let detail = item.detail { parts.append(detail) }
        case .question, .ask, .draft, .contact, nil:
            break
        }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }
}

private struct WaitingSmallView: View {
    let snapshot: WidgetSnapshot
    let now: Date
    let unreachable: Bool
    @Environment(\.widgetRenderingMode) private var renderingMode

    private var primaryColor: Color { renderingMode == .fullColor ? Color.textPrimary : .primary }
    private var secondaryColor: Color { renderingMode == .fullColor ? Color.textSecondary : .secondary }
    private var accentColor: Color { renderingMode == .fullColor ? Color.brand : .primary }
    private var warningColor: Color { renderingMode == .fullColor ? Color.warning : .primary }

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            if snapshot.waiting.isEmpty {
                emptyContent
                    .opacity(unreachable ? 0.6 : 1)
            } else {
                ViewThatFits(in: .vertical) {
                    countContent(countFont: .largeTitle.weight(.semibold), maxKindLines: 3)
                    countContent(countFont: .title.weight(.semibold), maxKindLines: 3)
                    countContent(countFont: .title2.weight(.semibold), maxKindLines: 2)
                    countContent(countFont: .title2.weight(.semibold), maxKindLines: 0)
                }
                .opacity(unreachable ? 0.6 : 1)
            }
            if unreachable {
                Spacer(minLength: 2)
                Text(WidgetStamp.unreachable(snapshot.fetchedAt, relativeTo: now))
                    .font(.caption2.monospacedDigit())
                    .foregroundStyle(warningColor)
                    .lineLimit(2)
                    .minimumScaleFactor(0.85)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .accessibilityElement(children: .combine)
    }

    private var emptyContent: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("Waiting")
                .font(.footnote.weight(.semibold))
                .foregroundStyle(primaryColor)
                .lineLimit(1)
            Spacer(minLength: 4)
            Text("Nothing waiting")
                .font(.subheadline.weight(.medium))
                .foregroundStyle(primaryColor)
            if let next = snapshot.nextReminder {
                Text(WidgetStamp.nextReminder(next, relativeTo: now))
                    .font(.caption)
                    .foregroundStyle(secondaryColor)
                    .lineLimit(2)
                    .privacySensitive()
            }
            Spacer(minLength: 0)
        }
    }

    private func countContent(countFont: Font, maxKindLines: Int) -> some View {
        let kinds = Array(snapshot.waitingByKind.prefix(maxKindLines))
        return VStack(alignment: .leading, spacing: 2) {
            Text("Waiting")
                .font(.footnote.weight(.semibold))
                .foregroundStyle(primaryColor)
                .lineLimit(1)
            Text("\(snapshot.waiting.count)")
                .font(countFont.monospacedDigit())
                .foregroundStyle(accentColor)
                .lineLimit(1)
                .widgetAccentable()
            if !kinds.isEmpty {
                Spacer(minLength: 2)
                VStack(alignment: .leading, spacing: 1) {
                    ForEach(Array(kinds.enumerated()), id: \.offset) { _, entry in
                        Text(WaitingWidgetCopy.kindCount(entry.kind, count: entry.count))
                            .font(.caption)
                            .foregroundStyle(secondaryColor)
                            .lineLimit(1)
                    }
                }
            }
            Spacer(minLength: 0)
        }
    }
}

private struct WaitingMediumView: View {
    let snapshot: WidgetSnapshot
    let now: Date
    let unreachable: Bool
    @Environment(\.widgetRenderingMode) private var renderingMode

    private var primaryColor: Color { renderingMode == .fullColor ? Color.textPrimary : .primary }
    private var secondaryColor: Color { renderingMode == .fullColor ? Color.textSecondary : .secondary }
    private var accentColor: Color { renderingMode == .fullColor ? Color.brand : .primary }
    private var warningColor: Color { renderingMode == .fullColor ? Color.warning : .primary }

    var body: some View {
        if snapshot.waiting.isEmpty {
            VStack(alignment: .leading, spacing: 6) {
                header
                Spacer(minLength: 4)
                VStack(alignment: .leading, spacing: 2) {
                    Text("Nothing waiting")
                        .font(.subheadline.weight(.medium))
                        .foregroundStyle(primaryColor)
                    if let next = snapshot.nextReminder {
                        Text(WidgetStamp.nextReminder(next, relativeTo: now))
                            .font(.caption)
                            .foregroundStyle(secondaryColor)
                            .lineLimit(2)
                            .privacySensitive()
                    }
                }
                .opacity(unreachable ? 0.6 : 1)
                .accessibilityElement(children: .combine)
                Spacer(minLength: 0)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        } else {
            ViewThatFits(in: .vertical) {
                itemList(maxItems: 2, showDetail: true, titleFont: .subheadline, detailFont: .caption)
                itemList(maxItems: 2, showDetail: true, titleFont: .footnote, detailFont: .caption2)
                itemList(maxItems: 2, showDetail: false, titleFont: .subheadline, detailFont: .caption)
                itemList(maxItems: 1, showDetail: false, titleFont: .footnote, detailFont: .caption2)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        }
    }

    @ViewBuilder
    private var header: some View {
        if unreachable {
            let notice = WidgetStamp.unreachable(snapshot.fetchedAt, relativeTo: now)
            ViewThatFits(in: .horizontal) {
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Text("Waiting for You")
                        .font(.footnote.weight(.semibold))
                        .foregroundStyle(primaryColor)
                        .lineLimit(1)
                        .fixedSize(horizontal: true, vertical: false)
                        .opacity(0.6)
                    Spacer(minLength: 4)
                    Text(notice)
                        .font(.caption2.monospacedDigit())
                        .foregroundStyle(warningColor)
                        .lineLimit(1)
                        .fixedSize(horizontal: true, vertical: false)
                }
                VStack(alignment: .leading, spacing: 1) {
                    Text("Waiting for You")
                        .font(.footnote.weight(.semibold))
                        .foregroundStyle(primaryColor)
                        .lineLimit(1)
                        .opacity(0.6)
                    Text(notice)
                        .font(.caption2.monospacedDigit())
                        .foregroundStyle(warningColor)
                        .lineLimit(1)
                        .minimumScaleFactor(0.85)
                }
            }
            .accessibilityElement(children: .combine)
        } else {
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Text("Waiting for You")
                    .font(.footnote.weight(.semibold))
                    .foregroundStyle(primaryColor)
                    .lineLimit(1)
                Spacer(minLength: 4)
                HStack(spacing: 4) {
                    if !snapshot.waiting.isEmpty {
                        Text("\(snapshot.waiting.count)")
                            .font(.caption.weight(.semibold).monospacedDigit())
                            .foregroundStyle(accentColor)
                            .widgetAccentable()
                        Text("·")
                            .font(.caption)
                            .foregroundStyle(secondaryColor)
                    }
                    Text(WidgetStamp.time(snapshot.fetchedAt))
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(secondaryColor)
                }
                .lineLimit(1)
            }
            .accessibilityElement(children: .combine)
        }
    }

    private func itemList(maxItems: Int, showDetail: Bool, titleFont: Font, detailFont: Font) -> some View {
        let shown = snapshot.highlights(maxItems)
        let extra = snapshot.waiting.count - shown.count
        return VStack(alignment: .leading, spacing: 0) {
            header
            Spacer(minLength: 4)
            VStack(alignment: .leading, spacing: showDetail ? 6 : 4) {
                ForEach(shown) { item in
                    WaitingMediumRow(
                        item: item,
                        now: now,
                        unreachable: unreachable,
                        showDetail: showDetail,
                        titleFont: titleFont,
                        detailFont: detailFont
                    )
                }
            }
            .opacity(unreachable ? 0.6 : 1)
            if extra > 0 {
                Spacer(minLength: 4)
                Link(destination: AppLinks.waiting) {
                    Text("\(extra) more")
                        .font(detailFont.weight(.medium))
                        .foregroundStyle(accentColor)
                        .widgetAccentable()
                        .lineLimit(1)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .opacity(unreachable ? 0.6 : 1)
            } else {
                Spacer(minLength: 0)
            }
        }
    }
}

private struct WaitingMediumRow: View {
    let item: WaitingItem
    let now: Date
    let unreachable: Bool
    let showDetail: Bool
    let titleFont: Font
    let detailFont: Font
    @Environment(\.widgetRenderingMode) private var renderingMode

    private var primaryColor: Color { renderingMode == .fullColor ? Color.textPrimary : .primary }
    private var secondaryColor: Color { renderingMode == .fullColor ? Color.textSecondary : .secondary }
    private var accentColor: Color { renderingMode == .fullColor ? Color.brand : .primary }

    var body: some View {
        if item.knownKind == .reminder {
            HStack(alignment: .center, spacing: 0) {
                // Keep a real 44x44 pt button frame for WidgetKit hit-testing while pulling
                // its leading edge into the widget margin so all row titles stay aligned.
                Button(intent: CompleteReminderIntent(item)) {
                    Image(systemName: "circle")
                        .font(titleFont)
                        .foregroundStyle(accentColor)
                        .frame(minWidth: 44, minHeight: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .widgetAccentable()
                .disabled(unreachable)
                .padding(.leading, -10)
                .padding(.vertical, showDetail ? -7 : -10)
                .accessibilityLabel("Complete \(item.title)")

                Link(destination: AppLinks.link(to: item)) {
                    textColumn
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .contentShape(Rectangle())
                }
                .accessibilityElement(children: .combine)
            }
        } else {
            Link(destination: AppLinks.link(to: item)) {
                HStack(alignment: .center, spacing: 10) {
                    Image(systemName: WaitingWidgetCopy.symbol(for: item.knownKind))
                        .font(titleFont)
                        .foregroundStyle(secondaryColor)
                        .frame(width: 24)
                        .accessibilityLabel(WaitingWidgetCopy.kindAccessibilityName(item.knownKind))
                    textColumn
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .contentShape(Rectangle())
            }
            .accessibilityElement(children: .combine)
        }
    }

    private var textColumn: some View {
        VStack(alignment: .leading, spacing: 1) {
            Text(item.title)
                .font(titleFont.weight(.medium))
                .foregroundStyle(primaryColor)
                .lineLimit(1)
                .privacySensitive()
            if showDetail, let detail = WaitingWidgetCopy.detail(for: item, now: now) {
                Text(detail)
                    .font(detailFont)
                    .foregroundStyle(secondaryColor)
                    .lineLimit(1)
                    .privacySensitive()
            }
        }
    }
}

private struct WaitingAccessoryRectangularView: View {
    let snapshot: WidgetSnapshot
    let now: Date
    let unreachable: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 1) {
            Group {
                if snapshot.waiting.isEmpty {
                    Text("Nothing waiting")
                        .font(.footnote.weight(.semibold))
                        .lineLimit(1)
                    if let next = snapshot.nextReminder {
                        Text(WidgetStamp.nextReminder(next, relativeTo: now))
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                            .privacySensitive()
                    }
                } else {
                    HStack(spacing: 0) {
                        Text("Waiting for you: ")
                        Text("\(snapshot.waiting.count)")
                            .monospacedDigit()
                            .widgetAccentable()
                    }
                    .font(.footnote.weight(.semibold))
                    .lineLimit(1)

                    ForEach(snapshot.highlights(unreachable ? 1 : 2)) { item in
                        Text(item.title)
                            .font(.caption)
                            .lineLimit(1)
                            .privacySensitive()
                    }
                }
            }
            .opacity(unreachable ? 0.6 : 1)
            if unreachable {
                Text(WidgetStamp.unreachable(snapshot.fetchedAt, relativeTo: now))
                    .font(.caption2.monospacedDigit())
                    .foregroundStyle(Color.warning)
                    .lineLimit(1)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading)
        .accessibilityElement(children: .combine)
    }
}

private struct WaitingAccessoryCircularView: View {
    let count: Int
    let unreachable: Bool

    var body: some View {
        ZStack {
            AccessoryWidgetBackground()
            VStack(spacing: 0) {
                Text("\(count)")
                    .font(.title2.weight(.semibold).monospacedDigit())
                    .lineLimit(1)
                    .minimumScaleFactor(0.7)
                    .widgetAccentable()
                Text(unreachable ? "offline" : "waiting")
                    .font(.caption2)
                    .lineLimit(1)
                    .minimumScaleFactor(0.7)
            }
            .opacity(unreachable ? 0.6 : 1)
            .padding(.horizontal, 8)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(accessibilityText)
    }

    private var accessibilityText: String {
        let base = count == 0 ? "Nothing waiting" : "\(count) waiting"
        return unreachable ? "\(base), Mac not reachable" : base
    }
}

#if DEBUG
private enum WaitingPreviewData {
    static let now = Date(timeIntervalSinceReferenceDate: 819_470_000)

    static let full = WidgetSnapshot(
        fetchedAt: now.addingTimeInterval(-180),
        waiting: [
            WaitingItem(
                kind: "reminder",
                itemID: "rem-1",
                instance: "wisp",
                title: "Review weekly invoice batch",
                at: now.addingTimeInterval(-900)
            ),
            WaitingItem(
                kind: "approval",
                itemID: "app-1",
                instance: "tundra",
                title: "Send calendar invite for Friday",
                until: now.addingTimeInterval(3 * 3600)
            ),
            WaitingItem(
                kind: "question",
                itemID: "q-1",
                instance: "wisp",
                title: "Archive the Q3 folder?",
                cid: "from"
            ),
            WaitingItem(
                kind: "contact",
                itemID: "c-1",
                instance: "tundra",
                title: "Reply about Friday schedule"
            ),
        ],
        instances: []
    )

    static let emptyWithNext = WidgetSnapshot(
        fetchedAt: now.addingTimeInterval(-60),
        waiting: [],
        instances: [],
        nextReminder: now.addingTimeInterval(24 * 3600)
    )

    static let stale = WidgetSnapshot(
        fetchedAt: now.addingTimeInterval(-26 * 3600),
        waiting: Array(full.waiting.prefix(2)),
        instances: []
    )
}

#Preview("Small", as: .systemSmall) {
    WaitingWidget()
} timeline: {
    SHAFTEntry(date: WaitingPreviewData.now, content: .snapshot(WaitingPreviewData.full, unreachable: false))
    SHAFTEntry(date: WaitingPreviewData.now, content: .snapshot(WaitingPreviewData.emptyWithNext, unreachable: false))
    SHAFTEntry(date: WaitingPreviewData.now, content: .snapshot(WaitingPreviewData.stale, unreachable: true))
    SHAFTEntry(date: WaitingPreviewData.now, content: .notPaired)
    SHAFTEntry(date: WaitingPreviewData.now, content: .unavailable)
}

#Preview("Medium", as: .systemMedium) {
    WaitingWidget()
} timeline: {
    SHAFTEntry(date: WaitingPreviewData.now, content: .snapshot(WaitingPreviewData.full, unreachable: false))
    SHAFTEntry(date: WaitingPreviewData.now, content: .snapshot(WaitingPreviewData.emptyWithNext, unreachable: false))
    SHAFTEntry(date: WaitingPreviewData.now, content: .snapshot(WaitingPreviewData.stale, unreachable: true))
    SHAFTEntry(date: WaitingPreviewData.now, content: .notPaired)
    SHAFTEntry(date: WaitingPreviewData.now, content: .unavailable)
}

#Preview("Rectangular", as: .accessoryRectangular) {
    WaitingWidget()
} timeline: {
    SHAFTEntry(date: WaitingPreviewData.now, content: .snapshot(WaitingPreviewData.full, unreachable: false))
    SHAFTEntry(date: WaitingPreviewData.now, content: .snapshot(WaitingPreviewData.emptyWithNext, unreachable: false))
    SHAFTEntry(date: WaitingPreviewData.now, content: .snapshot(WaitingPreviewData.stale, unreachable: true))
}

#Preview("Circular", as: .accessoryCircular) {
    WaitingWidget()
} timeline: {
    SHAFTEntry(date: WaitingPreviewData.now, content: .snapshot(WaitingPreviewData.full, unreachable: false))
    SHAFTEntry(date: WaitingPreviewData.now, content: .snapshot(WaitingPreviewData.emptyWithNext, unreachable: false))
    SHAFTEntry(date: WaitingPreviewData.now, content: .unavailable)
}

#Preview("Inline", as: .accessoryInline) {
    WaitingWidget()
} timeline: {
    SHAFTEntry(date: WaitingPreviewData.now, content: .snapshot(WaitingPreviewData.full, unreachable: false))
    SHAFTEntry(date: WaitingPreviewData.now, content: .snapshot(WaitingPreviewData.emptyWithNext, unreachable: false))
}
#endif
