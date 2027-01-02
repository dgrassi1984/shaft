import Foundation
import Observation

/// An instance's documents and their comment threads (§10): the documents sheet reads this. Content and comment writes
/// read the open document again, so the threads and the sha on screen are the server's.
@MainActor
@Observable
public final class DocumentsStore: CommentWriting {
    /// A save the server refused because the document changed since it was read (`409 stale`, §10.4): what it has now
    /// (`sha`, nil when creating over an existing one) and what it has that the app's text has not (`diff`).
    public struct Conflict: Sendable, Equatable {
        public var path: String
        public var text: String
        public var sha: String?
        public var diff: String?
        public var message: String
    }

    public enum SaveOutcome: Sendable, Equatable {
        case saved(DocSaveResponse)
        case stale(Conflict)
        case refused(APIError)
        /// The save was given up (the sheet closed): nothing to say.
        case cancelled
    }

    public let instance: String
    /// The chat the sheet is over (`in_chat` marks are about it); nil for the current one.
    public var cid: String?
    public private(set) var list: DocsList?
    public private(set) var listRead = ReadState()
    public var listConfirmed: Bool { listRead.answered }
    public private(set) var open: DocumentDetail? {
        didSet { if open == nil { followFailure = nil } }
    }
    public private(set) var followFailure: String?
    /// Set when loading `path` answered `409 too_big`: its page still clears its "changed" mark at `"too-big"`.
    public private(set) var tooBigPath: String?
    public private(set) var loading = false
    /// The last answer (`said`) of a write, for the status line.
    public private(set) var said: String?
    /// The last failure: a refusal's message, the network's.
    public private(set) var error: APIError?
    /// Comments on their way (CommentOutbox), shared with this instance's other documents stores.
    public var outbox: CommentOutbox { CommentOutbox.shared("documents:\(instance)") }

    @ObservationIgnored private let client: APIClient
    @ObservationIgnored private var pendingFavorites: [String: Bool] = [:]
    @ObservationIgnored private var favoriteRevision = 0
    @ObservationIgnored private var listGeneration = 0
    @ObservationIgnored private var titleRevision = 0
    @ObservationIgnored private var renamedTitles: [String: (revision: Int, title: String)] = [:]

    public init(client: APIClient, instance: String, cid: String? = nil) {
        self.client = client
        self.instance = instance
        self.cid = cid
    }

    /// A pop out's own store, with the same instance and chat as the panel.
    public func sibling() -> DocumentsStore {
        DocumentsStore(client: client, instance: instance, cid: cid)
    }

    // MARK: Reading

    public func refresh() async {
        await refreshList()
    }

    /// Open a document (§10.2). A document over the size limit answers `409 too_big`: `error` says so and the sheet
    /// offers its download.
    public func load(_ path: String) async {
        tooBigPath = nil
        await run { [self] in
            let revision = titleRevision
            do {
                let detail = try await client.doc(instance, path: path, cid: cid)
                try Task.checkCancellation()
                open = keepingRenamedTitle(detail, since: revision)
                followFailure = nil
            } catch {
                if APIError.from(error)?.code == "too_big" { tooBigPath = path }
                throw error
            }
        }
    }

    /// Read one document without a spinner. A deletion clears it, and other failures leave any shown text open.
    public func followDocument(_ path: String) async {
        guard !loading, !Task.isCancelled else { return }
        let previous = open
        let revision = titleRevision
        do {
            let response = try await client.doc(instance, path: path, cid: cid)
            let detail = keepingRenamedTitle(response, since: revision)
            guard !Task.isCancelled, !loading, open == previous else { return }
            if tooBigPath == path { tooBigPath = nil }
            if detail != open { open = detail }
            followFailure = nil
            if previous?.path != path { error = nil }
        } catch {
            guard !Task.isCancelled, !loading, open == previous, let apiError = APIError.from(error) else { return }
            if apiError.code == "too_big" { tooBigPath = path }
            if apiError.code == "not_found" {
                open = nil
                self.error = apiError
            } else if open == nil {
                self.error = apiError
            } else {
                followFailure = apiError.message
            }
        }
    }

