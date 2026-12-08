import Foundation
import Observation

@MainActor @Observable
public final class ArtifactsStore: CommentWriting {
    public private(set) var list: ArtifactsList?
    public private(set) var open: ArtifactPage?
    public private(set) var error: APIError?
    /// Why what shows may be out of date: a refresh that failed, or the open artifact gone from the list. Never
    /// silent: the open page stays, with this above it.
    public private(set) var stale: String?

    private let client: APIClient
    public let instance: String
    public var cid: String?
    @ObservationIgnored private var requestedSlug: String?
    /// The page being fetched, so a poll never asks for it again while an answer is on its way (two answers could
    /// land out of order: a late failure over a page already shown).
    @ObservationIgnored private var loading: String?
    /// Which fetch set `loading`: a cancelled fetch of the same slug (A → B → A) ending late never clears a newer one's.
    @ObservationIgnored private var loadingTurn = 0

    public init(client: APIClient, instance: String, cid: String? = nil) {
        self.client = client
        self.instance = instance
        self.cid = cid
    }

    public func refresh() async {
        do {
            try await refreshList()
            if requestedSlug == nil { error = nil }
        } catch {
            if requestedSlug == nil, let apiError = APIError.from(error) { self.error = apiError }
        }
    }

    public func load(_ slug: String) async {
        if requestedSlug != slug {
            requestedSlug = slug
            open = nil
            error = nil
            stale = nil             // what was said of the artifact before (gone, not refreshed) is not this one's
        }
        loadingTurn += 1
        let turn = loadingTurn
        loading = slug
        defer { if loadingTurn == turn { loading = nil } }
        do {
            let page = try await client.artifactPage(instance, slug: slug)
            guard requestedSlug == slug, !Task.isCancelled else { return }
            open = page
            error = nil
            stale = nil
        } catch {
            guard requestedSlug == slug, !Task.isCancelled, let apiError = APIError.from(error) else { return }
            if open?.slug == slug {
                stale = "Not refreshed: \(apiError.message)"      // the page shown stays, with why it may be old
            } else {
                self.error = apiError
            }
        }
    }

    public func close() {
        stale = nil
        requestedSlug = nil
        open = nil
        error = nil
    }

    public func follow() async {
        if list == nil {
            await refresh()
            return
        }
        do {
            try await refreshList()
        } catch {
            if !Task.isCancelled, let apiError = APIError.from(error) { stale = "Not refreshed: \(apiError.message)" }
            return
        }
        guard let page = open else {
            stale = nil
            // An artifact asked for that did not load (offline, a 500): try it again while it is listed, never leave it
            // blank for good; one gone from the list is said, not asked for every 3 s.
            if let slug = requestedSlug, loading == nil {
                if list?.artifacts.contains(where: { $0.slug == slug }) == true {
                    await load(slug)
                } else {
                    stale = "This artifact is not there any more."
                }
            }
            return
        }
        guard let entry = list?.artifacts.first(where: { $0.slug == page.slug }) else {
            stale = "This artifact is not there any more: what shows is its last version."
            return
        }
        stale = nil
        // A new version, or its comments changed (the instance answered one without touching the page)
        if entry.version != page.version || entry.commentsRev != page.commentsRev { await load(page.slug) }
    }

    // MARK: Comments (§10.6, on the whole artifact)

    @discardableResult
    public func comment(anchor: CommentAnchor?, text: String, send: CommentDelivery,
                        pid: String = APIClient.newPid()) async -> Bool {
        guard let page = open else { return false }
        return await write { [self] in
            _ = try await client.comment(instance, pid: pid, doc: page.target, anchor: anchor, sha: page.version,
                                         text: text, send: send.rawValue, cid: cid)
        }
    }

    @discardableResult
    public func reply(thread: String, text: String, send: CommentDelivery,
                      pid: String = APIClient.newPid()) async -> Bool {
        await write { [self] in
            _ = try await client.reply(instance, pid: pid, thread: thread, text: text, send: send.rawValue, cid: cid)
        }
    }

    @discardableResult
    public func edit(pid: String, text: String) async -> Bool {
        await write { [self] in _ = try await client.editComment(instance, pid: pid, text: text) }
    }

    @discardableResult
    public func deletePost(pid: String) async -> Bool {
        await write { [self] in _ = try await client.deleteComment(instance, pid: pid) }
    }

    @discardableResult
    public func sendPost(pid: String, when: CommentDelivery) async -> Bool {
        await write { [self] in _ = try await client.sendComment(instance, pid: pid, when: when.rawValue, cid: cid) }
    }

    @discardableResult
    public func setState(thread: String, resolved: Bool) async -> Bool {
        await write { [self] in
            _ = try await client.setThreadState(instance, thread: thread, state: resolved ? "resolved" : "open")
        }
    }

    /// A comment write, then the open page (its threads) and the list (its count) read again. A failed write says
    /// why in `error` and leaves the page as it is.
    private func write(_ action: @escaping @MainActor () async throws -> Void) async -> Bool {
        do {
            try await action()
        } catch {
            if let apiError = APIError.from(error) { self.error = apiError }
            return false
        }
        error = nil
        if let slug = open?.slug, let page = try? await client.artifactPage(instance, slug: slug),
           requestedSlug == slug {
            open = page
        }
        try? await refreshList()
        return true
    }

    private func refreshList() async throws {
        let updated = try await client.artifacts(instance)
        try Task.checkCancellation()
        if list != updated { list = updated }
    }
}
