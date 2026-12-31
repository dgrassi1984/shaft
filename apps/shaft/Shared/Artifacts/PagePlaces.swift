import Foundation
import SHAFTKit
import WebKit

@MainActor
final class PagePlaces: ArtifactPagePlaces {
    private struct PageKey: Equatable {
        let slug: String
        let version: String
    }

    private struct Decoration: Equatable {
        let id: String
        let state: String
        let place: CommentThread.Placement
        let anchor: CommentAnchor
        let docChanged: Bool

        init?(_ thread: CommentThread) {
            guard let anchor = thread.anchor, anchor.isPageText else { return nil }
            id = thread.id
            state = thread.state
            place = thread.place
            self.anchor = anchor
            docChanged = thread.docChanged
        }

        var unsure: Bool {
            switch place {
            case .found(let place): place.loose
            case .missing: true
            default: false
            }
        }

        var target: [String: Any]? {
            switch place {
            case .found(let place):
                return ["exact": place.exact, "prefix": place.prefix, "suffix": place.suffix,
                        "start": place.start, "loose": place.loose]
            case .absent where !docChanged:
                return ["exact": anchor.exact, "prefix": anchor.prefix, "suffix": anchor.suffix,
                        "start": anchor.start, "loose": false]
            default:
                return nil
            }
        }
    }

    private weak var webView: WKWebView?
    private weak var store: ArtifactsStore?
    private var key: PageKey?
    private var load = UUID()
    private var loaded = false
    private var decorations: [Decoration] = []
    private var lastText: String?
    private var loadTask: Task<Void, Never>?
    private var readTask: Task<Void, Never>?
    private var reportTask: Task<Void, Never>?
    private var revealTask: Task<Void, Never>?
    private var refreshAfterReveal: Bool?
    private var pendingReveal: (id: String, key: PageKey)?

    func update(_ page: ArtifactPage, store: ArtifactsStore, in view: WKWebView, loaded: Bool) {
        let key = PageKey(slug: page.slug, version: page.version)
        if self.key != key || webView !== view || (self.loaded && !loaded) {
            reset()
            self.key = key
            self.store = store
            webView = view
        }
        guard loaded else { return }
        let first = !self.loaded
        self.loaded = true
        let next = page.threads.compactMap(Decoration.init)
        let idsChanged = Set(decorations.map(\.id)) != Set(next.map(\.id))
        if next != decorations {
            decorations = next
            show(next.filter { $0.state == "open" }.compactMap(\.target), in: view)
        }
        if first {
            loadTask = Task { [weak self, load] in
                // More than once: a page can draw its text late. The same text again is not sent
                for wait in [600, 1900, 3500, 9000] {
                    guard (try? await Task.sleep(for: .milliseconds(wait))) != nil, let self, isCurrent(load) else { return }
                    refresh()
                }
                // Then only when a comment without a certain place can have one again: another tab, or month, of the page
                while (try? await Task.sleep(for: .seconds(5))) != nil, let self, isCurrent(load) {
                    if await unsureIsThere() { refresh() }
                }
            }
        } else if idsChanged {
            refresh(force: true)
        }
        if let pendingReveal {
            self.pendingReveal = nil
            if pendingReveal.key == key { reveal(pendingReveal.id, slug: key.slug, version: key.version) }
        }
    }

    func detach(from view: WKWebView) {
        guard webView === view else { return }
        if !decorations.isEmpty { show([], in: view) }
        reset()
        webView = nil
        store = nil
        key = nil
        pendingReveal = nil
    }

    private func reset() {
        loadTask?.cancel()
        readTask?.cancel()
        reportTask?.cancel()
        revealTask?.cancel()
        revealTask = nil
        loaded = false
        load = UUID()
        decorations = []
        lastText = nil
        refreshAfterReveal = nil
    }

    private func show(_ targets: [[String: Any]], in view: WKWebView) {
        view.callAsyncJavaScript("if (window.shaftPlaces) window.shaftPlaces.show(targets);",
                                 arguments: ["targets": targets], in: nil, in: .page, completionHandler: nil)
    }

    func commentsExpanded() {
        refresh(force: true)
    }

    private func refresh(force: Bool = false) {
        guard loaded, !decorations.isEmpty else { return }
        if revealTask != nil {
            refreshAfterReveal = force || refreshAfterReveal == true
            return
        }
        readTask?.cancel()
        readTask = Task { [weak self, load] in
            guard let self, let snapshot = await read(load), isCurrent(load), !decorations.isEmpty,
                  force || lastText?.utf16.elementsEqual(snapshot.text.utf16) != true else { return }
            reportTask?.cancel()
            reportTask = Task { [weak self] in
                _ = await self?.report(snapshot, load: load)
            }
        }
    }

