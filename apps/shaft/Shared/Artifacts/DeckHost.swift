import CoreFoundation
import Foundation
import Observation
import SHAFTKit
import SwiftUI

enum DeckMode: String {
    case edit, grid, present, presenter
}

struct DeckPosition: Equatable {
    let mode: DeckMode
    let slide: String
    let index: Int
    let title: String
    let slideTitle: String
    let selected: [DeckLooking.Selection]
}

extension DeckLooking {
    func label(slide: String) -> String {
        switch selected.count {
        case 0: slide
        case 1: "\(slide) · " + String(localized: "1 object", table: "Deck")
        default: "\(slide) · " + String(localized: "\(selected.count) objects", table: "Deck")
        }
    }

    var turnLabel: String {
        let name = title.flatMap { $0.isEmpty ? nil : $0 } ?? slide
        return label(slide: String(localized: "Slide \(name)", table: "Deck") + " · \(slug)")
    }
}

struct DeckJump: Equatable {
    let id = UUID()
    let slide: String
    var el: String? = nil
    var source: UUID? = nil
}

struct DeckCapabilities: Equatable {
    var edit = false
    var history = false
    var google = false

    var fields: [String: Bool] { ["edit": edit, "history": history, "google": google] }
}

struct DeckExport {
    let name: String
    let data: Data
    let google: Bool

