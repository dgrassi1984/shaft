import SHAFTKit
import SwiftUI
import WidgetKit

/// One instance: what it does, its last line, and Write, Dictate and Talk.
struct InstanceWidget: Widget {
    var body: some WidgetConfiguration {
        AppIntentConfiguration(kind: "Instance", intent: ChooseInstanceIntent.self, provider: InstanceProvider()) { entry in
            InstanceWidgetView(entry: entry)
                .containerBackground(Color.canvas, for: .widget)
        }
        .configurationDisplayName("Instance")
        .description("What an instance is doing, its last message, and a way to write, dictate or talk to it.")
        .supportedFamilies([.systemMedium])
        .pushHandler(SHAFTWidgetPush.self)
    }
}

struct InstanceWidgetView: View {
    let entry: SHAFTEntry
    @Environment(\.widgetRenderingMode) private var renderingMode

    private var primaryColor: Color { renderingMode == .fullColor ? Color.textPrimary : .primary }
    private var secondaryColor: Color { renderingMode == .fullColor ? Color.textSecondary : .secondary }
    private var warningColor: Color { renderingMode == .fullColor ? Color.warning : .primary }

    var body: some View {
        switch entry.content {
        case .snapshot(let snapshot, let unreachable):
            if let row = snapshot.instance(entry.instance) {
                InstanceCardView(row: row, fetchedAt: snapshot.fetchedAt, now: entry.date, unreachable: unreachable)
            } else {
                missingInstanceView(name: entry.instance, fetchedAt: snapshot.fetchedAt, unreachable: unreachable)
            }
        case .notPaired:
            statusView(message: "Open SHAFT to pair this iPhone", isWarning: false)
        case .unavailable:
            statusView(message: "Mac not reachable", isWarning: true)
        }
    }

    private func missingInstanceView(name: String?, fetchedAt: Date, unreachable: Bool) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Text(name ?? "Instance")
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(primaryColor)
                    .lineLimit(1)
                    .opacity(unreachable ? 0.6 : 1)
                Spacer(minLength: 4)
                if unreachable {
                    Text(WidgetStamp.unreachable(fetchedAt, relativeTo: entry.date))
                        .font(.caption2.monospacedDigit())
                        .foregroundStyle(warningColor)
                        .lineLimit(1)
                        .minimumScaleFactor(0.85)
                }
            }
            Spacer(minLength: 0)
            Text("Not available. It may be paused or deleted.")
                .font(.subheadline)
                .foregroundStyle(secondaryColor)
                .fixedSize(horizontal: false, vertical: true)
                .opacity(unreachable ? 0.6 : 1)
            Spacer(minLength: 0)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .accessibilityElement(children: .combine)
    }

    private func statusView(message: String, isWarning: Bool) -> some View {
        let tone = isWarning && renderingMode == .fullColor ? Color.warning : secondaryColor
        return VStack(alignment: .leading, spacing: 6) {
            if let name = entry.instance {
                Text(name)
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(primaryColor)
                    .lineLimit(1)
            }
            Spacer(minLength: 0)
            Text(message)
                .font(.subheadline)
                .foregroundStyle(tone)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .accessibilityElement(children: .combine)
    }
}

private struct InstanceCardView: View {
    let row: InstanceRow
    let fetchedAt: Date
    let now: Date
    let unreachable: Bool
    @Environment(\.widgetRenderingMode) private var renderingMode

    private var primaryColor: Color { renderingMode == .fullColor ? Color.textPrimary : .primary }
    private var secondaryColor: Color { renderingMode == .fullColor ? Color.textSecondary : .secondary }
    private var accentColor: Color { renderingMode == .fullColor ? Color.brand : .primary }
    private var warningColor: Color { renderingMode == .fullColor ? Color.warning : .primary }

    private var statusText: String {
        row.replying ? "replying" : row.state
    }

    private var briefText: String? {
        guard let text = row.brief?.lines.first?.text, !text.isEmpty else { return nil }
        return text
    }