    public func close() {
        open = nil
        tooBigPath = nil
    }

    /// The document's bytes whatever its size (§10.3), for Download: from its row, its page, or one too big to show.
    /// It leaves `error` alone: a too-big document's page is drawn from that error (clearing it left a spinner where
    /// the page was), and a failed download is the caller's to say.
    public func download(_ path: String) async throws -> DownloadedFile {
        try await client.rawDoc(instance, path: path)
    }

    public func downloadWord(_ path: String) async throws -> DownloadedFile {
        try await client.wordDoc(instance, path: path)
    }

    public func googleAccounts() async throws -> [DeckGoogleAccount] {
        try await client.docGoogleAccounts(instance)
    }

    public func exportToGoogle(path: String, account: String) async throws -> URL {
        try await client.exportDocToGoogle(instance, path: path, account: account)
    }

    // MARK: Writing (§10.4, §10.5)

    /// Save `text` over the version read (`sha`), or create a document with `sha` `"none"`. A stale save comes back
    /// as `.stale`: save again with its `sha` to replace the newer version knowingly, or take that version.
    public func save(path: String, text: String, sha: String, dir: String? = nil) async -> SaveOutcome {
        do {
            let answer = try await client.saveDoc(instance, path: path, text: text, sha: sha, dir: dir, cid: cid)
            said = answer.said
            error = nil
            await reload(answer.path)
            await refreshList()
            return .saved(answer)
        } catch {
            guard let apiError = APIError.from(error) else { return .cancelled }
            if case .server(_, let body) = apiError, body.code == "stale" {
                return .stale(Conflict(path: path, text: text, sha: body.sha, diff: body.diff, message: apiError.message))
            }
            self.error = apiError
            return .refused(apiError)
        }
    }

    /// Autosave the operator's `text`, made from `base`, into the document as it is now (`DocumentAutosaver`): no spinner,
    /// and the open document is read again after, so its sha and threads are the server's.
    public func autosave(path: String, text: String, base: String, id: String) async throws -> DocAutosaveResponse {
        let answer = try await client.autosaveDoc(instance, path: path, text: text, base: base, id: id, cid: cid)
        said = answer.said
        error = nil
        await reload(answer.path)
        return answer
    }

    /// Delete a document as read (`sha`). True when it is gone; a stale sha or a refusal leaves `error` set.
    @discardableResult
    public func delete(path: String, sha: String) async -> Bool {
        let ok = await run { [self] in said = try await client.deleteDoc(instance, path: path, sha: sha).said }
        if ok {
            if open?.path == path { open = nil }
            await refreshList()
        }
        return ok
    }

    public func rename(_ path: String, title: String, updating instances: InstancesStore? = nil) async -> Bool {
        do {
            if let instances {
                try await instances.withPinWrite {
                    let answer = try await requestRename(path, title: title)
                    instances.adoptDocumentRename(answer, from: self)
                }
            } else {
                _ = try await requestRename(path, title: title)
            }
            return true
        } catch {
            if let failure = APIError.from(error) { self.error = failure }
            return false
        }
    }

    private func requestRename(_ path: String, title: String) async throws -> DocumentRename {
        let answer = try await client.renameDoc(instance, path: path, title: title)
        adoptDocumentTitle(answer.title, path: answer.path)
        if error?.code != "too_big" { error = nil }
        return answer
    }

    func adoptDocumentTitle(_ title: String, path: String) {
        titleRevision += 1
        renamedTitles[path] = (titleRevision, title)
        if let index = list?.docs.firstIndex(where: { $0.path == path }) {
            list?.docs[index].title = title
        }
        if open?.path == path { open?.title = title }
    }

    public func knownTitle(of path: String) -> String? {
        if let open, open.path == path { return open.title }
        return list?.docs.first(where: { $0.path == path })?.title
    }

    public func title(of path: String) -> String {
        knownTitle(of: path) ?? (path as NSString).lastPathComponent
    }