    static func filename(_ title: String, extension suffix: String) -> String {
        let forbidden = CharacterSet.controlCharacters.union(CharacterSet(charactersIn: #"/\:*?"<>|"#))
        let clean = title.components(separatedBy: forbidden).joined(separator: "-")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        return "\(clean.isEmpty ? "Deck" : String(clean.prefix(120))).\(suffix)"
    }
}

enum DeckMessage {
    case ready, view(DeckPosition, commanded: Bool), need([String]), comment(CommentAnchor), thread(String), dirty(Bool)
    case present(on: Bool, notes: Bool), link(URL)
    case edit(id: String, edit: DeckEdit), history, print, file(DeckExport)
    case failed(what: String, reason: String)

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
        case "view" where fields("mode", "slide", "index", "count", "title", "selected", "slideTitle")
            || fields("mode", "slide", "index", "count", "title", "selected"):
            guard let raw = body["mode"] as? String, let mode = DeckMode(rawValue: raw),
                  let slide = body["slide"] as? String, let index = Self.integer(body["index"]),
                  let count = Self.integer(body["count"]), (0...300).contains(count), (0...count).contains(index),
                  (index == 0 ? slide.isEmpty : Self.slideID(slide)), let title = body["title"] as? String,
                  title.unicodeScalars.count <= 120, let selected = body["selected"] as? [[String: Any]],
                  selected.count <= 20 else { return nil }
            guard body["slideTitle"] == nil || body["slideTitle"] is String else { return nil }
            let slideTitle = String((body["slideTitle"] as? String ?? "").unicodeScalars.prefix(120))
            var selection: [DeckLooking.Selection] = []
            for item in selected {
                guard Set(item.keys) == ["el", "kind", "label"], let el = Self.element(item["el"]),
                      let kind = Self.kind(item["kind"]), let label = item["label"] as? String,
                      label.unicodeScalars.count <= 100 else { return nil }
                selection.append(.init(el: el, kind: kind, label: label))
            }
            self = .view(DeckPosition(mode: mode, slide: slide, index: index, title: title,
                                      slideTitle: slideTitle, selected: selection), commanded: false)
        case "need" where fields("paths"):
            guard let paths = body["paths"] as? [String], !paths.isEmpty, paths.count <= 4096,
                  paths.allSatisfy(Self.imagePath) else { return nil }
            self = .need(paths)
        case "dirty" where fields("on"):
            guard let on = Self.boolean(body["on"]) else { return nil }
            self = .dirty(on)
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
        case "edit" where fields("id", "edit"):
            guard let id = body["id"] as? String, !id.isEmpty, id.utf8.count <= 128,
                  let edit = body["edit"] as? [String: Any],
                  Set(edit.keys).isSubset(of: ["base", "slides", "order", "skipped", "title"]),
                  let base = edit["base"] as? [String: Any],
                  Set(base.keys).isSubset(of: ["deck", "slides"]),
                  let data = try? JSONSerialization.data(withJSONObject: edit), data.count <= 100_000_000,
                  let request = try? JSONDecoder().decode(DeckEdit.self, from: data) else { return nil }
            self = .edit(id: id, edit: request)
        case "history" where fields():
            self = .history
        case "print" where fields():
            self = .print
        case "file" where fields("name", "mime", "data", "to"):
            guard let name = body["name"] as? String, name.utf8.count <= 1024,
                  name.rangeOfCharacter(from: CharacterSet.controlCharacters.union(
                    CharacterSet(charactersIn: #"/\:*?"<>|"#))) == nil,
                  let mime = body["mime"] as? String, let suffix = Self.extensions[mime],
                  (name as NSString).pathExtension == suffix,
                  let to = body["to"] as? String, to == "save" || (to == "google" && suffix == "pptx"),
                  let encoded = body["data"] as? String, !encoded.isEmpty, encoded.utf8.count <= 100_000_000,
                  let data = Data(base64Encoded: encoded), !data.isEmpty else { return nil }
            self = .file(DeckExport(name: name, data: data, google: to == "google"))
        case "failed" where fields("what", "reason"):
            guard let what = body["what"] as? String, ["png", "html", "pptx", "pdf"].contains(what),
                  let reason = body["reason"] as? String, !reason.isEmpty, reason.utf8.count <= 8192 else { return nil }
            self = .failed(what: what, reason: reason)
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

    private static let extensions = [
        "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
        "text/html": "html",
        "image/png": "png",
    ]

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
    var commentDictates = false
    var thread: String?
    private(set) var mode: DeckMode = .edit
    private(set) var modeRevision = UUID()
    @ObservationIgnored weak var bridge: ArtifactWebView.Coordinator?
    @ObservationIgnored weak var printer: ArtifactWebView.Coordinator?
    var printProblem: String?
    private var leaving = false
    private var pendingExit: (() -> Void)?
    private(set) var exitProblem: String?

    var canPrint: Bool { mode == .edit || mode == .grid }

    func print() {
        guard canPrint else { return }
        Task {
            do {
                guard let printer else { throw ArtifactPrintError.unavailable }
                try await printer.printArtifact()
            } catch {
                printProblem = error.localizedDescription
            }
        }
    }

    /// Download PDF: what Print… would print, as a PDF file `saver` saves where the operator picks.
    private(set) var makingPDF = false

    func downloadPDF(_ saver: DocumentSaver) {
        guard canPrint, !makingPDF else { return }
        makingPDF = true
        Task {
            defer { makingPDF = false }
            do {
                guard let printer else { throw ArtifactPrintError.unavailable }
                let file = try await printer.artifactPDF()
                saver.save(file.data, name: file.name)
            } catch {
                saver.problem = String(localized: "Could not make the PDF: \(error.localizedDescription)", table: "Deck")
            }
        }
    }

    func leave(_ action: @escaping () -> Void) {
        guard !leaving, pendingExit == nil else { return }
        guard let bridge else { action(); return }
        leaving = true
        Task {
            let problem = await bridge.flushEdits()
            leaving = false
            guard self.bridge === bridge else { return }
            if let problem {
                pendingExit = action
                exitProblem = problem
            } else {
                action()
            }
        }
    }

    func finishLeaving(discard: Bool) {
        let action = pendingExit
        pendingExit = nil
        exitProblem = nil
        if discard, let action {
            bridge?.discardEdits()
            action()
        }
    }

    func discardDeletedArtifact() {
        bridge?.discardEdits()
        bridge = nil
        finishLeaving(discard: false)
    }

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

extension View {
    func artifactPrintAlert(_ deck: DeckHost) -> some View {
        alert(Text("Could not print the artifact.", tableName: "Deck"), isPresented: Binding(
            get: { deck.printProblem != nil }, set: { if !$0 { deck.printProblem = nil } }
        ), presenting: deck.printProblem) { _ in
            Button("OK", role: .cancel) {}
        } message: { problem in
            Text(problem)
        }
    }

    func confirmDeckExit(_ deck: DeckHost) -> some View {
        alert(Text("Unsaved deck edits", tableName: "Deck"), isPresented: Binding(
            get: { deck.exitProblem != nil }, set: { if !$0 { deck.finishLeaving(discard: false) } }
        ), presenting: deck.exitProblem) { _ in
            Button(String(localized: "Stay", table: "Deck"), role: .cancel) {
                deck.finishLeaving(discard: false)
            }
            Button(String(localized: "Discard", table: "Deck"), role: .destructive) {
                deck.finishLeaving(discard: true)
            }
        } message: { problem in
            Text(problem)
        }
    }
}

struct ArtifactPrintButton: View {
    let deck: DeckHost
    let loaded: Bool

    var body: some View {
        Button(action: deck.print) {
            Label { Text("Print…", tableName: "Deck") } icon: { Image(systemName: "printer") }
        }
        .disabled(!loaded || !deck.canPrint)
    }
}

struct ArtifactPDFButton: View {
    let deck: DeckHost
    let loaded: Bool
    let saver: DocumentSaver

    var body: some View {
        Button { deck.downloadPDF(saver) } label: {
            Label { Text("Download PDF…", tableName: "Deck") } icon: { Image(systemName: "arrow.down.doc") }
        }
        .disabled(!loaded || !deck.canPrint || deck.makingPDF)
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
        let readOnly: Bool
    }

    private static var sessions: [Key: DeckPresentation] = [:]
    static func shared(instance: String, slug: String, readOnly: Bool) -> DeckPresentation {
        let key = Key(instance: instance, slug: slug, readOnly: readOnly)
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
