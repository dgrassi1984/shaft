import CoreFoundation
import Foundation
import Observation
import SHAFTKit

enum DeckMode: String {
    case edit, grid, present, presenter
}

struct DeckPosition: Equatable {
    let mode: DeckMode
    let slide: String
    let index: Int
    let title: String
}

struct DeckJump: Equatable {
    let id = UUID()
    let slide: String
    var el: String? = nil
    var source: UUID? = nil
}

enum DeckMessage {
    case ready, view(DeckPosition, commanded: Bool), need([String]), comment(CommentAnchor), thread(String)
    case present(on: Bool, notes: Bool), link(URL)

    private static let kinds = ["slide", "text", "image", "table", "chart", "drawing", "group"]

    init?(_ value: Any) {
        guard let body = value as? [String: Any], body["shaft"] as? String == "deck",
              let type = body["type"] as? String else { return nil }

        func fields(_ names: String...) -> Bool {
            Set(body.keys) == Set(names + ["shaft", "type"])
        }

        switch type {
        case "ready" where fields():
            self = .ready
        case "view" where fields("mode", "slide", "index", "count", "title", "selected"):
            guard let raw = body["mode"] as? String, let mode = DeckMode(rawValue: raw),
                  let slide = body["slide"] as? String, let index = Self.integer(body["index"]),
                  let count = Self.integer(body["count"]), (0...300).contains(count), (0...count).contains(index),
                  (index == 0 ? slide.isEmpty : Self.slideID(slide)), let title = body["title"] as? String,
                  title.unicodeScalars.count <= 120, let selected = body["selected"] as? [[String: Any]],
                  selected.count <= 20, selected.allSatisfy({ item in
                      Set(item.keys) == ["el", "kind", "label"]
                          && Self.element(item["el"]) != nil && Self.kind(item["kind"]) != nil
                          && ((item["label"] as? String)?.unicodeScalars.count ?? 101) <= 100
                  }) else { return nil }
            self = .view(DeckPosition(mode: mode, slide: slide, index: index, title: title), commanded: false)
        case "need" where fields("paths"):
            guard let paths = body["paths"] as? [String], !paths.isEmpty, paths.count <= 4096,
                  paths.allSatisfy(Self.imagePath) else { return nil }
            self = .need(paths)
        case "comment" where fields("anchor"):
            guard let value = body["anchor"] as? [String: Any],
                  Set(value.keys) == ["slide", "el", "kind", "exact"],
                  let slide = value["slide"] as? String, Self.slideID(slide),
                  let el = Self.element(value["el"]), let kind = Self.kind(value["kind"]),
                  let exact = value["exact"] as? String, !exact.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
                  exact.unicodeScalars.count <= 2000 else { return nil }
            var anchor = CommentAnchor(exact: exact, prefix: "", suffix: "", start: 0)
            anchor.slide = slide
            anchor.el = el
            anchor.kind = kind
            self = .comment(anchor)
        case "thread" where fields("id"):
            guard let id = body["id"] as? String, Self.threadNumber(id) != nil else { return nil }
            self = .thread(id)
        case "present" where fields("on", "notes"):
            guard let on = Self.boolean(body["on"]), let notes = Self.boolean(body["notes"]),
                  on || !notes else { return nil }
            self = .present(on: on, notes: notes)
        case "link" where fields("href"):
            guard let href = body["href"] as? String, href.utf8.count <= 8192,
                  let url = URL(string: href), let scheme = url.scheme?.lowercased() else { return nil }
            switch scheme {
            case "http", "https":
                guard let host = url.host(), !host.isEmpty else { return nil }
            case "mailto":
                guard !url.path.isEmpty else { return nil }
            default:
                return nil
            }
            self = .link(url)
        default:
            return nil
        }
    }

    private static func boolean(_ value: Any?) -> Bool? {
        guard let n = value as? NSNumber, CFGetTypeID(n) == CFBooleanGetTypeID() else { return nil }
        return n.boolValue
    }