    /// Show the star while the server writes it. A refusal restores just this row's star.
    @discardableResult
    public func setFavorite(path: String, on: Bool) async -> APIError? {
        guard pendingFavorites[path] == nil,
              let entry = list?.docs.first(where: { $0.path == path }), entry.favoriteSupported,
              entry.favorite != on else { return nil }
        pendingFavorites[path] = on
        updateFavorite(path: path, on: on)
        defer {
            pendingFavorites[path] = nil
            favoriteRevision += 1
        }
        do {
            let answer = try await client.setDocFavorite(instance, path: path, favorite: on)
            updateFavorite(path: path, on: answer.favorite)
            return nil
        } catch {
            updateFavorite(path: path, on: entry.favorite)
            let failure = APIError.from(error)
            if let failure { self.error = failure }
            return failure
        }
    }

    private func updateFavorite(path: String, on: Bool) {
        if let index = list?.docs.firstIndex(where: { $0.path == path && $0.favoriteSupported }),
           list?.docs[index].favorite != on {
            list?.docs[index].favorite = on
        }
    }

    // MARK: Versions and suggestions (§10.7, §10.8)

    public func versions(path: String) async throws -> [DocumentVersion] {
        try await client.docVersions(instance, path: path).versions
    }

    public func version(path: String, id: Int) async throws -> DocumentVersionDetail {
        try await client.docVersion(instance, path: path, id: id)
    }

    public func restore(path: String, id: Int, sha: String) async -> Bool {
        await revise(path) { [self] in
            try await client.restoreDoc(instance, path: path, id: id, sha: sha, cid: cid).said
        }
    }

    public func decideSuggestions(path: String, items: [SuggestionItem], action: SuggestionAction) async -> Bool {
        guard !items.isEmpty else { return false }
        return await revise(path) { [self] in
            try await client.decideSuggestions(instance, doc: path, items: items, action: action, cid: cid).said
        }
    }

    private func revise(_ path: String, _ action: @MainActor () async throws -> String) async -> Bool {
        guard !loading else { return false }
        loading = true
        defer { loading = false }
        do {
            said = try await action()
            error = nil
            await reload(path)
            await refreshList()
            return true
        } catch {
            guard let apiError = APIError.from(error) else { return false }
            self.error = apiError
            if apiError.status == 409 { await reload(path) }
            return false
        }
    }

    /// Stop showing that a later write dropped lines the operator saved (the notice's Ignore).
    public func ignoreOverwritten(path: String) async -> Bool {
        await revise(path) { [self] in
            try await client.ignoreOverwritten(instance, path: path, cid: cid).said
        }
    }

    /// An edit the operator suggests: the file's exact text, what to put in its place, and the passage it reads as.
    public struct SuggestedEdit: Codable, Sendable, Equatable {
        public var old: String
        public var new: String
        public var anchor: CommentAnchor?

        public init(old: String, new: String, anchor: CommentAnchor?) {
            self.old = old
            self.new = new
            self.anchor = anchor
        }
    }

    /// Send the edits made in Suggest mode as suggestions on the version read (`sha`).
    public func suggest(path: String, sha: String, edits: [SuggestedEdit]) async -> Bool {
        await revise(path) { [self] in
            try await client.suggestDoc(instance, path: path, sha: sha, edits: edits, cid: cid).said
        }
    }

    // MARK: Comments (§10.6)

    /// How a post goes (CommentDelivery).
    public typealias Delivery = CommentDelivery

    /// A new thread on the open document (`anchor` nil: on the whole document).
    @discardableResult
    public func comment(anchor: CommentAnchor?, text: String, send: Delivery,
                        pid: String = APIClient.newPid()) async -> Bool {
        guard let doc = open else { return false }
        return await write { [self] in
            try await client.comment(instance, pid: pid, doc: doc.path, anchor: anchor, sha: doc.sha, text: text,
                                     send: send.rawValue, cid: cid).said
        }
    }

    @discardableResult
    public func reply(thread: String, text: String, send: Delivery, pid: String = APIClient.newPid()) async -> Bool {
        await write { [self] in
            try await client.reply(instance, pid: pid, thread: thread, text: text, send: send.rawValue, cid: cid).said
        }
    }

    @discardableResult
    public func edit(pid: String, text: String) async -> Bool {
        await write { [self] in try await client.editComment(instance, pid: pid, text: text).said }
    }

