import SHAFTKit
import SwiftUI
#if os(iOS)
import UIKit
#elseif os(macOS)
import AppKit
#endif

/// The base URL's web page for a path (`/i/tundra/activity`, `/services`): failure links open in the browser.
extension ServerCredential {
    func webURL(_ path: String) -> URL? {
        URL(string: path, relativeTo: baseURL)?.absoluteURL
    }
}

/// Links in an instance's Markdown can open documents, artifacts, files and web pages.
///
/// An instance links what it wrote in more than one way, and every one of them opens in the app:
/// - a document by its path in the instance's folder, `notes/docs/<path>.md` (also `./notes/…` or `/notes/…`);
/// - an artifact by its folder, `notes/artifacts/<slug>/` (or a file in it, such as `…/<slug>/index.html`);
/// - either by its web page, `/i/<instance>/artifacts?a=<slug>` or `/i/<instance>?doc=<path>`, as the web links them;
/// - inside a document, another document by a path relative to it (`../meetings/a.md`, `b.md`).
enum ChatLink {
    /// What a link opens in the app: a document's path relative to notes/docs/, or an artifact's folder
    /// (`ArtifactTarget.of(slug)`), as `ChatScreenModel.openDocument` takes either. Nil for a link the app does not
    /// open: a web link, another scheme, a path outside notes/docs/ or notes/artifacts/, a web page of another
    /// instance (`instance`, when given), or a path that climbs out of its folder.
    /// `from` is the document the link is in (relative to notes/docs/), against which a relative path resolves.
    static func document(_ url: URL, instance: String? = nil, from: String? = nil) -> String? {
        guard url.scheme == nil, url.host == nil else { return nil }
        var path = url.path(percentEncoded: false)
        if path.isEmpty { path = url.relativePath.removingPercentEncoding ?? url.relativePath }
        if let page = webPage(path, query: url.query(percentEncoded: true), instance: instance) { return page }
        let rooted = path.hasPrefix("/")
        if path.hasPrefix("./") {
            path.removeFirst(2)
        } else if rooted {
            path.removeFirst()
        }
        if let target = inFolder(path) { return target }
        // Relative to the document the link is in: only a plain relative path, never a rooted one
        guard let from, !rooted, !path.hasPrefix("notes/"), !path.isEmpty else { return nil }
        var parts = from.split(separator: "/", omittingEmptySubsequences: false).dropLast().map(String.init)
        for part in path.split(separator: "/", omittingEmptySubsequences: false) {
            switch part {
            case "..":
                guard !parts.isEmpty else { return nil }
                parts.removeLast()
            case ".": continue
            default: parts.append(String(part))
            }
        }
        return inFolder("notes/docs/" + parts.joined(separator: "/"))
    }

    /// A path in the instance's folder: a Markdown document under notes/docs/ or an artifact's folder.
    private static func inFolder(_ path: String) -> String? {
        if path.hasPrefix("notes/artifacts/") {
            // Every segment is checked, as a document's are: `<slug>/../other/` names no artifact
            var parts = path.dropFirst("notes/artifacts/".count).split(separator: "/", omittingEmptySubsequences: false)
            if parts.count > 1, parts.last == "" { parts.removeLast() }
            guard let slug = parts.first, parts.allSatisfy(safeSegment) else { return nil }
            return ArtifactTarget.of(String(slug))
        }
        guard path.hasPrefix("notes/docs/") else { return nil }
        let document = String(path.dropFirst("notes/docs/".count))
        guard !document.isEmpty, document.lowercased().hasSuffix(".md"),
              document.split(separator: "/", omittingEmptySubsequences: false).allSatisfy(safeSegment)
        else { return nil }
        return document
    }

    private static func safeSegment(_ segment: Substring) -> Bool {
        !segment.isEmpty && segment != "." && segment != ".."
    }

