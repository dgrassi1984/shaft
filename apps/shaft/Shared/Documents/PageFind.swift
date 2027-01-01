import SHAFTKit
import SwiftUI
import WebKit

/// Find in a page (⌘F): the find bar over a document's editor or an artifact, with its matches highlighted in the page.
/// The page side is the editor's own `doc-find.js` (built from apps/shaft/Editor/src/find.js, bundled in `editor/`),
/// installed in every web view that shows a document or an artifact; it marks the matches with the CSS highlight API
/// and never changes the page's text, so the editor and an artifact's own scripts see nothing of it.
///
/// ⌘F opens the bar, Return or ⌘G goes to the next match, Shift-Return or ⇧⌘G to the previous one, Esc closes it.
/// The keys reach the page's web view first, so the page posts them here (`keys`); with the focus elsewhere in the
/// window, the Mac's Edit → Find menu (`FindMenu`) and the iPad's keyboard shortcuts (`FindBar`) do the same.
@MainActor
@Observable
final class PageFind: NSObject, WKScriptMessageHandler {
    static let handler = "shaftFind"

    /// The bar shows.
    private(set) var shown = false
    var query = "" {
        didSet {
            guard oldValue != query else { return }
            operation += 1
            searching?.cancel()
            searched = nil
            failed = false
        }
    }
    /// Matches of `query` in the page, and which one is current (0-based; -1: none).
    private(set) var count = 0
    private(set) var index = -1
    /// The page gave no answer for `query`: the bar says so and offers Try Again.
    private(set) var failed = false
    /// Bumped to put the focus in the bar's field, nil when opening at a passage.
    private(set) var focusRequest: Int?

    /// The web view searched (a document's editor, an artifact): its page runs `doc-find.js`.
    @ObservationIgnored weak var webView: WKWebView? {
        didSet { if let webView { engine = WebFindEngine(webView) } }
    }
    /// What is searched: the page of `webView`, or a native text (the Mac's document in the side panel).
    @ObservationIgnored var engine: (any FindEngine)? {
        didSet {
            guard shown, engine !== oldValue else { return }
            engine?.shown(true)
            contentChanged()
        }
    }
    @ObservationIgnored private var searching: Task<Void, Never>?
    /// Moves on with each search, query and close: an answer to an earlier one is dropped.
    @ObservationIgnored private var operation = 0
    /// The query the engine's matches are for (nil: none).
    private var searched: String?
    var hasCurrentCount: Bool { searched == query }

    /// The engine and the keys, in a web view about to be made: one finder per web view.
    func install(in configuration: WKWebViewConfiguration) {
        configuration.userContentController.add(FindHandler(self), name: Self.handler)
        if let engine = WebFindEngine.script {
            configuration.userContentController.addUserScript(WKUserScript(source: engine, injectionTime: .atDocumentEnd,
                                                                           forMainFrameOnly: true))
        }
        configuration.userContentController.addUserScript(WKUserScript(source: Self.keys, injectionTime: .atDocumentStart,
                                                                       forMainFrameOnly: true))
    }

    /// ⌘F, ⌘G, ⇧⌘G pressed in the page, and Esc while the bar shows, come to the app instead of the page: the web view
    /// takes the keys before the window's menu does.
    private static let keys = """
    window.addEventListener('keydown', event => {
      const command = event.metaKey && !event.ctrlKey && !event.altKey;
      const key = (event.key || '').toLowerCase();
      let action = null;
      if (command && key === 'f' && !event.shiftKey) action = 'open';
      else if (command && key === 'g' && window.__shaftFindShown) action = event.shiftKey ? 'previous' : 'next';
      else if (key === 'escape' && !event.metaKey && window.__shaftFindShown) action = 'close';
      if (!action) return;
      event.preventDefault();
      event.stopPropagation();
      window.webkit.messageHandlers.shaftFind.postMessage({ type: 'key', action });
    }, true);
    """

    func open() {
        guard let engine, engine.available else { return }
        if !shown {
            shown = true
            engine.shown(true)
            if !query.isEmpty { search(now: true) }
        }
        focusRequest = (focusRequest ?? 0) + 1
        FindMenu.touch(self)
    }