    @discardableResult
    public func deletePost(pid: String) async -> Bool {
        await write { [self] in try await client.deleteComment(instance, pid: pid).said }
    }

    /// Send a stored post: `.now` or `.cycle`.
    @discardableResult
    public func sendPost(pid: String, when: Delivery) async -> Bool {
        await write { [self] in try await client.sendComment(instance, pid: pid, when: when.rawValue, cid: cid).said }
    }

    @discardableResult
    public func setState(thread: String, resolved: Bool) async -> Bool {
        await write { [self] in
            try await client.setThreadState(instance, thread: thread, state: resolved ? "resolved" : "open").said
        }
    }

    // MARK: Plumbing

    private func write(_ action: @escaping @MainActor () async throws -> String) async -> Bool {
        let ok = await run { [self] in said = try await action() }
        if let path = open?.path { await reload(path, onlyWhileOpen: true) }
        await refreshList()
        return ok
    }

    private func keepingRenamedTitle(_ response: DocumentDetail, since revision: Int) -> DocumentDetail {
        var detail = response
        if let rename = renamedTitles[detail.path], rename.revision > revision {
            detail.title = rename.title
        }
        return detail
    }

    private func reload(_ path: String, onlyWhileOpen: Bool = false) async {
        let revision = titleRevision
        if let response = try? await client.doc(instance, path: path, cid: cid), !Task.isCancelled,
           !onlyWhileOpen || open?.path == path {
            let detail = keepingRenamedTitle(response, since: revision)
            if detail != open { open = detail }
            followFailure = nil
        }
    }

    /// False when the server did not answer: what is listed then may be the last known list.
    @discardableResult
    public func refreshList() async -> Bool {
        listGeneration += 1
        let request = listGeneration
        let revision = favoriteRevision
        let titles = titleRevision
        let chat = cid
        let query = chat.map { [URLQueryItem(name: "cid", value: $0)] } ?? []
        await client.restoreCached("/app/v1/docs/\(instance)", query: query, as: DocsList.self,
                                   if: { list == nil && request == listGeneration && revision == favoriteRevision && titles == titleRevision && cid == chat }) { value, _ in
            list = value
        }
        guard request == listGeneration, !Task.isCancelled, cid == chat else { return false }
        do {
            var result = try await client.docs(instance, cid: chat)
            // A read already in flight may predate a completed write. Polling reads again on its next pass.
            guard revision == favoriteRevision, request == listGeneration, cid == chat, !Task.isCancelled else { return false }
            for index in result.docs.indices {
                if let rename = renamedTitles[result.docs[index].path], rename.revision > titles {
                    result.docs[index].title = rename.title
                }
            }
            for index in result.docs.indices where result.docs[index].favoriteSupported {
                if let on = pendingFavorites[result.docs[index].path] {
                    result.docs[index].favorite = on
                }
            }
            if result != list { list = result }
            listRead.succeed()
            return true
        } catch {
            guard revision == favoriteRevision, request == listGeneration, cid == chat, !Task.isCancelled else { return false }
            listRead.fail(error)
            return false
        }
    }

    /// Follow the instance's list and the open document while the panel is on screen.
    public func follow() async {
        await refreshList()
        if let path = open?.path { await reload(path) }
    }

    @discardableResult
    private func run(_ body: @MainActor () async throws -> Void) async -> Bool {
        loading = true
        defer { loading = false }
        do {
            try await body()
            error = nil
            return true
        } catch {
            if let apiError = APIError.from(error) { self.error = apiError }
            return false
        }
    }
}

/// The documents list as the sheet shows it (the web's `docs_panel`): one folder level at a time, folders first, each
/// with what it holds added up, in the chosen order.
public enum DocsTree {
    public enum Sort: String, Sendable, CaseIterable {
        case name, size, modified

        /// The direction a head's first click gives: A→Z, largest, newest.
        public var firstAscending: Bool { self == .name }
    }

    public struct Folder: Sendable, Equatable, Identifiable {
        /// Relative to `notes/docs/`, no trailing slash.
        public var path: String
        public var name: String
        public var count: Int
        public var bytes: Int
        public var latest: Date?
        public var inChat: Bool
        public var changed: Bool = false
        public var openComments: Int