    /// The web's own pages for an artifact or a document: `/i/<instance>/artifacts?a=<slug>` and
    /// `/i/<instance>…?doc=<path>`. Another instance's page is not opened here.
    private static func webPage(_ path: String, query: String?, instance: String?) -> String? {
        var parts = path.split(separator: "/", omittingEmptySubsequences: false)
        if parts.count > 3, parts.last == "" { parts.removeLast() }       // `/i/<instance>/artifacts/?a=`
        guard path.hasPrefix("/i/"), parts.count >= 3, safeSegment(parts[2]) else { return nil }
        if let instance, parts[2] != instance { return nil }
        let items = URLComponents(string: "?" + (query ?? ""))?.queryItems ?? []
        func value(_ name: String) -> String? { items.first { $0.name == name }?.value.flatMap { $0.isEmpty ? nil : $0 } }
        if parts.count == 4, parts[3] == "artifacts", let slug = value("a"), !slug.contains("/") {
            return inFolder("notes/artifacts/\(slug)/")
        }
        if let doc = value("doc") {
            return inFolder(doc.hasPrefix("notes/") ? doc : "notes/docs/" + doc)
        }
        return nil
    }

    /// Draw links even when following them will show a refusal; comment passages and footnote references are styled by
    /// the renderer itself.
    static func isLink(_ url: URL) -> Bool {
        !isFragment(url) && CommentHighlight.threads(in: url) == nil && url.scheme != Footnotes.scheme
    }

    private static func isFragment(_ url: URL) -> Bool {
        url.relativeString.hasPrefix("#")
    }

    /// Only the schemes the web allows may open outside the chat, and a phone number, which the system offers to call.
    static func opensOutside(_ url: URL) -> Bool {
        ["http", "https", "mailto", "tel"].contains(url.scheme?.lowercased() ?? "")
    }
}

extension ChatLink {
    enum Route: Equatable {
        case document(String)
        case file(String)
        case page(String)
        case mail
        case outside
        case discard
    }

    static func route(_ url: URL, instance: String?, from: String?) -> Route {
        if instance != nil, MailLinks.isEmail(url) { return .mail }
        if opensOutside(url) { return .outside }
        guard url.scheme == nil, url.host == nil, !isFragment(url) else { return .discard }
        guard let components = URLComponents(url: url, resolvingAgainstBaseURL: false) else { return .discard }
        let path = components.path
        if path.hasPrefix("/i/") {
            let page = path.hasSuffix("/") ? String(path.dropLast()) : path
            guard let instance, page == "/i/\(instance)" || page.hasPrefix("/i/\(instance)/"),
                  validFilePath(String(page.dropFirst())) else { return .discard }
            if page == "/i/\(instance)/file" {
                // The web query parser reads a bare + as a space.
                let query = components.percentEncodedQuery?.replacingOccurrences(of: "+", with: "%20")
                let items = URLComponents(string: "?" + (query ?? ""))?.queryItems
                guard let target = items?.first(where: { $0.name == "path" })?.value,
                      validFilePath(target) else { return .discard }
                if let target = inFolder(target) { return .document(target) }
                return .file(target)
            }
            if let target = document(url, instance: instance, from: from) { return .document(target) }
            return .page(url.relativeString)
        }
        if let target = document(url, instance: instance, from: from) { return .document(target) }
        guard instance != nil else { return .discard }
        let rooted = path.hasPrefix("/")
        var target = rooted ? String(path.dropFirst()) : path
        if target.hasPrefix("./") { target.removeFirst(2) }
        guard validFilePath(target) else { return .discard }
        if let from, !rooted, !target.hasPrefix("notes/") {
            let folder = from.split(separator: "/").dropLast().joined(separator: "/")
            target = "notes/docs/" + (folder.isEmpty ? "" : folder + "/") + target
        }
        return validFilePath(target) ? .file(target) : .discard
    }

    private static func validFilePath(_ path: String) -> Bool {
        !path.isEmpty && !path.contains("\0") && path.split(separator: "/", omittingEmptySubsequences: false).allSatisfy(safeSegment)
    }

    @MainActor
    static func action(instance: String?, from: String? = nil, client: APIClient? = nil, preview: FilePreview? = nil,
                       open: (@MainActor @Sendable (String) -> Void)?) -> OpenURLAction {
        OpenURLAction { url in
            if follow(url, instance: instance, from: from, client: client, preview: preview, open: open) {
                return .handled
            }
            let destination = mapsDestination(url)
            return destination == url ? .systemAction : .systemAction(destination)
        }
    }

    @MainActor
    private static func mapsDestination(_ url: URL) -> URL {
        #if os(iOS)
        let destination = UXApp.mapsURL(url)
        #else
        let destination = url                        // UXApp is not in the Mac test target
        #endif
        if let shape = MapLinks.shape(destination) { NSLog("SHAFT Maps: text %@", shape) }
        return destination
    }