    func reveal(_ id: String, slug: String, version: String) {
        let key = PageKey(slug: slug, version: version)
        guard loaded, self.key == key else {
            pendingReveal = (id, key)
            return
        }
        revealTask?.cancel()
        revealTask = Task { [weak self, load] in
            await self?.reveal(id, load: load)
        }
    }

    private func reveal(_ id: String, load: UUID) async {
        guard isCurrent(load) else { return }
        defer {
            if isCurrent(load) {
                revealTask = nil
                if let force = refreshAfterReveal {
                    refreshAfterReveal = nil
                    refresh(force: force)
                }
            }
        }
        if await revealTarget(id) { return }
        guard isCurrent(load) else { return }
        readTask?.cancel()
        reportTask?.cancel()
        // The page drew itself again since: what the supervisor answers for its text now is what the card says
        if let snapshot = await read(load), await report(snapshot, load: load), isCurrent(load) {
            _ = await revealTarget(id)
        }
    }

    private func revealTarget(_ id: String) async -> Bool {
        guard let webView, let thread = store?.open?.threads.first(where: { $0.id == id }),
              let target = Decoration(thread)?.target else { return false }
        return (try? await webView.callAsyncJavaScript(
            "return window.shaftPlaces ? window.shaftPlaces.reveal(target) : false;",
            arguments: ["target": target], in: nil, contentWorld: .page
        )) as? Bool == true
    }

    private func unsureIsThere() async -> Bool {
        let unsure = decorations.filter { $0.state == "open" && $0.unsure }.map {
            ["exact": $0.anchor.exact, "prefix": $0.anchor.prefix, "suffix": $0.anchor.suffix]
        }
        guard !unsure.isEmpty, let webView else { return false }
        return (try? await webView.callAsyncJavaScript(
            "return window.shaftPlaces ? window.shaftPlaces.there(unsure) : false;",
            arguments: ["unsure": unsure], in: nil, contentWorld: .page
        )) as? Bool == true
    }

    private func isCurrent(_ load: UUID) -> Bool {
        guard !Task.isCancelled, self.load == load, let key, let page = store?.open else { return false }
        return page.kind == "page" && page.slug == key.slug && page.version == key.version
    }

    private typealias Snapshot = (text: String, marks: [PageMark])

    private func read(_ load: UUID) async -> Snapshot? {
        guard isCurrent(load), let webView else { return nil }
        let value = try? await webView.callAsyncJavaScript(
            "return window.shaftPlaces ? window.shaftPlaces.read() : null;",
            arguments: [:], in: nil, contentWorld: .page
        )
        return isCurrent(load) ? Self.snapshot(value) : nil
    }

    private func report(_ snapshot: Snapshot, load: UUID) async -> Bool {
        guard isCurrent(load), let key, let store else { return false }
        let told = await store.reportPlaces(slug: key.slug, version: key.version, text: snapshot.text, marks: snapshot.marks)
        if told, isCurrent(load) { lastText = snapshot.text }        // one that failed is sent again
        return told
    }

    private static func snapshot(_ value: Any?) -> Snapshot? {
        guard let fields = value as? [String: Any], let text = fields["text"] as? String,
              let pairs = fields["marks"] as? [Any], pairs.count <= 100_000 else { return nil }
        let length = text.utf16.count
        guard length <= 400_000 else { return nil }
        var marks: [PageMark] = []
        marks.reserveCapacity(pairs.count)
        var previous = 0
        for value in pairs {
            guard let pair = value as? [Any], pair.count == 2,
                  let offset = ArtifactWebView.Coordinator.pageOffset(pair[0]), offset >= previous, offset < length,
                  let kind = pair[1] as? String, kind.utf8.count <= 6 else { return nil }
            switch kind {
            case "p", "table", "tr", "h1", "h2", "h3", "h4", "h5", "h6":
                break
            default:
                let depth = kind.utf8.dropFirst(2)
                guard kind.hasPrefix("li"), let first = depth.first, (49...57).contains(first),
                      depth.allSatisfy({ (48...57).contains($0) }) else { return nil }
            }
            marks.append(PageMark(offset: offset, kind: kind))
            previous = offset
        }
        return (text, marks)
    }
}
