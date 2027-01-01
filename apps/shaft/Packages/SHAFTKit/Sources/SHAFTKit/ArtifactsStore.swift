import Foundation
import Observation

@MainActor @Observable
public final class ArtifactsStore: CommentWriting {
    /// Where the server routed a sent artifact comment when it differs from the chat the panel is in.
    public struct FollowChat: Equatable, Sendable {
        public let chat: String
        public let slug: String

        public var ref: ChatRef { ChatRef(cid: chat) ?? .from }

        public init(chat: String, slug: String) {
            self.chat = chat
            self.slug = slug
        }
    }

    public private(set) var list: ArtifactsList?
    public private(set) var listRead = ReadState()
    public var listConfirmed: Bool { listRead.answered }
    public private(set) var open: ArtifactPage?
    public private(set) var deckState: DeckState?
    public private(set) var deckHTMLVersion: String?
    public private(set) var error: APIError?
    /// Comments on their way (CommentOutbox), shared with this instance's other artifacts stores.
    public var outbox: CommentOutbox { CommentOutbox.shared("artifacts:\(instance)") }
    /// Why what shows may be out of date: a refresh that failed, or the open artifact gone from the list. Never
    /// silent: the open page stays, with this above it.
    public private(set) var stale: String?
    /// Set when a sent comment routed to a different conversation than `cid`, so the UI can open that thread with this
    /// artifact beside it. Cleared by the UI once handled.
    public var followChat: FollowChat?

    private let client: APIClient
    public let instance: String
    public var cid: String?
    @ObservationIgnored private var requestedSlug: String?
    @ObservationIgnored private var loadTask: Task<Void, Never>?
    @ObservationIgnored private var listTask: Task<Bool, Error>?
    @ObservationIgnored private var pending: (entry: ArtifactEntry?, comments: Bool)?
    @ObservationIgnored private var generation = 0
    @ObservationIgnored private var deckWriteInFlight = false
    @ObservationIgnored private var listWriteRevision = 0
    @ObservationIgnored private var followTask: Task<Void, Never>?
    @ObservationIgnored private var needsFollow = false
    @ObservationIgnored private var pagePlaces: [String: CommentPlace?] = [:]
    @ObservationIgnored private var serverPlaces: [String: CommentThread.Placement] = [:]
    @ObservationIgnored private var placeReport = 0

    public init(client: APIClient, instance: String, cid: String? = nil) {
        self.client = client
        self.instance = instance
        self.cid = cid
    }

    public func refresh() async {
        try? await refreshList()
    }

    public func delete(_ slug: String, updating instances: InstancesStore? = nil) async -> Bool {
        do {
            if let instances {
                try await instances.withPinWrite {
                    let answer = try await requestDeletion(slug)
                    instances.forgetArtifactPin(instance, slug: slug, pins: answer.map { PinsResponse(pins: $0.pins, sidebarPins: $0.sidebarPins) })
                }
            } else {
                _ = try await requestDeletion(slug)
            }
            return true
        } catch {
            if let failure = APIError.from(error) { self.error = failure }
            return false
        }
    }

    public func rename(_ slug: String, title: String, updating instances: InstancesStore? = nil) async -> Bool {
        do {
            if let instances {
                try await instances.withPinWrite {
                    let answer = try await requestRename(slug, title: title)
                    instances.adoptArtifactRename(answer, from: self)
                }
            } else {
                _ = try await requestRename(slug, title: title)
            }
            return true
        } catch {
            if let failure = APIError.from(error) { self.error = failure }
            return false
        }
    }

    private func requestRename(_ slug: String, title: String) async throws -> ArtifactRename {
        let answer = try await client.renameArtifact(instance, slug: slug, title: title)
        adoptArtifactTitle(answer.title, slug: answer.slug)
        error = nil
        return answer
    }

    func adoptArtifactTitle(_ title: String, slug: String) {
        listWriteRevision += 1
        if let index = list?.artifacts.firstIndex(where: { $0.slug == slug }) {
            list?.artifacts[index].title = title
        }
        updateOpenTitle(title, slug: slug)
    }

    private func updateOpenTitle(_ title: String, slug: String) {
        if open?.slug == slug, open?.title != title { open?.title = title }
        if deckState?.slug == slug, deckState?.title != title { deckState?.title = title }
    }

    private func requestDeletion(_ slug: String) async throws -> ArtifactDeletion? {
        let answer: ArtifactDeletion?
        do {
            answer = try await client.deleteArtifact(instance, slug: slug)
        } catch let failure as APIError where failure.status == 404 {
            answer = nil
        }
        listWriteRevision += 1
        list?.artifacts.removeAll { $0.slug == slug }
        if requestedSlug == slug { close() }
        error = nil
        if answer == nil {
            let previous = listTask
            Task {
                _ = try? await previous?.value
                await refresh()
            }
        }
        return answer
    }