    var body: some View {
        ViewThatFits(in: .vertical) {
            cardLayout(showBrief: true, messageLines: 2, buttonHeight: 44, fixTextHeight: true)
            cardLayout(showBrief: true, messageLines: 2, buttonHeight: 36, fixTextHeight: true)
            cardLayout(showBrief: true, messageLines: 1, buttonHeight: 36, fixTextHeight: true)
            cardLayout(showBrief: false, messageLines: 1, buttonHeight: 36, fixTextHeight: false)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }

    private func cardLayout(showBrief: Bool, messageLines: Int, buttonHeight: CGFloat, fixTextHeight: Bool) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            topRegion(showBrief: showBrief, messageLines: messageLines, fixTextHeight: fixTextHeight)
            Spacer(minLength: 6)
            // Keep quick-start buttons active even when the snapshot is stale.
            HStack(spacing: 8) {
                InstanceActionButton(start: .write, instance: row.name, title: "Write", symbol: "square.and.pencil", height: buttonHeight)
                InstanceActionButton(start: .dictate, instance: row.name, title: "Dictate", symbol: "mic", height: buttonHeight)
                InstanceActionButton(start: .talk, instance: row.name, title: "Talk", symbol: "waveform", height: buttonHeight)
            }
        }
    }

    @ViewBuilder
    private func topRegion(showBrief: Bool, messageLines: Int, fixTextHeight: Bool) -> some View {
        let content = VStack(alignment: .leading, spacing: 3) {
            header
            if showBrief, let brief = briefText {
                Text(brief)
                    .font(.caption)
                    .foregroundStyle(secondaryColor)
                    .lineLimit(1)
                    .privacySensitive()
                    .opacity(unreachable ? 0.6 : 1)
            }
            messageText(lines: messageLines, fixTextHeight: fixTextHeight)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .contentShape(Rectangle())

        if let destination = AppLinks.chat(row.name) {
            Link(destination: destination) {
                content
            }
            .accessibilityElement(children: .combine)
        } else {
            content
                .accessibilityElement(children: .combine)
        }
    }

    @ViewBuilder
    private var header: some View {
        if unreachable {
            let notice = WidgetStamp.unreachable(fetchedAt, relativeTo: now)
            ViewThatFits(in: .horizontal) {
                HStack(alignment: .center, spacing: 6) {
                    nameWithDot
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
                    HStack(alignment: .center, spacing: 6) {
                        nameWithDot
                        Spacer(minLength: 4)
                        if !statusText.isEmpty {
                            Text(statusText)
                                .font(.caption)
                                .foregroundStyle(secondaryColor)
                                .lineLimit(1)
                        }
                    }
                    .opacity(0.6)
                    Text(notice)
                        .font(.caption2.monospacedDigit())
                        .foregroundStyle(warningColor)
                        .lineLimit(1)
                        .minimumScaleFactor(0.85)
                }
            }
        } else {
            let rightText = [statusText, WidgetStamp.time(fetchedAt)]
                .filter { !$0.isEmpty }
                .joined(separator: " · ")
            HStack(alignment: .center, spacing: 6) {
                nameWithDot
                Spacer(minLength: 4)
                Text(rightText)
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(secondaryColor)
                    .lineLimit(1)
            }
        }
    }

    private var nameWithDot: some View {
        HStack(alignment: .center, spacing: 6) {
            if row.unread {
                Circle()
                    .fill(accentColor)
                    .frame(width: 8, height: 8)
                    .widgetAccentable()
                    .accessibilityLabel("unread")
            }
            Text(row.name)
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(primaryColor)
                .lineLimit(1)
        }
    }

    @ViewBuilder
    private func messageText(lines: Int, fixTextHeight: Bool) -> some View {
        let hasMessage = !row.line.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        let text = Text(hasMessage ? row.line : "No messages yet")
            .font(.footnote)
            .foregroundStyle(hasMessage ? primaryColor : secondaryColor)
            .lineLimit(lines)
            .multilineTextAlignment(.leading)
            .privacySensitive()
            .opacity(unreachable ? 0.6 : 1)
        if fixTextHeight {
            text.fixedSize(horizontal: false, vertical: true)
        } else {
            text
        }
    }
}

private struct InstanceActionButton: View {
    let start: ChatStartOption
    let instance: String
    let title: String
    let symbol: String
    let height: CGFloat
    @Environment(\.widgetRenderingMode) private var renderingMode

    var body: some View {
        Button(intent: StartChatIntent(start, instance: InstanceEntity(id: instance))) {
            VStack(spacing: height >= 44 ? 2 : 1) {
                Image(systemName: symbol)
                    .font(height >= 44 ? .subheadline : .footnote)
                    .accessibilityHidden(true)
                Text(title)
                    .font(.caption2.weight(.medium))
                    .lineLimit(1)
                    .minimumScaleFactor(0.85)
            }
            .foregroundStyle(renderingMode == .fullColor ? Color.brand : .primary)
            .frame(maxWidth: .infinity, minHeight: height)
            .padding(.horizontal, 4)
            .background {
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .fill(renderingMode == .fullColor ? Color.elevated : Color.primary.opacity(0.12))
            }
            .overlay {
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .strokeBorder(renderingMode == .fullColor ? Color.hairline : Color.primary.opacity(0.25),
                                  lineWidth: renderingMode == .fullColor ? 0.5 : 1)
            }
            .contentShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
        }
        .buttonStyle(.plain)
        .widgetAccentable()
        .accessibilityLabel("\(title) to \(instance)")
    }
}