        public var id: String { path }
    }

    public struct Level: Sendable, Equatable {
        public var folders: [Folder]
        public var docs: [DocEntry]
    }

    /// The entries directly in `folder` (`""`: the top), folders first. `ascending`: A→Z, smallest first, oldest first;
    /// the web's default is newest first, and a head's first click gives A→Z, largest or newest (`Sort.firstAscending`).
    public static func level(_ docs: [DocEntry], in folder: String, sort: Sort = .modified,
                             ascending: Bool = false) -> Level {
        let prefix = folder.isEmpty ? "" : folder + "/"
        var folders: [String: Folder] = [:]
        var here: [DocEntry] = []
        for doc in docs where doc.path.hasPrefix(prefix) {
            let rest = doc.path.dropFirst(prefix.count)
            if let slash = rest.firstIndex(of: "/") {
                let name = String(rest[..<slash])
                var entry = folders[name] ?? Folder(path: prefix + name, name: name, count: 0, bytes: 0, latest: nil,
                                                    inChat: false, changed: false, openComments: 0)
                entry.count += 1
                entry.bytes += doc.bytes
                entry.latest = max(entry.latest ?? doc.mtime, doc.mtime)
                entry.inChat = entry.inChat || doc.inChat
                entry.changed = entry.changed || doc.changed
                entry.openComments += doc.openComments
                folders[name] = entry
            } else {
                here.append(doc)
            }
        }
        return Level(folders: ordered(Array(folders.values), sort: sort, ascending: ascending,
                                      name: \.name, size: \.bytes, date: \.latest),
                     docs: ordered(here, sort: sort, ascending: ascending,
                                   name: \.title, size: \.bytes, date: { $0.mtime }))
    }

    /// Favorites live in a flat list, so Name sorts by the same full path the row shows.
    public static func favorites(_ docs: [DocEntry], sort: Sort = .modified, ascending: Bool = false) -> Level {
        Level(folders: [], docs: ordered(docs.filter(\.favorite), sort: sort, ascending: ascending,
                                         name: \.favoriteTitle, size: \.bytes, date: { $0.mtime }))
    }

    private static func ordered<T>(_ items: [T], sort: Sort, ascending: Bool, name: (T) -> String,
                                   size: (T) -> Int, date: (T) -> Date?) -> [T] {
        items.sorted { a, b in
            switch sort {
            case .name:
                let order = name(a).localizedStandardCompare(name(b))
                return ascending ? order == .orderedAscending : order == .orderedDescending
            case .size:
                return ascending ? size(a) < size(b) : size(a) > size(b)
            case .modified:
                let (x, y) = (date(a) ?? .distantPast, date(b) ?? .distantPast)
                return ascending ? x < y : x > y
            }
        }
    }

    /// A size as the web shows it: `812 B`, `1.5 KB`, `2.3 MB`.
    public static func size(_ bytes: Int) -> String {
        if bytes < 1024 { return "\(bytes) B" }
        if bytes < 1024 * 1024 { return String(format: "%.1f KB", Double(bytes) / 1024) }
        return String(format: "%.1f MB", Double(bytes) / 1024 / 1024)
    }
}