    public func load(_ slug: String) async {
        if requestedSlug != slug {
            generation += 1
            requestedSlug = slug
            clearPlaces()
            open = nil
            deckState = nil
            deckHTMLVersion = nil
            error = nil
            stale = nil
        } else if let loadTask {
            await loadTask.value
            return
        }
        await enqueue(entry: nil, comments: true)
    }

    private func enqueue(entry: ArtifactEntry?, comments: Bool) async {
        guard !deckWriteInFlight || open == nil else { return }
        pending = (entry, comments || pending?.comments == true)
        if loadTask == nil {
            loadTask = Task {
                while let request = pending, let slug = requestedSlug {
                    pending = nil
                    await fetch(slug, generation: generation, entry: request.entry, comments: request.comments)
                }
                loadTask = nil
            }
        }
        await loadTask?.value
    }

    private func fetch(_ slug: String, generation turn: Int, entry: ArtifactEntry?, comments: Bool) async {
        let revision = listWriteRevision
        defer {
            if turn == generation, revision != listWriteRevision, pending == nil {
                pending = (nil, true)
            }
        }
        do {
            let page: ArtifactPage
            var state = deckState
            if var current = open, current.kind == "deck", entry?.kind != "page" {
                // Threads are only available on the page route. Keep the original HTML for WebKit.
                let response = comments ? try await client.artifactPage(instance, slug: slug) : nil
                guard turn == generation, revision == listWriteRevision else { return }
                if let response, response.kind != "deck" {
                    setPage(response)
                    return
                }
                let listedVersion = entry?.version ?? current.version
                let pageVersion = response?.version ?? current.version
                if listedVersion != current.version || pageVersion != current.version {
                    let updated = try await client.deck(instance, slug: slug)
                    current.version = updated.version
                    current.title = updated.title
                    current.problems = updated.problems
                    state = updated
                }
                current.title = response?.title ?? entry?.title ?? current.title
                state?.title = current.title
                if let response {
                    current.threads = response.threads
                    current.commentsRev = response.commentsRev
                }
                page = current
            } else {
                let response = try await client.artifactPage(instance, slug: slug)
                guard turn == generation, revision == listWriteRevision else { return }
                setPage(response)
                return
            }
            guard turn == generation, revision == listWriteRevision else { return }
            if deckState != state { deckState = state }
            if open != page { open = page }
            error = nil
            stale = nil
        } catch {
            guard turn == generation, revision == listWriteRevision, let apiError = APIError.from(error) else { return }
            if open?.slug == slug {
                stale = "Not refreshed: \(apiError.message)"
            } else {
                self.error = apiError
            }
        }
    }

