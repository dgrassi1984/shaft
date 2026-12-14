import SHAFTKit
import SwiftUI
#if os(iOS)
import UIKit
#endif

extension Color {
    static let canvas = Color("canvas")
    static let elevated = Color("elevated")
    static let hairline = Color("hairline")
    static let operatorChip = Color("operator")
    static let textPrimary = Color("textPrimary")
    static let textSecondary = Color("textSecondary")
    static let textTertiary = Color("textTertiary")
    static let brand = Color("accent")
    static let onAccent = Color("onAccent")
    static let warning = Color("warning")
    static let danger = Color("danger")
    static let codeKeyword = Color("codeKeyword")
    static let codeString = Color("codeString")
    static let codeComment = Color("codeComment")
    static let codeNumber = Color("codeNumber")
    /// A commented passage in a document: `accent` at low strength, behind `textPrimary` (spec §5).
    static let passage = Color("accent").opacity(0.18)
    /// The selected row of a chat list: a quiet lift over `elevated`, never the system's accent. `textPrimary` and
    /// `textSecondary` keep their full contrast on it (pinned by the contrast test); unread stays the accent dot.
    static let rowSelected = Color("hairline")
}

/// Chat opens documents here and web links outside; the web shows other links as text.
enum ChatLink {
    /// A Markdown document in the instance's notes/docs folder, relative to that folder.
    static func document(_ url: URL) -> String? {
        guard url.scheme == nil, url.host == nil else { return nil }
        var path = url.path(percentEncoded: false)
        if path.isEmpty { path = url.relativePath.removingPercentEncoding ?? url.relativePath }
        if path.hasPrefix("./") {
            path.removeFirst(2)
        } else if path.hasPrefix("/") {
            path.removeFirst()
        }
        guard path.hasPrefix("notes/docs/") else { return nil }
        let document = String(path.dropFirst("notes/docs/".count))
        guard !document.isEmpty, document.lowercased().hasSuffix(".md"),
              document.split(separator: "/", omittingEmptySubsequences: false).allSatisfy({
                  !$0.isEmpty && $0 != "." && $0 != ".."
              }) else { return nil }
        return document
    }

    /// Only the schemes the web allows may open outside the chat.
    static func opensOutside(_ url: URL) -> Bool {
        ["http", "https", "mailto"].contains(url.scheme?.lowercased() ?? "")
    }
}

/// The native apps' shared type, spacing and shape.
enum Design {
    static let measure: CGFloat = 620

    enum Space {
        @MainActor static var gutter: CGFloat {
            #if os(iOS)
            UIDevice.current.userInterfaceIdiom == .phone ? 16 : 24
            #else
            24
            #endif
        }
        static let turn: CGFloat = 20
        static let inTurn: CGFloat = 8
        static let s4: CGFloat = 4
        static let s8: CGFloat = 8
        static let s12: CGFloat = 12
        static let s16: CGFloat = 16
        static let s20: CGFloat = 20
        static let s24: CGFloat = 24
    }

    enum Composer {
        static let horizontalInset: CGFloat = 12
        /// Round the text inside its field, where a scrolled line dissolves (spec §4's 9 pt with `clipInset`).
        static let textInset: CGFloat = 6
        /// Between the field and the capsule: a scrolled line never reaches the capsule's edge.
        static let clipInset: CGFloat = 3
    }

    /// The header's controls: the height of the system's glass buttons, which the title's capsule matches, what that
    /// capsule keeps inside its curve, and how far below the header and above the composer the feed fades out.
    enum Header {
        static let height: CGFloat = {
            #if os(iOS)
            44
            #else
            36
            #endif
        }()
        static let titleInset: CGFloat = 16
        /// The least between the title's capsule and the toolbar items beside it.
        static let titleGap: CGFloat = 8
        static let fade: CGFloat = 32
    }

    enum Footer {
        static let icon: CGFloat = {
            #if os(iOS)
            13
            #else
            10
            #endif
        }()
        /// A footer's 28 pt row draws about 14 pt of time and icons: this much of it at each end is only target.
        static let slack: CGFloat = 7
    }

    enum Radius {
        static let chip: CGFloat = 18
        static let composer: CGFloat = 24
        static let card: CGFloat = 10
        /// A message bubble in a contact conversation.
        static let bubble: CGFloat = 14
        static let pill: CGFloat = 6
        /// A legend or row swatch, and the chart callout's colour chips.
        static let swatch: CGFloat = 2
        /// A thin marker on a gauge (the pace tick).
        static let tick: CGFloat = 1
    }

    enum Text {
        static let prose: Font = .body
        static let code: Font = .system(.body, design: .monospaced).scaled(by: 0.88)
        static let table: Font = .subheadline.monospacedDigit()
        static let metadata: Font = .caption2.monospacedDigit()
        static let pill: Font = .caption.weight(.medium)
        static let lineSpacing: CGFloat = 4
        static let paragraphSpacing: CGFloat = 10

        static func heading(_ level: Int) -> Font {
            switch level {
            case 1: .body.scaled(by: 1.25).bold()
            case 2: .body.scaled(by: 1.12).weight(.semibold)
            default: .body.scaled(by: 1.02).weight(.semibold)
            }
        }