/// Talk, one tap from the Lock Screen.
struct TalkWidget: Widget {
    var body: some WidgetConfiguration {
        AppIntentConfiguration(kind: "Talk", intent: ChooseInstanceIntent.self, provider: TalkProvider()) { entry in
            Image(systemName: "waveform")
                .font(.title2)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background { AccessoryWidgetBackground().clipShape(Circle()) }
                .widgetURL(entry.link)
                .accessibilityLabel("Talk")
                .containerBackground(.clear, for: .widget)
        }
        .configurationDisplayName("Talk")
        .description("Open SHAFT ready to talk with an instance.")
        .supportedFamilies([.accessoryCircular])
    }
}

/// Nothing to read and nothing to refresh: only the instance chosen. The app reloads it when the pairing changes.
struct TalkProvider: AppIntentTimelineProvider {
    func placeholder(in context: Context) -> SHAFTEntry { SHAFTEntry(date: .now, content: .unavailable) }

    func snapshot(for configuration: ChooseInstanceIntent, in context: Context) async -> SHAFTEntry {
        let credential = try? KeychainStore.forMainBundle().load()
        return SHAFTEntry(date: .now, content: .unavailable, instance: configuration.instance?.id,
                          link: credential.flatMap {
                              ChatStartLink.url(.talk, instance: configuration.instance?.id, credential: $0)
                          })
    }

    func timeline(for configuration: ChooseInstanceIntent, in context: Context) async -> Timeline<SHAFTEntry> {
        Timeline(entries: [await snapshot(for: configuration, in: context)], policy: .never)
    }
}

#if DEBUG
private enum InstancePreviewData {
    static let now = Date(timeIntervalSinceReferenceDate: 819_470_000)

    static let wisp = row(
        name: "wisp",
        state: "working",
        line: "Drafted the summary for tomorrow's schedule and flagged two open items.",
        unread: true,
        brief: InstanceBrief(now: "Preparing the weekly summary")
    )

    static let tundra = row(
        name: "tundra",
        state: "idle",
        line: "",
        unread: false,
        brief: InstanceBrief(last: .init(goal: "Sorted incoming notes", claim: "yes"))
    )

    static let active = WidgetSnapshot(
        fetchedAt: now.addingTimeInterval(-120),
        waiting: [],
        instances: [wisp, tundra]
    )

    static let stale = WidgetSnapshot(
        fetchedAt: now.addingTimeInterval(-26 * 3600),
        waiting: [],
        instances: [wisp, tundra]
    )

    private static func row(
        name: String,
        state: String,
        line: String,
        replying: Bool = false,
        unread: Bool = false,
        brief: InstanceBrief? = nil
    ) -> InstanceRow {
        let json = """
        {"name":"\(name)","state":"\(state)","since":"","model":"demo","usd_today":0,\
        "line":"","last":null,"replying":\(replying),"unread":\(unread),"next_cycle":"","voice_mode":"off"}
        """
        var decoded = try! SHAFTJSON.decoder().decode(InstanceRow.self, from: Data(json.utf8))
        decoded.line = line
        decoded.brief = brief
        return decoded
    }
}

#Preview("Instance", as: .systemMedium) {
    InstanceWidget()
} timeline: {
    SHAFTEntry(date: InstancePreviewData.now, content: .snapshot(InstancePreviewData.active, unreachable: false), instance: "wisp")
    SHAFTEntry(date: InstancePreviewData.now, content: .snapshot(InstancePreviewData.active, unreachable: false), instance: "tundra")
    SHAFTEntry(date: InstancePreviewData.now, content: .snapshot(InstancePreviewData.stale, unreachable: true), instance: "wisp")
    SHAFTEntry(date: InstancePreviewData.now, content: .snapshot(WidgetSnapshot(fetchedAt: InstancePreviewData.now, waiting: [], instances: [InstancePreviewData.tundra]), unreachable: false), instance: "wisp")
    SHAFTEntry(date: InstancePreviewData.now, content: .notPaired, instance: "wisp")
    SHAFTEntry(date: InstancePreviewData.now, content: .unavailable, instance: "wisp")
}
#endif