    private func setPage(_ response: ArtifactPage) {
        var page = response
        if page.kind != "page" || page.slug != open?.slug || page.version != open?.version {
            clearPlaces()
        }
        if page.kind == "page" {
            serverPlaces = page.threads.reduce(into: [:]) { $0[$1.id] = $1.place }
            applyPlaces(to: &page)
        }
        deckHTMLVersion = page.kind == "deck" ? page.version : nil
        deckState = nil
        if page.kind == "deck",
           let start = page.html.range(of: #"<script type="application/json" id="shaft-deck">"#)?.upperBound,
           let end = page.html.range(of: "</script>", range: start..<page.html.endIndex)?.lowerBound {
            deckState = try? JSONDecoder().decode(DeckState.self, from: Data(page.html[start..<end].utf8))
            deckState?.title = page.title
        }
        if open != page { open = page }
        error = nil
        stale = nil
    }

    public func close() {
        generation += 1
        pending = nil
        stale = nil
        requestedSlug = nil
        clearPlaces()
        open = nil
        deckState = nil
        deckHTMLVersion = nil
        error = nil
    }

    @discardableResult
    public func reportPlaces(slug: String, version: String, text: String, marks: [PageMark]) async -> Bool {
        guard open?.kind == "page", open?.slug == slug, open?.version == version, !Task.isCancelled else {
            return false
        }
        placeReport += 1
        let report = placeReport
        guard let answer = try? await client.artifactPlaces(instance, slug: slug, version: version,
                                                           text: text, marks: marks),
              !Task.isCancelled, report == placeReport, answer.slug == slug, answer.version == version,
              var page = open, page.kind == "page", page.slug == slug, page.version == version else { return false }
        pagePlaces = answer.places
        applyPlaces(to: &page)
        if open != page { open = page }
        return true
    }

    private func clearPlaces() {
        pagePlaces = [:]
        serverPlaces = [:]
        placeReport += 1
    }

    private func applyPlaces(to page: inout ArtifactPage) {
        for index in page.threads.indices {
            let id = page.threads[index].id
            if let place = pagePlaces[id] {
                page.threads[index].place = place.map { .found($0) } ?? .missing
            } else if let place = serverPlaces[id] {
                page.threads[index].place = place
            }
        }
    }

    public func followPinned(_ slug: String) async {
        if open?.slug == slug {
            await follow()
        } else if requestedSlug != slug || error?.status != 404 {
            await load(slug)
        }
    }

    public func follow() async {
        needsFollow = true
        if followTask == nil {
            followTask = Task {
                while needsFollow {
                    needsFollow = false
                    await followOnce()
                }
                followTask = nil
            }
        }
        await followTask?.value
    }

    private func followOnce() async {
        if let loadTask { await loadTask.value }
        guard !deckWriteInFlight else { return }
        let turn = generation
        if list == nil {
            await refresh()
            return
        }
        do {
            try await refreshList()
        } catch {
            if turn == generation, open != nil, let apiError = APIError.from(error) {
                stale = "Not refreshed: \(apiError.message)"
            }
            return
        }
        guard turn == generation, loadTask == nil, let slug = requestedSlug else { return }
        guard let entry = list?.artifacts.first(where: { $0.slug == slug }) else {
            stale = open == nil ? "This artifact is not there any more."
                : "This artifact is not there any more: what shows is its last version."
            return
        }
        guard let page = open else {
            await load(slug)
            return
        }
        let comments = entry.commentsRev != page.commentsRev
        let edited = entry.version != page.version
        if edited || comments || entry.kind != page.kind {
            // The thread's doc_changed flag is relative to the version returned by the page route.
            await enqueue(entry: entry, comments: comments || (edited && !page.threads.isEmpty))
        } else {
            updateOpenTitle(entry.title, slug: slug)
            stale = nil
        }
    }

    public func artifactState(slug: String) async throws -> ArtifactState {
        try await client.artifactState(instance, slug: slug)
    }

    public func setArtifactState(slug: String, op: String, key: String, json: String?) async throws -> ArtifactState {
        try await client.setArtifactState(instance, slug: slug, op: op, key: key, json: json)
    }

    public func sendPageMessage(slug: String, version: String, rev: String, text: String,
                                edited: Bool, mid: String) async throws -> PageMessageResponse {
        try await client.sendPageMessage(instance, slug: slug, version: version, rev: rev,
                                         text: text, edited: edited, mid: mid)
    }

    public func deckImage(slug: String, path: String) async throws -> DeckImage {
        try await client.deckImage(instance, slug: slug, path: path)
    }

    public func editDeck(slug: String, edit: DeckEdit) async throws -> DeckState {
        try await writeDeck(slug: slug) { try await client.editDeck(instance, slug: slug, edit: edit) }
    }

    public func deckVersions(slug: String) async throws -> [DeckVersion] {
        try await client.deckVersions(instance, slug: slug)
    }

    public func deckVersion(slug: String, version: String) async throws -> DeckState {
        try await client.deckVersion(instance, slug: slug, version: version)
    }

    public func restoreDeck(slug: String, version: String, slide: String?) async throws -> DeckState {
        try await restoreDeck(slug: slug, version: version, slide: slide, live: nil)
    }

    public func restoreDeck(slug: String, version: String, slide: String?, live: String?) async throws -> DeckState {
        try await writeDeck(slug: slug) {
            try await client.restoreDeck(instance, slug: slug, version: version, slide: slide, live: live)
        }
    }

    public func deckGoogleAccounts() async throws -> [DeckGoogleAccount] {
        try await client.deckGoogleAccounts(instance)
    }

    public func exportDeckToGoogle(slug: String, account: String, title: String, data: Data) async throws -> URL {
        try await client.exportDeckToGoogle(instance, slug: slug, account: account, title: title, data: data)
    }

    private func writeDeck(slug: String, action: () async throws -> DeckState) async throws -> DeckState {
        guard open?.slug == slug, open?.kind == "deck", !deckWriteInFlight else { throw CancellationError() }
        deckWriteInFlight = true
        listWriteRevision += 1
        generation += 1
        pending = nil
        let turn = generation
        let revision = listWriteRevision
        defer {
            listWriteRevision += 1
            deckWriteInFlight = false
        }
        do {
            let state = try await action()
            if turn == generation { adopt(state, keepTitle: revision != listWriteRevision) }
            return state
        } catch {
            if turn == generation, case .server(409, let refusal)? = error as? APIError,
               refusal.code == "changed", let state = refusal.state {
                adopt(state, keepTitle: revision != listWriteRevision)
            }
            throw error
        }
    }

    private func adopt(_ response: DeckState, keepTitle: Bool) {
        guard var page = open, page.slug == response.slug else { return }
        var state = response
        if keepTitle { state.title = page.title }
        // Keep the loaded document and its threads. Polls now compare against the version just written.
        page.version = state.version
        page.title = state.title
        page.problems = state.problems
        deckState = state
        open = page
        error = nil
        stale = nil
    }

    public func openWord(attachment: String) async throws -> WordArtifact {
        try await client.openWord(instance, attachment: attachment)
    }

    public func downloadWord(slug: String, comments: Bool) async throws -> (file: DownloadedFile, unplaced: Int) {
        try await client.downloadWord(instance, slug: slug, comments: comments)
    }

    public func downloadHTML(slug: String) async -> String? {
        guard let page = open, page.slug == slug else { return nil }
        guard page.kind == "deck", page.version != deckHTMLVersion else { return page.html }
        do {
            return try await client.artifactPage(instance, slug: slug).html
        } catch {
            if open?.slug == slug, let apiError = APIError.from(error) { self.error = apiError }
            return nil
        }
    }

    // MARK: Comments (§10.6, on the whole artifact)

    @discardableResult
    public func comment(anchor: CommentAnchor?, text: String, send: CommentDelivery,
                        pid: String = APIClient.newPid()) async -> Bool {
        guard let page = open else { return false }
        return await write(slug: page.slug) { [self] in
            try await client.comment(instance, pid: pid, doc: page.target, anchor: anchor, sha: page.version,
                                     text: text, send: send.rawValue, cid: cid)
        }
    }

    @discardableResult
    public func reply(thread: String, text: String, send: CommentDelivery,
                      pid: String = APIClient.newPid()) async -> Bool {
        let slug = open?.slug ?? requestedSlug
        return await write(slug: slug) { [self] in
            try await client.reply(instance, pid: pid, thread: thread, text: text, send: send.rawValue, cid: cid)
        }
    }

    @discardableResult
    public func edit(pid: String, text: String) async -> Bool {
        await write { [self] in try await client.editComment(instance, pid: pid, text: text) }
    }

    @discardableResult
    public func deletePost(pid: String) async -> Bool {
        await write { [self] in try await client.deleteComment(instance, pid: pid) }
    }

    @discardableResult
    public func sendPost(pid: String, when: CommentDelivery) async -> Bool {
        let slug = open?.slug ?? requestedSlug
        return await write(slug: slug) { [self] in
            try await client.sendComment(instance, pid: pid, when: when.rawValue, cid: cid)
        }
    }

    @discardableResult
    public func setState(thread: String, resolved: Bool) async -> Bool {
        await write { [self] in
            try await client.setThreadState(instance, thread: thread, state: resolved ? "resolved" : "open")
        }
    }

    /// A comment write, then the open page (its threads) and the list (its count) read again. A failed write says
    /// why in `error` and leaves the page as it is.
    private func write(slug: String? = nil, _ action: @escaping @MainActor () async throws -> CommentResponse) async -> Bool {
        let turn = generation
        let response: CommentResponse
        do {
            response = try await action()
        } catch {
            if turn == generation, let apiError = APIError.from(error) { self.error = apiError }
            return false
        }
        if turn == generation {
            error = nil
            if open != nil { await enqueue(entry: nil, comments: true) }
        }
        listWriteRevision += 1
        if let listTask { _ = try? await listTask.value }
        try? await refreshList()
        if turn == generation, let slug, let target = response.chat,
           let targetRef = ChatRef(cid: target), targetRef != (ChatRef(cid: cid) ?? .from) {
            followChat = FollowChat(chat: target, slug: slug)
        }
        return true
    }

    private func refreshList() async throws {
        if listTask == nil {
            let revision = listWriteRevision
            listTask = Task {
                defer { listTask = nil }
                await client.restoreCached("/app/v1/artifacts/\(instance)", as: ArtifactsList.self,
                                           if: { list == nil && revision == listWriteRevision && revision == 0 }) { value, _ in
                    list = value
                }
                do {
                    let updated = try await client.artifacts(instance)
                    guard revision == listWriteRevision else { return false }
                    if list != updated { list = updated }
                    listRead.succeed()
                    return true
                } catch {
                    if revision != listWriteRevision { return false }
                    listRead.fail(error)
                    throw error
                }
            }
        }
        if try await listTask?.value == false { throw CancellationError() }
    }
}