    /// True when the app took the link. Outside an instance, the caller can still let the system open web links.
    @MainActor
    static func follow(_ url: URL, instance: String?, from: String? = nil, client: APIClient?,
                       preview: FilePreview?, open: (@MainActor (String) -> Void)?) -> Bool {
        let refused: @MainActor () -> Void = { [weak preview] in
            preview?.error = String(localized: "This link can't be opened here: \(url.relativeString)")
        }
        @MainActor func browser(_ url: URL) {
            let destination = mapsDestination(url)
            #if os(macOS)
            if !NSWorkspace.shared.open(destination) { refused() }
            #elseif os(iOS)
            Task { if !(await UIApplication.shared.open(destination)) { refused() } }
            #endif
        }

        switch route(url, instance: instance, from: from) {
        case .document(let path):
            if let open { open(path) } else { refused() }
        case .file(let path):
            if let instance, let client, let preview {
                preview.openInstanceFile(path, instance: instance, client: client)
            } else {
                refused()
            }
        case .page(let path):
            if let destination = client?.credential.webURL(path) {
                if PairingLoss.isLoopback(destination) {
                    preview?.error = String(localized: "The web interface is unavailable on this connection: \(path)")
                } else {
                    browser(destination)
                }
            } else {
                refused()
            }
        case .mail:
            guard let preview else { return false }
            if let instance, let client {
                preview.openMail(url, instance: instance, client: client, openGmail: browser)
            } else {
                browser(url)
            }
        case .outside:
            guard preview != nil else { return false }
            browser(url)
        case .discard:
            if !isFragment(url), Footnotes.number(in: url) == nil { refused() }
        }
        return true
    }
}

/// The native apps' shared type, spacing and shape.
enum Design {
    static let measure: CGFloat = 620

    /// A printed page's colours, whatever the app's appearance: paper is white. The document editor's CSS variables,
    /// as `DocumentPrinter` sets them on the page it prints.
    enum Paper {
        static let editorVariables: [(String, String)] = [
            ("--editor-text", "#202128"), ("--editor-bg", "#fff"), ("--editor-dim", "#595e69"),
            ("--editor-accent", "#1656aa"), ("--editor-line", "#cdd1da"),
        ]
        static let background = "#fff"
    }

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

    static func group(_ group: ThreadGroup, count: Int, folded: Bool) -> String {
        let threads = count == 1 ? String(localized: "1 thread") : String(localized: "\(count) threads")
        return "\(group.title), \(threads), \(folded ? String(localized: "folded") : String(localized: "open"))"
    }

    static func custom(_ name: String, count: Int, unread: Int, folded: Bool) -> String {
        let label = group(.custom(CustomThreadGroup(id: "", name: name)), count: count, folded: folded)
        guard unread > 0 else { return label }
        return label + ", " + (unread == 1 ? String(localized: "1 unread thread") : String(localized: "\(unread) unread threads"))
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

/// The page of an email that brings its own colours: always light, as its sender drew it, in CSS.
enum MailPaper {
    static let ink = "#202128"
    static let link = "#1656aa"
    static let background = "#fff"
}

extension Color {
    /// A colour the data names as "#RRGGBB" (a calendar's own colour), or nil when it is not one.
    init?(hexRGB hex: String) {
        guard hex.count == 7, hex.first == "#", let rgb = UInt32(hex.dropFirst(), radix: 16) else { return nil }
        self.init(red: Double(rgb >> 16) / 255, green: Double((rgb >> 8) & 255) / 255, blue: Double(rgb & 255) / 255)
    }
}

extension ThreadGroup {
    /// Its header in the sidebar, and in its spoken label (`group(_:count:folded:)` above). Here, not beside the
    /// sidebar, so the Mac test bundle, which compiles this file without the sidebar's, has it too.
    var title: String {
        switch self {
        case .pinned: String(localized: "Pinned")
        case .custom(let group): group.name
        case .topics: String(localized: "Topics")
        case .meetings: String(localized: "Meetings")
        case .reminders: String(localized: "Reminders")
        case .other: String(localized: "Other threads")
        case .older: String(localized: "Older")
        case .latest: String(localized: "Latest message")
        }
    }
}