/// A comment's anchor in a document's rendered text (§10.2): the selected text, up to 32 characters either side, and
/// its offset in UTF-16 code units.
public enum Anchoring {
    public static func anchor(in rendered: String, range: NSRange) -> CommentAnchor? {
        let text = rendered as NSString
        guard range.length > 0, range.location >= 0, NSMaxRange(range) <= text.length else { return nil }
        let exact = text.substring(with: range)
        guard !exact.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return nil }
        let before = max(0, range.location - 32)
        let after = min(text.length, NSMaxRange(range) + 32)
        return CommentAnchor(exact: String(exact.prefix(2000)),
                             prefix: text.substring(with: NSRange(location: before, length: range.location - before)),
                             suffix: text.substring(with: NSRange(location: NSMaxRange(range),
                                                                  length: after - NSMaxRange(range))),
                             start: range.location)
    }

    /// An anchor made in a page drawn without its first heading, as it is in the whole document: the heading is among
    /// the words before it again. `placed`: its `start` is known, not only the words around it.
    public static func anchor(_ anchor: CommentAnchor, under heading: String, placed: Bool) -> CommentAnchor {
        guard !heading.isEmpty else { return anchor }
        var whole = anchor
        let first = placed ? anchor.start <= anchor.prefix.utf16.count : anchor.prefix.unicodeScalars.count < 32
        // In scalars, as the server counts: 32 characters can be many more, past where it looks.
        if first { whole.prefix = String(String.UnicodeScalarView((heading + "\n" + anchor.prefix).unicodeScalars.suffix(32))) }
        if placed { whole.start += heading.utf16.count + 1 }
        return whole
    }

    /// Where an anchor sits in `rendered` now: its `exact` text, preferring the occurrence with its prefix and suffix,
    /// then the one nearest `start`. Nil when the text is no longer in the document.
    public static func locate(_ anchor: CommentAnchor, in rendered: String) -> NSRange? {
        guard !anchor.exact.allSatisfy(\.isWhitespace) else { return nil }
        let text = rendered as NSString
        let prefixLength = anchor.prefix.utf16.count, suffixLength = anchor.suffix.utf16.count
        var found: [NSRange] = []
        var from = 0
        while from < text.length {
            let range = text.range(of: anchor.exact, options: [], range: NSRange(location: from, length: text.length - from))
            if range.location == NSNotFound { break }
            found.append(range)
            from = range.location + 1
        }
        return nearest(found, to: anchor.start) { range in
            let end = NSMaxRange(range)
            guard range.location >= prefixLength, text.length - end >= suffixLength else { return false }
            return text.substring(with: NSRange(location: range.location - prefixLength, length: prefixLength)) == anchor.prefix
                && text.substring(with: NSRange(location: end, length: suffixLength)) == anchor.suffix
        }
    }

    private static func nearest(_ matches: [NSRange], to start: Int, fits: (NSRange) -> Bool) -> NSRange? {
        guard matches.count > 1 else { return matches.first }
        let contextual = matches.filter(fits)
        let offset = max(0, start)
        return (contextual.isEmpty ? matches : contextual).min { abs($0.location - offset) < abs($1.location - offset) }
    }

    public static func locate(_ thread: CommentThread, in rendered: String) -> (range: NSRange, loose: Bool)? {
        switch thread.place {
        case .absent:
            return thread.anchor.flatMap { locate($0, in: rendered) }.map { ($0, false) }
        case .missing:
            return nil
        case .found(let place):
            guard let match = locatePlace(place, in: rendered) else { return nil }
            return (match.range, place.loose || match.sure != "one")
        }
    }

    static func locatePlace(_ place: CommentPlace, in rendered: String) -> (range: NSRange, sure: String?)? {
        findPlace(place.anchor, in: rendered) ?? locateLongestLine(place, in: rendered).map { ($0, nil) }
    }

    private static func findPlace(_ anchor: CommentAnchor, in rendered: String) -> (range: NSRange, sure: String?)? {
        func pattern(_ text: String) -> String {
            let scalars = text.unicodeScalars
            let space = #"\p{White_Space}+"#
            let words = scalars.split { $0.properties.isWhitespace }
            guard !words.isEmpty else { return space }
            // The server's text has "🖼 " before a picture's words, "🖼 image" when it has none; here (RenderedText)
            // there are only its words, or a space or U+FFFC. Either is taken for the other
            var inner = "", k = 0
            while k < words.count {
                var word = String(words[k])
                k += 1
                if word.hasSuffix("🖼") {
                    inner += NSRegularExpression.escapedPattern(for: String(word.dropLast()))
                    guard k < words.count else { inner += "🖼?"; break }
                    let rest = words[k].dropFirst(5)
                    guard words[k].starts(with: "image".unicodeScalars), rest.first?.properties.isAlphabetic != true else {
                        inner += "(?:🖼\(space))?"
                        continue
                    }
                    inner += #"(?:(?:🖼\#(space))?image|\x{FFFC}|)"#
                    word = String(String.UnicodeScalarView(rest))
                    k += 1
                }
                inner += NSRegularExpression.escapedPattern(for: word) + (k < words.count ? space : "")
            }
            return (scalars.first?.properties.isWhitespace == true ? space : "") + inner
                + (scalars.last?.properties.isWhitespace == true ? space : "")
        }

        let quote = trimPlaceWhitespace(anchor.exact)
        let pre = trimPlaceWhitespace(anchor.prefix, edges: #"\A\p{White_Space}+"#)
        let post = trimPlaceWhitespace(anchor.suffix, edges: #"\p{White_Space}+\z"#)
        guard !quote.isEmpty, let exact = try? NSRegularExpression(pattern: pattern(quote)) else { return nil }
        let prefix = pre.isEmpty ? nil : try? NSRegularExpression(pattern: pattern(pre) + #"\z"#)
        let suffix = post.isEmpty ? nil : try? NSRegularExpression(pattern: #"\A"# + pattern(post))
        let preLength = pre.utf16.count, postLength = post.utf16.count
        let preWindow = preLength * 4 + 64, postWindow = postLength * 4 + 64

        let text = rendered as NSString
        let offset = max(0, anchor.start)
        var best: (range: NSRange, rank: Int, distance: Int)?
        var fitting = 0
        var from = 0
        while from < text.length,
              let match = exact.firstMatch(in: rendered, range: NSRange(location: from, length: text.length - from)) {
            let range = match.range, start = range.location, end = NSMaxRange(range)
            let first = text.character(at: start)
            from = start + ((0xD800...0xDBFF).contains(first) ? 2 : 1)
            guard range.length > 0 else { continue }          // a picture without words, alone
            let before = min(start, preWindow), after = min(text.length - end, postWindow)
            let fits = (prefix == nil || prefix?.firstMatch(in: rendered,
                range: NSRange(location: start - before, length: before)) != nil)
                && (suffix == nil || suffix?.firstMatch(in: rendered,
                    range: NSRange(location: end, length: after)) != nil)
            if fits { fitting += 1 }
            let literal = text.substring(with: range).utf16.elementsEqual(quote.utf16)
            let literalContext = fits && preLength <= before && postLength <= after
                && text.substring(with: NSRange(location: start - preLength, length: preLength)).utf16.elementsEqual(pre.utf16)
                && text.substring(with: NSRange(location: end, length: postLength)).utf16.elementsEqual(post.utf16)
            let rank = literal && literalContext ? 3 : fits ? 2 : literal ? 1 : 0
            let distance = abs(start - offset)
            if let best, best.rank > rank || (best.rank == rank && best.distance <= distance) { continue }
            best = (range, rank, distance)
        }
        guard let best else { return nil }
        let sure = fitting == 1 ? "one" : best.rank == 3 && best.range.location == anchor.start ? "start" : nil
        return (best.range, sure)
    }

    private static func trimPlaceWhitespace(_ text: String, edges: String = #"\A\p{White_Space}+|\p{White_Space}+\z"#)
        -> String {
        text.replacingOccurrences(of: edges, with: "", options: .regularExpression)
    }

    private static func locateLongestLine(_ place: CommentPlace, in rendered: String) -> NSRange? {
        let lines = place.exact.split(omittingEmptySubsequences: false, whereSeparator: \.isNewline)
        guard lines.count > 1 else { return nil }
        let trimmed = lines.map { trimPlaceWhitespace(String($0)) }
        guard let index = trimmed.indices.max(by: { trimmed[$0].utf16.count < trimmed[$1].utf16.count }),
              !trimmed[index].isEmpty else { return nil }
        let line = lines[index]
        let offset = place.exact[..<line.startIndex].utf16.count
            + line.unicodeScalars.prefix { $0.properties.isWhitespace }.count
        let start = min(place.start, Int.max - offset) + offset
        let anchor = CommentAnchor(exact: trimmed[index], prefix: index == 0 ? place.prefix : "",
                                   suffix: index == lines.count - 1 ? place.suffix : "", start: start)
        return findPlace(anchor, in: rendered)?.range
    }
}