    func open(at passage: DocumentSearchPassage) {
        shown = true
        focusRequest = nil
        engine?.shown(true)
        query = passage.match
        search(now: true, near: passage)
        FindMenu.touch(self)
    }

    func close() {
        guard shown else { return }
        shown = false
        operation += 1
        searching?.cancel()
        engine?.shown(false)
        engine?.clear()
        searched = nil
        failed = false
        count = 0
        index = -1
        engine?.focusContent()
    }

    /// `query` changed in the field: search a moment after the typing stops.
    func search(now: Bool = false) { search(now: now, near: nil) }

    private func search(now: Bool, near: DocumentSearchPassage?) {
        operation += 1
        searching?.cancel()
        searched = nil
        failed = false
        let operation = operation
        let query = query
        searching = Task { [weak self] in
            if !now { try? await Task.sleep(for: .milliseconds(120)) }
            guard !Task.isCancelled, let self, self.shown, self.query == query else { return }
            let engine = self.engine
            if query.isEmpty {
                engine?.clear()
                self.count = 0
                self.index = -1
                return
            }
            let state = await engine?.search(query, near: near)
            self.apply(state, for: query, operation: operation)
        }
    }

    /// The text searched changed under the open bar (a newer version of the document): search it again.
    func contentChanged() {
        guard shown, !query.isEmpty else { return }
        search(now: true)
    }

    func next() { step(forward: true) }
    func previous() { step(forward: false) }

    private func step(forward: Bool) {
        if !shown { open() }
        guard shown, !query.isEmpty else { return }
        // The field changed and its search has not run yet: searching it is the first step.
        guard searched == query, let engine else { return search(now: true) }
        let operation = operation
        let query = query
        Task {
            let state = await engine.step(forward: forward)
            apply(state, for: query, operation: operation)
        }
    }

    /// The engine's answer for `query`, unless the bar has moved on since.
    private func apply(_ state: FindState?, for query: String, operation: Int) {
        guard operation == self.operation else { return }
        failed = state == nil
        count = state?.count ?? 0
        index = state?.index ?? -1
        searched = state == nil ? nil : query
    }

    nonisolated func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        MainActor.assumeIsolated {
            guard let body = message.body as? [String: Any] else { return }
            if body["type"] as? String == "key" {
                switch body["action"] as? String {
                case "open": open()
                case "next": next()
                case "previous": previous()
                case "close": close()
                default: break
                }
            } else if let webView, message.webView === webView, shown, hasCurrentCount,
                      let count = (body["count"] as? NSNumber)?.intValue,
                      let index = (body["index"] as? NSNumber)?.intValue {
                // The page changed under the open bar (typing, a newer version): the engine searched again.
                self.count = count
                self.index = index
            }
        }
    }
}

/// Matches of the query and which one is current (0-based; -1: none).
struct FindState: Equatable {
    let count: Int
    let index: Int
}

/// What a find bar searches: it highlights every match, marks the current one and scrolls it into view.
@MainActor
protocol FindEngine: AnyObject {
    var available: Bool { get }
    func search(_ query: String) async -> FindState?
    func search(_ query: String, near: DocumentSearchPassage?) async -> FindState?
    func step(forward: Bool) async -> FindState?
    func clear()
    func shown(_ shown: Bool)
    /// The bar closed: the focus goes back to the text.
    func focusContent()
}

extension FindEngine {
    func search(_ query: String, near: DocumentSearchPassage?) async -> FindState? { await search(query) }
}

/// A web view's page, through the bundled `doc-find.js` (`window.ShaftFind`).
@MainActor
final class WebFindEngine: FindEngine {
    /// The bundled engine (`editor/doc-find.js`); nil leaves find off rather than half there.
    static let script: String? = Bundle.main.url(forResource: "doc-find", withExtension: "js", subdirectory: "editor")
        .flatMap { try? String(contentsOf: $0, encoding: .utf8) }