        static let headingSpaceAbove: CGFloat = 1
        static let headingSpaceBelow: CGFloat = 0.35
    }

    enum Motion {
        static let spring: Animation = .spring(duration: 0.22, bounce: 0)
    }
}

/// Shared scaling keeps the feed's resting margins and its overlays in agreement.
struct FeedMetrics: DynamicProperty {
    @ScaledMetric(relativeTo: .body) var fade = Design.Header.fade
    @ScaledMetric(relativeTo: .caption) var pillHeight = Design.Space.s24 + Design.Space.s12

    var pillClearance: CGFloat { pillHeight + Design.Space.s4 }
}

extension View {
    func elevatedBlock() -> some View {
        background(Color.elevated, in: RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous))
    }

    func pill() -> some View {
        background(Color.elevated, in: RoundedRectangle(cornerRadius: Design.Radius.pill, style: .continuous))
    }

    /// A 44 pt target that takes no layout (spec §2.5): put it on a Button's label, which keeps its own compact size.
    /// On the Mac, where a pointer needs no finger's room and a click does not reach past a view's frame, the label is
    /// laid out at a compact 28 pt.
    func quietHitArea() -> some View {
        modifier(QuietHitArea())
    }
}

/// Where the feed ends, the same on every platform and under Reduce Transparency: text fades into `canvas` over
/// a body-scaled `Header.fade` under the header and above the composer, and the glass sits on solid `canvas` (operator's decision of
/// 2026-11-04, beyond spec §2.4). It is one plain gradient over the feed, with the system's scroll edge hidden: that edge
/// left a blurred, half-cut line under the bar. `FeedView` keeps a resting feed clear of both fades.
extension View {
    /// `floating` (the Latest pill) sits on solid canvas, with the fade above it while it shows.
    func feedEdges<Floating: View>(pillVisible: Bool, @ViewBuilder floating: () -> Floating) -> some View {
        overlay(alignment: .top) { HeaderFade() }
            .overlay(alignment: .bottom) { FooterFade(pillVisible: pillVisible, floating: floating()) }
    }

    /// Behind a bar over the feed's foot: solid to the bottom of the screen.
    func feedFloor() -> some View {
        background(Color.canvas.ignoresSafeArea(edges: .bottom))
    }

    /// Text in a sideways scroll view on an `elevated` block fades at an edge with more beyond it (an overlay scroller
    /// only shows while scrolling; the Mac's text blocks do the same in `MessageBlockScrollView`).
    func sidewaysFade() -> some View {
        modifier(SidewaysFade())
    }
}

/// `canvas`, eased out from the bar: a straight ramp shows a line where it starts.
private func canvasFade(from start: UnitPoint, to end: UnitPoint) -> LinearGradient {
    LinearGradient(stops: [
        .init(color: .canvas, location: 0),
        .init(color: .canvas.opacity(0.84), location: 0.25),
        .init(color: .canvas.opacity(0.5), location: 0.5),
        .init(color: .canvas.opacity(0.16), location: 0.75),
        .init(color: .canvas.opacity(0), location: 1),
    ], startPoint: start, endPoint: end)
}

private struct HeaderFade: View {
    private var metrics = FeedMetrics()

    var body: some View {
        canvasFade(from: .top, to: .bottom)
            .frame(height: metrics.fade)
            .background(alignment: .bottom) {
                Color.canvas
                    .padding(.bottom, metrics.fade)
                    .ignoresSafeArea(edges: .top)
            }
            .allowsHitTesting(false)
            .accessibilityHidden(true)
    }
}

private struct FooterFade<Floating: View>: View {
    let pillVisible: Bool
    let floating: Floating
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    private var metrics = FeedMetrics()

    var body: some View {
        VStack(spacing: 0) {
            canvasFade(from: .bottom, to: .top)
                .frame(height: metrics.fade)
            Color.canvas.frame(height: pillVisible ? metrics.pillClearance : 0)
        }
        .allowsHitTesting(false)
        .accessibilityHidden(true)
        .overlay(alignment: .bottom) { floating }
        .animation(reduceMotion ? nil : Design.Motion.spring, value: pillVisible)
    }
}

private struct SidewaysFade: ViewModifier {
    @State private var more = ScrollEdges.more(offset: 0, container: 0, content: 0)

    func body(content: Content) -> some View {
        content
            .onScrollGeometryChange(for: ScrollEdges.self) { geometry in
                ScrollEdges.more(offset: Double(geometry.contentOffset.x),
                            container: Double(geometry.containerSize.width), content: Double(geometry.contentSize.width))
            } action: { _, new in
                more = new
            }
            .overlay(alignment: .leading) { fade(.leading, to: .trailing).opacity(more.leading ? 1 : 0) }
            .overlay(alignment: .trailing) { fade(.trailing, to: .leading).opacity(more.trailing ? 1 : 0) }
    }