    private static func integer(_ value: Any?) -> Int? {
        guard let n = value as? NSNumber, CFGetTypeID(n) != CFBooleanGetTypeID() else { return nil }
        return Int(exactly: n.doubleValue)
    }

    private static func slideID(_ value: String) -> Bool {
        value.wholeMatch(of: #/[a-zA-Z0-9_-]{1,64}/#) != nil
    }

    private static func element(_ value: Any?) -> String? {
        guard let el = value as? String, !el.isEmpty, el.unicodeScalars.count <= 200,
              el.wholeMatch(of: #/[^/\s\x00-\x1f\x7f]+|[0-9]+(?:/[0-9]+)+/#) != nil else { return nil }
        return el
    }

    private static func kind(_ value: Any?) -> String? {
        guard let kind = value as? String, kinds.contains(kind) else { return nil }
        return kind
    }

    private static func threadNumber(_ id: String) -> Int? {
        guard id.wholeMatch(of: #/c[1-9][0-9]{0,15}/#) != nil,
              let number = Int(id.dropFirst()), number <= 9_007_199_254_740_991 else { return nil }
        return number
    }

    private static func imagePath(_ path: String) -> Bool {
        path.utf16.count <= 512 && path.wholeMatch(of: #/images/[^./\\\x00-\x1f\x7f][^/\\\x00-\x1f\x7f]*/#) != nil
            && ["png", "jpg", "jpeg", "gif", "webp", "svg"].contains((path as NSString).pathExtension.lowercased())
    }

    static func threadPayload(_ thread: CommentThread) -> [String: Any]? {
        guard let anchor = thread.anchor, let slide = anchor.slide, slideID(slide),
              let el = element(anchor.el), let kind = kind(anchor.kind), !anchor.exact.isEmpty,
              anchor.exact.unicodeScalars.count <= 2000, let n = threadNumber(thread.id) else { return nil }
        return ["id": thread.id, "state": thread.state, "anchor": [
            "slide": slide, "el": el, "kind": kind, "exact": anchor.exact
        ], "n": n]
    }
}

@MainActor @Observable
final class DeckHost {
    var position: DeckPosition?
    var jump: DeckJump?
    var comment: CommentAnchor?
    var thread: String?
    private(set) var mode: DeckMode = .edit
    private(set) var modeRevision = UUID()

    func setMode(_ mode: DeckMode) {
        self.mode = mode
        modeRevision = UUID()
    }

    func receive(_ message: DeckMessage, present: (Bool, Bool) -> Void,
                 moved: (DeckPosition) -> Void = { _ in }) {
        switch message {
        case .view(let position, let commanded):
            self.position = position
            if !commanded { moved(position) }
        case .comment(let anchor): comment = anchor
        case .thread(let id): thread = id
        case .present(let on, let notes): present(on, notes)
        default: break
        }
    }
}

#if os(macOS)
@MainActor @Observable
final class DeckPresentation {
    struct Request: Equatable {
        let id = UUID()
        let notes: Bool
    }

    private struct Key: Hashable {
        let instance: String
        let slug: String
    }

    private static var sessions: [Key: DeckPresentation] = [:]
    static func shared(instance: String, slug: String) -> DeckPresentation {
        let key = Key(instance: instance, slug: slug)
        if let session = sessions[key] { return session }
        let session = DeckPresentation()
        sessions[key] = session
        return session
    }

    var request: Request?
    var jump: DeckJump?

    func start(slide: String?, notes: Bool) {
        jump = slide.flatMap { $0.isEmpty ? nil : DeckJump(slide: $0) }
        request = Request(notes: notes)
    }

    func moved(to slide: String, from source: UUID) {
        if !slide.isEmpty, jump?.slide != slide { jump = DeckJump(slide: slide, source: source) }
    }
}
#endif