    private weak var view: WKWebView?
    init(_ view: WKWebView) { self.view = view }

    var available: Bool { Self.script != nil && view != nil }

    func search(_ query: String) async -> FindState? { await run("ShaftFind.search(\(Self.literal(query)))") }
    func search(_ query: String, near: DocumentSearchPassage?) async -> FindState? {
        guard let near, let context = try? JSONSerialization.data(withJSONObject: [
            "before": near.before, "after": near.after, "occurrence": near.occurrence,
        ]) else { return await search(query) }
        return await run("ShaftFind.search(\(Self.literal(query)), \(String(decoding: context, as: UTF8.self)))")
    }
    func step(forward: Bool) async -> FindState? { await run(forward ? "ShaftFind.next()" : "ShaftFind.previous()") }
    func clear() { view?.evaluateJavaScript("window.ShaftFind && ShaftFind.clear()") }
    func shown(_ shown: Bool) { view?.evaluateJavaScript("window.__shaftFindShown = \(shown)") }

    func focusContent() {
        #if os(macOS)
        if let view { view.window?.makeFirstResponder(view) }
        #endif
    }

    private func run(_ call: String) async -> FindState? {
        guard let view, let state = try? await view.evaluateJavaScript("window.ShaftFind ? \(call) : null")
                as? [String: Any],
              let count = (state["count"] as? NSNumber)?.intValue,
              let index = (state["index"] as? NSNumber)?.intValue else { return nil }
        return FindState(count: count, index: index)
    }

    /// A JavaScript string literal for `text`.
    private static func literal(_ text: String) -> String {
        let data = (try? JSONSerialization.data(withJSONObject: [text])) ?? Data("[\"\"]".utf8)
        return "\(String(decoding: data, as: UTF8.self))[0]"
    }
}

/// The content controller keeps its handler alive: a weak hop, so the finder goes with its view.
private final class FindHandler: NSObject, WKScriptMessageHandler {
    weak var target: PageFind?
    init(_ target: PageFind) { self.target = target }
    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        target?.userContentController(controller, didReceive: message)
    }
}

/// The find bar, at the top of the page while find is open.
struct FindBar: View {
    let find: PageFind
    @FocusState private var focused: Bool

    private var query: Binding<String> {
        Binding(get: { find.query }, set: {
            guard $0 != find.query else { return }
            find.query = $0
            find.search()
        })
    }

    var body: some View {
        HStack(spacing: Design.Space.s8) {
            Image(systemName: "magnifyingglass")
                .foregroundStyle(.secondary)
            TextField(String(localized: "Find"), text: query)
                .textFieldStyle(.plain)
                .focused($focused)
                .onSubmit { find.next() }
                .onKeyPress(.return, phases: .down) { press in
                    guard press.modifiers.contains(.shift) else { return .ignored }
                    find.previous()
                    return .handled
                }
                .onKeyPress(.escape) {
                    find.close()
                    return .handled
                }
                .accessibilityIdentifier("find.field")
            if !find.query.isEmpty {
                if find.failed {
                    Text("Search failed")
                        .font(.callout)
                        .foregroundStyle(Color.warning)
                    Button(String(localized: "Try Again")) { find.search(now: true) }
                        .buttonStyle(.borderless)
                } else {
                    Text(summary)
                        .font(.callout)
                        .monospacedDigit()
                        .foregroundStyle(find.hasCurrentCount && find.count == 0 ? Color.danger : .secondary)
                        .accessibilityIdentifier("find.count")
                }
            }
            Button { find.previous() } label: { Image(systemName: "chevron.up") }
                .buttonStyle(.borderless)
                .disabled(!find.hasCurrentCount || find.count == 0)
                .help(String(localized: "Previous match (⇧⌘G)"))
                .accessibilityLabel(String(localized: "Previous match"))
            Button { find.next() } label: { Image(systemName: "chevron.down") }
                .buttonStyle(.borderless)
                .disabled(!find.hasCurrentCount || find.count == 0)
                .help(String(localized: "Next match (⌘G)"))
                .accessibilityLabel(String(localized: "Next match"))
            Button(String(localized: "Done")) { find.close() }
                .buttonStyle(.borderless)
                .accessibilityIdentifier("find.done")
        }
        .padding(.horizontal, Design.Space.s12)
        .padding(.vertical, Design.Space.s8)
        .background(.bar)
        .overlay(alignment: .bottom) { Divider() }
        .onChange(of: find.focusRequest, initial: true) { _, request in focused = request != nil }
    }