    private func fade(_ start: UnitPoint, to end: UnitPoint) -> some View {
        LinearGradient(colors: [.elevated, .elevated.opacity(0)], startPoint: start, endPoint: end)
            .frame(width: Design.Space.s24)
            .allowsHitTesting(false)
            .accessibilityHidden(true)
    }
}

struct AccentBar: View {
    var color: Color = .brand

    var body: some View {
        Rectangle().fill(color).frame(width: 3)
    }
}

private struct QuietHitArea: ViewModifier {
    func body(content: Content) -> some View {
        #if os(iOS)
        content.contentShape(QuietTarget())
        #else
        content.frame(minWidth: 28, minHeight: 28).contentShape(Rectangle())
        #endif
    }
}

#if os(iOS)
/// The view's own rectangle grown to 44 pt each way about its centre, however small the view is drawn.
private struct QuietTarget: Shape {
    func path(in rect: CGRect) -> Path {
        Path(rect.insetBy(dx: min(0, (rect.width - 44) / 2), dy: min(0, (rect.height - 44) / 2)))
    }
}
#endif

/// Main's conversation state is independent of activity in the instance's other threads.
struct ConversationRowState {
    let state: String
    let waiting: String?
    let failed: Bool

    init(row: InstanceRow, main: FromRow?) {
        state = main?.state ?? (row.replying ? "replying" : "idle")
        waiting = main?.waiting
        failed = main?.failed == true
    }

    var label: String {
        if let waiting, !waiting.isEmpty { return "waiting: \(waiting)" }
        if state == "waiting" { return "waiting" }
        if state == "replying" { return "replying" }
        return failed ? "reply failed" : "idle"
    }
}

/// Compact dates leave room for sidebar titles.
enum SidebarStamp {
    static func eventTime(_ date: Date, now: Date = Date(), calendar: Calendar = .current) -> String {
        let style = Date.FormatStyle(calendar: calendar, timeZone: calendar.timeZone).hour().minute()
        if calendar.isDate(date, inSameDayAs: now) { return date.formatted(style) }
        return date.formatted(style.weekday(.abbreviated))
    }

    static func text(_ date: Date, now: Date = Date(), calendar: Calendar = .current) -> String {
        let days = calendar.dateComponents([.day], from: calendar.startOfDay(for: date),
                                           to: calendar.startOfDay(for: now)).day
        let style = Date.FormatStyle(calendar: calendar, timeZone: calendar.timeZone)
        if days == 0 { return date.formatted(style.hour().minute()) }
        if days == 1 { return String(localized: "Yesterday") }
        if let days, (2...6).contains(days) { return date.formatted(style.weekday(.abbreviated)) }
        if calendar.isDate(date, equalTo: now, toGranularity: .year) {
            return date.formatted(style.day().month(.abbreviated))
        }
        return date.formatted(style.day().month(.abbreviated).year())
    }
}

enum SidebarRowLabels {
    static func disclosure(_ name: String, expanded: Bool) -> String {
        expanded ? "Collapse threads for \(name)" : "Expand threads for \(name)"
    }

    static func instance(_ row: InstanceRow, main: FromRow?, collapsed: Bool, subline: String) -> String {
        let conversation = ConversationRowState(row: row, main: main)
        let status = conversation.label == "idle" ? row.state : conversation.label
        let unread = main?.unread ?? row.unreadMain ?? row.unread
        var parts = [row.name, status, subline, unread ? "unread" : ""]
        if collapsed, let count = row.unreadThreads, count > 0 {
            parts.append(count == 1 ? "1 unread thread" : "\(count) unread threads")
        }
        return parts.filter { !$0.isEmpty }.joined(separator: ", ")
    }

    static func thread(_ thread: ThreadRow) -> String {
        let status: String
        if let waiting = thread.waiting, !waiting.isEmpty { status = "waiting: \(waiting)" }
        else if thread.state == "waiting" { status = "waiting" }
        else if thread.state == "replying" { status = "replying" }
        else { status = thread.failed == true ? "reply failed" : "idle" }
        let event: String
        if let meeting = thread.event {
            if meeting.cancelled == true { event = String(localized: "cancelled event") }
            else if meeting.upcoming() { event = String(localized: "event at \(SidebarStamp.eventTime(meeting.start))") }
            else { event = String(localized: "event") }
        } else {
            event = ""
        }
        return [thread.title, event, thread.isPinned ? "pinned" : "", status, thread.unread ? "unread" : ""]
            .filter { !$0.isEmpty }.joined(separator: ", ")
    }
}

struct SidebarMoveAvailability {
    let up: Bool
    let down: Bool

    init(id: String, ids: [String]) {
        let index = ids.firstIndex(of: id)
        up = index.map { $0 > 0 } ?? false
        down = index.map { $0 + 1 < ids.count } ?? false
    }
}

extension Color {
    /// A colour the data names as "#RRGGBB" (a calendar's own colour), or nil when it is not one.
    init?(hexRGB hex: String) {
        guard hex.count == 7, hex.first == "#", let rgb = UInt32(hex.dropFirst(), radix: 16) else { return nil }
        self.init(red: Double(rgb >> 16) / 255, green: Double((rgb >> 8) & 255) / 255, blue: Double(rgb & 255) / 255)
    }
}