    private var summary: String {
        guard find.hasCurrentCount else { return String(localized: "Searching…") }
        return find.count == 0 ? String(localized: "No matches")
            : String(localized: "\(find.index + 1) of \(find.count)")
    }
}

/// The find bar over a page, and the keys that drive it with the focus outside the page.
private struct PageFindModifier: ViewModifier {
    let find: PageFind?

    func body(content: Content) -> some View {
        if let find {
            content
                .safeAreaBar(edge: .top) {
                    if find.shown { FindBar(find: find) }
                }
                #if os(macOS)
                .modifier(FindMenuEntry(find: find))
                #else
                .background {
                    // A hardware keyboard on the iPad: the same keys with the focus outside the page.
                    Group {
                        Button("") { find.open() }.keyboardShortcut("f")
                        Button("") { find.next() }.keyboardShortcut("g")
                        Button("") { find.previous() }.keyboardShortcut("g", modifiers: [.command, .shift])
                    }
                    .opacity(0)
                    .accessibilityHidden(true)
                }
                #endif
        } else {
            content
        }
    }
}

extension View {
    /// Find in the page `find` drives (nil: none here, as a deck being presented).
    func pageFind(_ find: PageFind?) -> some View { modifier(PageFindModifier(find: find)) }
}

#if os(macOS)
/// What Edit → Find acts on: in the key window, the page holding the focus, else the one whose find was used last,
/// else the last one shown. Each page says it is there, as `DocumentPrintMenu`.
@MainActor
final class FindMenu {
    static let shared = FindMenu()
    private var pages: [(window: ObjectIdentifier, find: WeakFind)] = []

    private final class WeakFind { weak var find: PageFind?; init(_ find: PageFind) { self.find = find } }

    func add(_ find: PageFind, in window: NSWindow) {
        remove(find)
        pages.append((ObjectIdentifier(window), WeakFind(find)))
    }

    func remove(_ find: PageFind) {
        pages.removeAll { $0.find.find == nil || $0.find.find === find }
    }

    /// `find` was just used: it is the one the menu acts on in its window from now on.
    static func touch(_ find: PageFind) {
        guard let entry = shared.pages.first(where: { $0.find.find === find }) else { return }
        shared.pages.removeAll { $0.find.find === find }
        shared.pages.append(entry)
    }

    var current: PageFind? {
        let window = NSApp.keyWindow ?? NSApp.orderedWindows.first { $0.isVisible && $0.canBecomeMain }
        guard let window else { return nil }
        let here = pages.filter { $0.window == ObjectIdentifier(window) }.compactMap(\.find.find)
        if let responder = window.firstResponder as? NSView,
           let holding = here.last(where: { $0.webView.map { responder === $0 || responder.isDescendant(of: $0) } ?? false }) {
            return holding
        }
        return here.last
    }
}

/// Tells Edit → Find that this window shows a page it can search.
private struct FindMenuEntry: ViewModifier {
    let find: PageFind
    @State private var window: NSWindow?
    @Environment(\.pageChrome) private var chrome

    func body(content: Content) -> some View {
        content
            .background(WindowReader { found in
                guard let found, window !== found else { return }
                window = found
                if chrome != .hidden { FindMenu.shared.add(find, in: found) }
            })
            // Behind another tab: ⌘F is for the page on screen.
            .onChange(of: chrome) {
                if chrome == .hidden { FindMenu.shared.remove(find) }
                else if let window { FindMenu.shared.add(find, in: window) }
            }
            .onDisappear { FindMenu.shared.remove(find) }
    }
}
#else
enum FindMenu {
    static func touch(_ find: PageFind) {}
}
#endif
