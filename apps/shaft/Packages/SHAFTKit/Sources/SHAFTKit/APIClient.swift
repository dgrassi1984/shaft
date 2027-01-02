import Foundation
import Synchronization

/// What a paired device holds: where the server is and its bearer (§1.2, §2). Kept in the Keychain (`PairingStore`).
public struct ServerCredential: Codable, Sendable, Equatable {
    /// Everything before `/pair` in the pairing link: `https://<mac>.<tailnet>.ts.net:8444`.
    public var baseURL: URL
    public var device: String
    public var secret: String
    /// The name given to `shaft web pair --name`.
    public var name: String
    /// The tailnet login it was paired by.
    public var login: String

    public init(baseURL: URL, device: String, secret: String, name: String, login: String) {
        self.baseURL = baseURL
        self.device = device
        self.secret = secret
        self.name = name
        self.login = login
    }

    var bearer: String { "Bearer \(device).\(secret)" }
}

/// A conditional or long-polled `GET`: the value, or `304` (nothing new).
public enum Conditional<Value: Sendable>: Sendable {
    case value(Value, etag: String?)
    case notModified
}

/// A file the server sent (§8, §10.3).
public struct DownloadedFile: Sendable, Equatable {
    public var data: Data
    /// From `Content-Disposition` (`filename*=UTF-8''…` or `filename="…"`), nil when it names none.
    public var filename: String?
    public var mimeType: String?
}

/// A file to send with a message: a local copy the app owns (the draft's or the outbox's), read at send time.
public struct OutgoingFile: Codable, Sendable, Equatable {
    public var name: String
    public var mimeType: String
    public var fileURL: URL
    public var photoCodes: [PhotoCode]?

    public init(name: String, mimeType: String, fileURL: URL) {
        self.name = name
        self.mimeType = mimeType
        self.fileURL = fileURL
    }
}

/// A message as `POST /app/v1/chat/<n>/send` takes it (§6).
public struct OutgoingMessage: Codable, Sendable, Equatable {
    public var mid: String
    public var text: String
    public var mode: SendMode
    public var quotes: [Quote]
    public var retryOf: Int?
    public var replyTarget: String? = nil
    public var inReplyTo: String? { replyTarget ?? quotes.last(where: { $0.inReplyTo != nil })?.inReplyTo }
    public var files: [OutgoingFile]
    /// Spoken in voice mode and transcribed on the device: sent as `voice=1` (§6). False for a typed message.
    public var voice: Bool
    /// The conversation it was written in (`ChatRef.draftKey`): a thread's id, sent as `cid` in every mode; `"from"`
    /// for the From conversation; nil for the current chat (a server before threads, or
    /// a send that lets the server pick the most recently active thread).
    public var cid: String?
    public var looking: DeckLooking? = nil
    /// How a spoken message was said (`voice`), measured on this device: sent beside the text, never in it.
    public var manner: SpokenManner? = nil
    /// Which screen sent this message; nil means this device's own app.
    public var surface: MessageSurface? = nil

    public init(mid: String = OutgoingMessage.newMid(), text: String, mode: SendMode = .now, quotes: [Quote] = [],
                retryOf: Int? = nil, files: [OutgoingFile] = [], voice: Bool = false, cid: String? = nil) {
        self.mid = mid
        self.text = text
        self.mode = mode
        self.quotes = quotes
        self.retryOf = retryOf
        self.files = files
        self.voice = voice
        self.cid = cid
    }

    private enum CodingKeys: String, CodingKey {
        case mid, text, mode, quotes, retryOf, files, voice, cid, looking, manner, surface, replyTarget
    }

    /// The conversation id in every send mode, including `"from"`.
    public var sentCid: String? {
        guard let cid, !cid.isEmpty else { return nil }
        return cid
    }

    /// A message stored before `voice` existed has no such key: it was typed. One stored before threads has no `cid`:
    /// it was for the current chat.
    public init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        mid = try container.decode(String.self, forKey: .mid)
        text = try container.decode(String.self, forKey: .text)
        mode = try container.decode(SendMode.self, forKey: .mode)
        quotes = try container.decode([Quote].self, forKey: .quotes)
        retryOf = try container.decodeIfPresent(Int.self, forKey: .retryOf)
        replyTarget = try container.decodeIfPresent(String.self, forKey: .replyTarget)
        files = try container.decode([OutgoingFile].self, forKey: .files)
        voice = try container.decodeIfPresent(Bool.self, forKey: .voice) ?? false
        cid = try container.decodeIfPresent(String.self, forKey: .cid)
        looking = try container.decodeIfPresent(DeckLooking.self, forKey: .looking)
        manner = try? container.decodeIfPresent(SpokenManner.self, forKey: .manner)
        surface = try? container.decodeIfPresent(MessageSurface.self, forKey: .surface)
    }

    /// A new message id: a lowercase UUID (§1.3).
    public static func newMid() -> String { UUID().uuidString.lowercased() }
}

/// The `/app/v1` client (docs/app-api.md). Every method throws `APIError` and nothing else, bar `CancellationError`
/// when its task is cancelled.
public final class APIClient: Sendable {
    public let credential: ServerCredential
    let session: URLSession
    public let cache: ResponseCache?
    public let thumbnailCache: ThumbnailCache?
    public let thumbnailSessionID = UUID()
    /// Each instance's last voices answer from this server (§17), from any voice route: what voice mode speaks with.
    let knownVoices: KnownVoices
    private let missingDocumentSearch = Mutex(false)
    var documentSearchUnavailable: Bool { missingDocumentSearch.withLock { $0 } }
    private static let documentSearchPath = "/app/v1/search/docs"
    #if os(iOS)
    let widgetReloadState = Mutex(WidgetReloadState())
    #endif

    public init(credential: ServerCredential, session: URLSession = .shared, cache: ResponseCache? = nil) {
        self.cache = cache
        thumbnailCache = cache == nil ? nil : try? ThumbnailCache.standard(origin: credential.baseURL)
        self.credential = credential
        self.session = session
        knownVoices = KnownVoices(server: credential.baseURL)
    }

    // MARK: Pairing (§2)

    /// Pair this device: post the pasted link to `<base>/app/v1/pair` and return what to keep. No bearer.
    public static func pair(link: PairingLink, platform: String = Platform.current,
                            session: URLSession = .shared) async throws -> ServerCredential {
        let url = link.baseURL.appending(path: "app/v1/pair")
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        request.httpBody = try encode(PairRequest(link: link.link, platform: platform), path: "/app/v1/pair")
        let (data, _) = try await perform(request, session: session, path: "/app/v1/pair")
        let paired: PairResponse = try decode(data, path: "/app/v1/pair")
        return ServerCredential(baseURL: link.baseURL, device: paired.device, secret: paired.secret,
                                name: paired.name, login: paired.login)
    }

    public func unpair() async throws -> SaidResponse {
        try await post("/app/v1/unpair", json: EmptyBody())
    }

    private struct MailboxStatus: Codable {
        let on: Bool
    }

    public func setMailboxEnabled(_ on: Bool) async throws -> Bool {
        let status: MailboxStatus = try await post("/app/v1/mailbox", json: MailboxStatus(on: on))
        return status.on
    }

    public func mailboxKey() async throws -> MailboxKey {
        try await get("/app/v1/mailbox/key")
    }

    // MARK: The chat list (§3)

    public func instances(etag: String? = nil) async throws -> Conditional<InstancesResponse> {
        try await conditionalGet("/app/v1/instances", etag: etag, caching: true)
    }

    public func heartbeat(etag: String? = nil) async throws -> Conditional<HeartbeatResponse> {
        do {
            return try await conditionalGet("/app/v1/heartbeat", etag: etag)
        } catch let error as APIError where error.status == 404 {
            return .value(HeartbeatResponse(instances: []), etag: nil)
        }
    }

    // MARK: The feed (§4)

    /// One feed request. With `since`/`live` from the feed the app holds and `wait` > 0 it is the long-poll: `304`
    /// when nothing moved in `wait` seconds. `FeedPoll` loops on it.
    public func feed(_ instance: String, cid: String? = nil, since: String? = nil, live: String? = nil,
                     wait: Int = 0, all: Bool = false, watch: Bool = true,
                     at: Date = Date()) async throws -> Conditional<Feed> {
        try await feed(instance, ref: cid.map(ChatRef.earlier) ?? .current, since: since, live: live, wait: wait,
                       all: all, watch: watch, at: at)
    }

    /// The feed of `ref`: the current chat, a thread or an earlier chat by its id (both `/chat/<n>/<cid>`), or the From
    /// feed (`/from/<n>`, §4's shape).
    public func feed(_ instance: String, ref: ChatRef, since: String? = nil, live: String? = nil,
                     wait: Int = 0, all: Bool = false, watch: Bool = true,
                     at: Date = Date()) async throws -> Conditional<Feed> {
        try await requestFeed(instance, ref: ref, since: since, live: live, wait: wait,
                              all: all, watch: watch, at: at)
    }

    func requestFeed(_ instance: String, ref: ChatRef, since: String?, live: String?, wait: Int,
                     all: Bool, watch: Bool, at: Date, prefetch: Bool = false) async throws -> Conditional<Feed> {
        var query = [URLQueryItem]()
        if let since, let live {
            query.append(URLQueryItem(name: "since", value: since))
            query.append(URLQueryItem(name: "live", value: live))
        }
        query.append(URLQueryItem(name: "wait", value: String(wait)))
        if all { query.append(URLQueryItem(name: "all", value: "1")) }
        query.append(URLQueryItem(name: "at", value: String(Int64(at.timeIntervalSince1970 * 1000))))
        query.append(URLQueryItem(name: "watch", value: watch ? "1" : "0"))
        let path = Self.feedPath(instance, ref)
        var request = makeRequest("GET", path, query: query)
        // The server holds the request up to `wait` s (§4): the timeout must outlast it.
        request.timeoutInterval = TimeInterval(wait + 30)
        if prefetch { request.allowsConstrainedNetworkAccess = false }
        let (data, response) = try await send(request, path: path)
        if response.statusCode == 304 { return .notModified }
        return .value(try Self.decode(data, path: path), etag: nil)
    }

    static func feedPath(_ instance: String, _ ref: ChatRef) -> String {
        switch ref {
        case .current: "/app/v1/chat/\(instance)"
        case .thread(let cid), .earlier(let cid): "/app/v1/chat/\(instance)/\(cid)"
        case .from: "/app/v1/from/\(instance)"
        }
    }

    public func chats(_ instance: String) async throws -> ChatsResponse {
        try await get("/app/v1/chats/\(instance)")
    }

    public func chatModels(_ instance: String) async throws -> ChatModelMenu {
        try await get("/app/v1/chat-models/\(instance)")
    }

    public func setChatModel(_ instance: String, cid: String, model: String, effort: String, once: Bool) async throws -> SaidResponse {
        struct Body: Encodable {
            let cid: String
            let model: String
            let effort: String
            let once: Bool
        }
        return try await post("/app/v1/chat/\(instance)/model",
                              json: Body(cid: cid, model: model, effort: effort, once: once))
    }

    public func reopen(_ instance: String, cid: String) async throws -> SaidResponse {
        try await post("/app/v1/chat/\(instance)/reopen", json: ["cid": cid])
    }

    // MARK: Threads (§3.1)

    /// The instance's open threads and its From feed. `404 not_found` from a server before threads.
    public func threads(_ instance: String) async throws -> ThreadsResponse {
        try await get("/app/v1/threads/\(instance)", caching: true)
    }

    /// Pin a thread to the top of the instance's threads or unpin it (§3.1); the answer is the threads, as `threads` reads.
    public func pinThread(_ instance: String, id: String, pinned: Bool) async throws -> ThreadsResponse {
        try await post("/app/v1/threads/\(instance)/pin", json: ThreadPin(id: id, pinned: pinned))
    }

    /// Move an unpinned thread right below `after` (nil: to the top of the unpinned ones) (§3.1); the answer is the
    /// threads, as `threads` reads.
    public func moveThread(_ instance: String, id: String, after: String?) async throws -> ThreadsResponse {
        try await post("/app/v1/threads/\(instance)/move", json: ThreadMove(id: id, after: after))
    }

    /// Sort by Last Update: forget the hand order of the instance's unpinned threads (§3.1); the answer is the threads.
    public func sortThreadsByUpdate(_ instance: String) async throws -> ThreadsResponse {
        try await post("/app/v1/threads/\(instance)/sort", json: [String: String]())
    }

    /// The operator's groups of the instance's threads (§3.2): each change answers the threads, as `threads` reads.
    /// `cid`: the thread the new group starts with.
    public func createGroup(_ instance: String, name: String, cid: String? = nil) async throws -> NewThreadGroupResponse {
        struct Body: Encodable { let name: String; let cid: String? }
        return try await post("/app/v1/threads/\(instance)/groups/create", json: Body(name: name, cid: cid))
    }

    public func renameGroup(_ instance: String, id: String, name: String) async throws -> ThreadsResponse {
        try await post("/app/v1/threads/\(instance)/groups/rename", json: ["id": id, "name": name])
    }

    /// Right below the group `after` (nil: first).
    public func moveGroup(_ instance: String, id: String, after: String?) async throws -> ThreadsResponse {
        try await post("/app/v1/threads/\(instance)/groups/move", json: ThreadMove(id: id, after: after))
    }

    public func deleteGroup(_ instance: String, id: String) async throws -> ThreadsResponse {
        try await post("/app/v1/threads/\(instance)/groups/delete", json: ["id": id])
    }

    /// Put a thread in a group, instead of the one it was in (nil: in none).
    public func assignThread(_ instance: String, id: String, group: String?) async throws -> ThreadsResponse {
        try await post("/app/v1/threads/\(instance)/groups/assign", json: ThreadAssignment(cid: id, groupId: group))
    }

    public func groupContext(_ instance: String, group: String) async throws -> GroupContext {
        try await get("/app/v1/threads/\(instance)/groups/\(group)/context")
    }

    public func setGroupInstructions(_ instance: String, group: String, text: String, rev: Int) async throws -> GroupContext {
        struct Body: Encodable { let text: String; let rev: Int }
        return try await post("/app/v1/threads/\(instance)/groups/\(group)/context/instructions",
                              json: Body(text: text, rev: rev))
    }

    public func addGroupSource(_ instance: String, group: String, kind: String, ref: String,
                               title: String = "") async throws -> GroupContext {
        try await post("/app/v1/threads/\(instance)/groups/\(group)/context/source",
                       json: ["kind": kind, "ref": ref, "title": title])
    }

    public func addGroupFile(_ instance: String, group: String, name: String, data: Data, type: String) async throws -> GroupContext {
        let path = "/app/v1/threads/\(instance)/groups/\(group)/context/file"
        var form = MultipartForm()
        form.addFile("file", filename: name, mimeType: type, data: data)
        var request = makeRequest("POST", path)
        request.setValue(form.contentType, forHTTPHeaderField: "Content-Type")
        request.httpBody = form.body()
        request.timeoutInterval = 300
        let (data, _) = try await send(request, path: path)
        return try Self.decode(data, path: path)
    }

    public func removeGroupSource(_ instance: String, group: String, id: String) async throws -> GroupContext {
        try await post("/app/v1/threads/\(instance)/groups/\(group)/context/source-remove", json: ["id": id])
    }

    public func addGroupDecision(_ instance: String, group: String, text: String, cid: String? = nil,
                                 about: String? = nil) async throws -> GroupContext {
        var body = ["text": text]
        body["about"] = about
        body["cid"] = cid
        return try await post("/app/v1/threads/\(instance)/groups/\(group)/context/decision", json: body)
    }

    public func editGroupDecision(_ instance: String, group: String, id: String, text: String) async throws -> GroupContext {
        try await post("/app/v1/threads/\(instance)/groups/\(group)/context/decision-edit", json: ["id": id, "text": text])
    }

    public func removeGroupDecision(_ instance: String, group: String, id: String) async throws -> GroupContext {
        try await post("/app/v1/threads/\(instance)/groups/\(group)/context/decision-remove", json: ["id": id])
    }

    public func addGroupPerson(_ instance: String, group: String, name: String, note: String = "",
                               cid: String? = nil) async throws -> GroupContext {
        var body = ["name": name, "note": note]
        body["cid"] = cid
        return try await post("/app/v1/threads/\(instance)/groups/\(group)/context/person", json: body)
    }

    public func editGroupPerson(_ instance: String, group: String, id: String, name: String,
                                note: String = "") async throws -> GroupContext {
        try await post("/app/v1/threads/\(instance)/groups/\(group)/context/person-edit", json: ["id": id, "name": name, "note": note])
    }

    public func removeGroupPerson(_ instance: String, group: String, id: String) async throws -> GroupContext {
        try await post("/app/v1/threads/\(instance)/groups/\(group)/context/person-remove", json: ["id": id])
    }

    public func addGroupQuestion(_ instance: String, group: String, text: String, cid: String? = nil) async throws -> GroupContext {
        var body = ["text": text]
        body["cid"] = cid
        return try await post("/app/v1/threads/\(instance)/groups/\(group)/context/question", json: body)
    }

    public func editGroupQuestion(_ instance: String, group: String, id: String, text: String) async throws -> GroupContext {
        try await post("/app/v1/threads/\(instance)/groups/\(group)/context/question-edit", json: ["id": id, "text": text])
    }

    public func removeGroupQuestion(_ instance: String, group: String, id: String) async throws -> GroupContext {
        try await post("/app/v1/threads/\(instance)/groups/\(group)/context/question-remove", json: ["id": id])
    }

    public func removeGroupReplaced(_ instance: String, group: String, id: String) async throws -> GroupContext {
        try await post("/app/v1/threads/\(instance)/groups/\(group)/context/replaced-remove", json: ["id": id])
    }

    public func acceptGroupProposal(_ instance: String, group: String, id: String, text: String? = nil,
                                    name: String? = nil) async throws -> GroupContext {
        var body = ["id": id]
        body["text"] = text
        body["name"] = name
        return try await post("/app/v1/threads/\(instance)/groups/\(group)/context/proposal-accept", json: body)
    }

    public func dismissGroupProposal(_ instance: String, group: String, id: String) async throws -> GroupContext {
        try await post("/app/v1/threads/\(instance)/groups/\(group)/context/proposal-dismiss", json: ["id": id])
    }

    public func moveInstance(_ name: String, after: String?) async throws -> OrderMoveResponse {
        try await post("/app/v1/instances/move", json: InstanceMove(name: name, after: after))
    }

    public func notes(_ instance: String) async throws -> PendingNotesResponse {
        try await get("/app/v1/notes/\(instance)")
    }

    /// A new open thread (§7.7), optionally starting from a feed message, or in one of the operator's groups.
    public func newThread(_ instance: String, title: String? = nil, fork: ThreadFork? = nil,
                          group: String? = nil) async throws -> NewThreadResponse {
        struct Body: Encodable {
            let title: String?
            let fork: ThreadFork?
            let group: String?
            enum CodingKeys: String, CodingKey { case title, fork, group = "group_id" }
        }
        return try await post("/app/v1/chat/\(instance)/new", json: Body(title: title, fork: fork, group: group))
    }

    /// Rename an open thread (§7.8).
    public func rename(_ instance: String, cid: String, title: String) async throws -> SaidResponse {
        try await post("/app/v1/chat/\(instance)/rename", json: ["cid": cid, "title": title])
    }

    // MARK: Sending and actions (§6, §7)

    public func setCardClosed(_ instance: String, cid: String, id: String, closed: Bool) async throws -> PinnedCard {
        try await updateCard(instance, cid: cid, id: id, op: closed ? "close" : "reopen")
    }

    public func makeCardArtifact(_ instance: String, cid: String, id: String) async throws -> PinnedCard {
        try await updateCard(instance, cid: cid, id: id, op: "artifact")
    }

    private func updateCard(_ instance: String, cid: String, id: String, op: String) async throws -> PinnedCard {
        struct Response: Decodable { let card: PinnedCard }
        let response: Response = try await post("/app/v1/chat/\(instance)/card",
                                                json: ["cid": cid, "id": id, "op": op])
        return response.card
    }

    /// Answer a structured question. Refusals retain their status, code, message and existing answer.
    public func answer(_ instance: String, _ body: ChoiceAnswerRequest) async throws -> ChoiceAnswerResponse {
        var body = body
        if body.surface == nil { body.surface = .device }
        return try await post("/app/v1/chat/\(instance)/answer", json: body)
    }

    public func refreshMailDraft(_ instance: String, file: String) async throws -> MailDraft {
        struct Response: Decodable { let mailDraft: MailDraft }
        let response: Response = try await post("/app/v1/chat/\(instance)/mail-draft", json: ["file": file])
        return response.mailDraft
    }

    public func mailPreview(_ instance: String, url: URL, brief: Bool = false) async throws -> MailPreview {
        struct Body: Encodable { let url: String; let brief: Bool }
        struct Response: Decodable { let mailPreview: MailPreview }
        let path = "/app/v1/chat/\(instance)/mail-preview"
        var request = makeRequest("POST", path)
        request.cachePolicy = .reloadIgnoringLocalCacheData
        request.setValue("no-store", forHTTPHeaderField: "Cache-Control")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try Self.encode(Body(url: url.absoluteString, brief: brief), path: path)
        let (data, _) = try await send(request, path: path)
        let response: Response = try Self.decode(data, path: path)
        return response.mailPreview
    }

    /// Send a message (multipart, §6). The same `mid` again answers as the first send did, never sending twice.
    public func send(_ instance: String, _ message: OutgoingMessage) async throws -> SendResponse {
        try await send(instance, message, mailboxKeyID: nil)
    }

    func send(_ instance: String, _ message: OutgoingMessage, mailboxKeyID: String?) async throws -> SendResponse {
        let path = "/app/v1/chat/\(instance)/send"
        var form = MultipartForm()
        form.addField("text", message.text)
        form.addField("mid", message.mid)
        form.addField("mode", message.mode.rawValue)
        if let mailboxKeyID { form.addField("mailbox_key_id", mailboxKeyID) }
        if !message.quotes.isEmpty {
            let quotes = try Self.encode(message.quotes, path: path)
            form.addField("quotes", String(decoding: quotes, as: UTF8.self))
        }
        struct Code: Encodable {
            let j: Int
            let type: String
            let value: String
            let cut: Bool?
        }
        let codes = message.files.enumerated().flatMap { j, file in
            (file.photoCodes ?? []).map { Code(j: j, type: $0.type, value: $0.value, cut: $0.cut) }
        }.prefix(32)
        if !codes.isEmpty {
            form.addField("codes", String(decoding: try Self.encode(Array(codes), path: path), as: UTF8.self))
        }
        if let looking = message.looking {
            // The chat form accepts only the slide ID and selection. A stored feed context may include a title.
            let context = try Self.encode(
                DeckLooking(slug: looking.slug, slide: looking.slide, selected: looking.selected), path: path
            )
            form.addField("looking", String(decoding: context, as: UTF8.self))
        }
        if let target = message.inReplyTo { form.addField("in_reply_to", target) }
        if let retryOf = message.retryOf { form.addField("retry_of", String(retryOf)) }
        if message.voice {
            form.addField("voice", "1")
            if let manner = message.manner {
                form.addField("manner", String(decoding: try Self.encode(manner, path: path), as: UTF8.self))
            }
        }
        if let cid = message.sentCid { form.addField("cid", cid) }
        let surface = try Self.encode(message.surface ?? .device, path: path)
        form.addField("surface", String(decoding: surface, as: UTF8.self))
        let bodyURL = FileManager.default.temporaryDirectory.appending(path: "shaft-upload-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: bodyURL) }
        do {
            try form.writeBody(files: message.files, to: bodyURL)
        } catch {
            guard let error = APIError.from(error) else { throw CancellationError() }
            throw error
        }
        var request = makeRequest("POST", path)
        request.setValue(form.contentType, forHTTPHeaderField: "Content-Type")
        request.timeoutInterval = 300
        let (data, _) = try await send(request, path: path, upload: bodyURL)
        let answer: SendResponse = try Self.decode(data, path: path)
        UXLog.shared.acceptedSend(message.mid, server: credential.baseURL)
        return answer
    }

    /// Cancel a queued message; `cid` the thread it is queued in (without it, the server's most recently active one).
    public func unqueue(_ instance: String, mid: String, cid: String? = nil) async throws -> SaidResponse {
        var body = ["mid": mid]
        if let cid { body["cid"] = cid }
        return try await post("/app/v1/chat/\(instance)/unqueue", json: body)
    }

    public func requeue(_ instance: String, mid: String, text: String, cid: String? = nil) async throws -> SaidResponse {
        var body = ["mid": mid, "text": text]
        if let cid { body["cid"] = cid }
        return try await post("/app/v1/chat/\(instance)/requeue", json: body)
    }

    /// Cancel a next-cycle note by its message id, or its file on older notes.
    public func uncycle(_ instance: String, mid: String? = nil, file: String? = nil) async throws -> SaidResponse {
        var body: [String: String] = [:]
        if let mid { body["mid"] = mid }
        else if let file { body["file"] = file }
        return try await post("/app/v1/chat/\(instance)/uncycle", json: body)
    }

    public func recycle(_ instance: String, mid: String?, file: String, text: String) async throws -> SaidResponse {
        var body = ["text": text]
        if let mid { body["mid"] = mid }
        else { body["file"] = file }
        return try await post("/app/v1/chat/\(instance)/recycle", json: body)
    }

    public func stop(_ instance: String, cid: String) async throws -> SaidResponse {
        try await post("/app/v1/chat/\(instance)/stop", json: ["cid": cid])
    }

    /// Voice mode opened: the server readies the conversation, so your first words do not wait for it (§6.1).
    /// `text`: you are speaking, and this is what was heard so far (§6.2).
    public func warmVoice(_ instance: String, cid: String?, text: String? = nil) async throws {
        struct Body: Encodable { let cid, text: String? }
        struct Answer: Decodable { let warming: Bool }
        let _: Answer = try await post("/app/v1/chat/\(instance)/voice/warm",
                                       json: Body(cid: cid, text: text.map { String($0.suffix(4000)) }))
    }

    /// Voice mode closed: the instance's cycles, which waited while you talked with it, go on (§6.2).
    public func voiceOver(_ instance: String, cid: String?) async throws {
        struct Body: Encodable { let cid: String?; let over = true }
        struct Answer: Decodable { let warming: Bool }
        let _: Answer = try await post("/app/v1/chat/\(instance)/voice/warm", json: Body(cid: cid))
    }

    public struct VoiceResult: Decodable, Sendable, Equatable {
        public let file, text: String
    }

    /// What the instance's cycles sent into this conversation since `session` began and nobody has said or read yet (§6.7).
    /// It also tells the server that Talk is open here, so that it notifies none of it meanwhile. `said`: those said aloud.
    /// `over`: Talk closed, and what was not said is notified.
    public func voiceResults(_ instance: String, cid: String?, session: String, said: [String],
                             over: Bool = false) async throws -> [VoiceResult] {
        struct Body: Encodable { let cid: String?; let session: String; let said: [String]; let over: Bool }
        struct Answer: Decodable { let results: [VoiceResult] }
        let answer: Answer = try await post("/app/v1/chat/\(instance)/voice/results",
                                            json: Body(cid: cid, session: session, said: said, over: over),
                                            timeout: 8)     // well under the 20 s the server waits for the next
        return answer.results
    }

    /// How long you waited for a spoken turn's answer, kept with it on the server (§6.4).
    public func voiceHeard(_ instance: String, cid: String, mid: String, turnEnd: TimeInterval,
                           total: TimeInterval, marks: [String: TimeInterval] = [:]) async throws {
        struct Body: Encodable { let cid, mid: String; let turn_end_s, total_s: Double; let marks: [String: Double]? }
        struct Answer: Decodable { let kept: Bool }
        let _: Answer = try await post("/app/v1/chat/\(instance)/voice/heard",
                                       json: Body(cid: cid, mid: mid, turn_end_s: max(0, turnEnd), total_s: max(0, total),
                                                  marks: marks.isEmpty ? nil : marks.mapValues { min(max(0, $0), 3600) }))
    }

    /// How much of a reply said aloud was heard when it was cut (§6.5).
    public func voicePosition(_ instance: String, cid: String, _ heard: HeardReply) async throws {
        struct Body: Encodable { let cid, reply, before, heard, cut, cut_heard, why: String }
        struct Answer: Decodable { let kept: Bool }
        let _: Answer = try await post("/app/v1/chat/\(instance)/voice/position",
                                       json: Body(cid: cid, reply: heard.reply, before: heard.before, heard: heard.heard,
                                                  cut: heard.cut, cut_heard: heard.cutHeard, why: heard.why.rawValue))
    }

    /// What the microphone heard while the instance spoke, and how its audio was (§6.6).
    public func voiceLog(_ instance: String, cid: String, rows: [VoiceLogRow]) async throws {
        struct Body: Encodable { let cid: String; let rows: [VoiceLogRow] }
        struct Answer: Decodable { let kept: Int }
        let _: Answer = try await post("/app/v1/chat/\(instance)/voice/log", json: Body(cid: cid, rows: rows))
    }

    /// Refine a dictated 16 kHz mono 16-bit WAV clip on the server Mac (§28).
    /// Throws `APIError` (422/503 refusals mean the caller keeps the on-device text).
    public func transcribe(clip: Data, language: VoiceLanguage, instance: String? = nil) async throws -> String {
        let path = "/app/v1/transcribe"
        var form = MultipartForm()
        form.addField("language", language.rawValue)
        if let instance, !instance.isEmpty { form.addField("instance", instance) }
        form.addFile("audio", filename: "clip.wav", mimeType: "audio/wav", data: clip)
        var request = makeRequest("POST", path)
        request.setValue(form.contentType, forHTTPHeaderField: "Content-Type")
        request.httpBody = form.body()
        let budget = DictationRefinementBudget.timeout(
            floor: .seconds(20), audioSeconds: DictationRefinementBudget.audioSeconds(in: clip)
        )
        request.timeoutInterval = (budget + .seconds(5)) / .seconds(1)
        let (data, _) = try await send(request, path: path)
        struct Response: Decodable { let text: String }
        let answer: Response = try Self.decode(data, path: path)
        return answer.text
    }

    /// Ask the server Mac to load the speech model in the background when dictation starts (§28). Ignores errors.
    public func warmTranscription() async {
        let path = "/app/v1/transcribe/warm"
        _ = try? await send(makeRequest("POST", path), path: path)
    }

    /// `ifEmpty`: close it only while nothing is in it (`409 not_empty` otherwise), for a close that did not ask first.
    public func end(_ instance: String, cid: String, ifEmpty: Bool = false) async throws -> SaidResponse {
        struct Body: Encodable {
            let cid: String
            let if_empty: Bool?
        }
        return try await post("/app/v1/chat/\(instance)/end", json: Body(cid: cid, if_empty: ifEmpty ? true : nil))
    }

    public func clear(_ instance: String, cid: String) async throws -> SaidResponse {
        try await post("/app/v1/chat/\(instance)/clear", json: ["cid": cid])
    }

    public func react(instance: String, cid: String? = nil, k: Int? = nil, file: String? = nil,
                      emoji: String) async throws -> [Reaction] {
        struct Body: Encodable {
            let cid: String?
            let k: Int?
            let file: String?
            let emoji: String
        }
        struct Response: Decodable {
            let reactions: [Reaction]
        }
        let path = "/app/v1/chat/\(instance)/react"
        guard (file != nil && cid == nil && k == nil) || (file == nil && cid != nil && k != nil) else {
            throw APIError.decoding(path: path, message: "A reaction needs a file or a chat ID and turn number.")
        }
        let response: Response = try await post(path, json: Body(cid: cid, k: k, file: file, emoji: emoji))
        return response.reactions
    }

    public func postReceipts(_ instance: String, events: [ReceiptEvent]) async throws {
        struct Event: Encodable {
            let file: String?
            let cid: String?
            let k: Int?
            let state: ReceiptState
            let at: String
            let source: ReceiptEvent.Source?

            init(_ event: ReceiptEvent, at: String) {
                switch event.target {
                case .message(let file):
                    self.file = file
                    cid = nil
                    k = nil
                case .chat(let cid, let k):
                    file = nil
                    self.cid = cid
                    self.k = k
                }
                state = event.state
                self.at = at
                source = event.source
            }
        }
        struct Response: Decodable {
            let ok: Bool
            let recorded: Int
        }
        let path = "/app/v1/receipts/\(instance)"
        let clock = ISO8601DateFormatter()
        clock.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        let payload = events.map { Event($0, at: clock.string(from: $0.at)) }
        let answer: Response = try await post(path, json: ["events": payload], timeout: 15)
        guard answer.ok else { throw APIError.decoding(path: path, message: "Receipts were not accepted.") }
    }

    func deliverReceipts(_ instance: String, events: [ReceiptEvent]) async -> ReceiptQueue.Disposition {
        do {
            try await postReceipts(instance, events: events)
            return .remove
        } catch {
            // Refused, or a server without receipts (404): the same events would be refused again. Not so once the
            // device is paired again (401, 403) or the server has time (408, 429).
            if let status = (error as? APIError)?.status, (400..<500).contains(status),
               ![401, 403, 408, 429].contains(status) { return .remove }
            return .retry
        }
    }

    /// Mark the chat seen up to `version` (§7.5). `409 stale_version` means the feed moved since it was drawn. `cid`:
    /// the thread shown, or `"from"`; nil for the shown chat (a server before threads).
    public func seen(_ instance: String, version: String, cid: String? = nil) async throws -> SeenResponse {
        var body = ["version": version]
        if let cid { body["cid"] = cid }
        return try await post("/app/v1/chat/\(instance)/seen", json: body)
    }

    /// The chat left the screen (§7.6). `cid` as `seen`'s.
    public func away(_ instance: String, at: Date = Date(), cid: String? = nil) async throws -> OkResponse {
        try await post("/app/v1/chat/\(instance)/away", json: AwayBody(at: Int64(at.timeIntervalSince1970 * 1000), cid: cid))
    }

    private struct AwayBody: Encodable {
        var at: Int64
        /// Left out when nil: a server before threads reads the body as `{"at"}`.
        var cid: String?
    }

    // MARK: Files (§8)

    /// Ask for a chat attachment preview while keeping the URL's other query items.
    public static func attachmentPreviewURL(_ relativeURL: String, pixels: Int) -> String {
        guard var url = URLComponents(string: relativeURL) else { return relativeURL }
        var items = url.percentEncodedQueryItems ?? []
        items.removeAll { $0.name.removingPercentEncoding == "preview" }
        items.append(URLQueryItem(name: "preview", value: String(pixels)))
        url.percentEncodedQueryItems = items
        return url.string ?? relativeURL
    }

    /// A file by its server-relative URL, as an attachment's `url` gives it (`/app/v1/file/…`).
    public func download(_ relativeURL: String) async throws -> DownloadedFile {
        let request = try attachmentRequest(relativeURL)
        let (data, response) = try await send(request, path: request.url!.path)
        return DownloadedFile(data: data, filename: Self.filename(response), mimeType: response.mimeType)
    }

    /// Downloads an attachment to a new file without buffering it in memory.
    public func download(_ relativeURL: String, to destination: URL, timeout: TimeInterval? = nil) async throws {
        var request = try attachmentRequest(relativeURL)
        if let timeout { request.timeoutInterval = timeout }
        let delegate = OriginRedirectDelegate(origin: request.url!)
        let (file, response) = try await Self.measuredRequest(request, bytes: { (file: URL) in
            (try? file.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0
        }) {
            try await session.download(for: request, delegate: delegate)
        }
        defer { try? FileManager.default.removeItem(at: file) }
        try Task.checkCancellation()
        if delegate.refusedRedirect {
            throw APIError.decoding(path: relativeURL, message: "Attachment URL is outside the paired server origin.")
        }
        guard let http = response as? HTTPURLResponse else {
            throw APIError.decoding(path: request.url!.path, message: "not an HTTP response")
        }
        guard (200..<300).contains(http.statusCode) else {
            let handle = try FileHandle(forReadingFrom: file)
            defer { try? handle.close() }
            throw Self.responseError(try handle.read(upToCount: 64 * 1024) ?? Data(), status: http.statusCode)
        }
        try FileManager.default.moveItem(at: file, to: destination)
    }

    private func attachmentRequest(_ relativeURL: String) throws -> URLRequest {
        guard let url = URL(string: relativeURL, relativeTo: credential.baseURL)?.absoluteURL else {
            throw APIError.decoding(path: relativeURL, message: "not a URL")
        }
        guard LocalFiles.serverOrigin(url) == LocalFiles.serverOrigin(credential.baseURL) else {
            throw APIError.decoding(path: relativeURL, message: "Attachment URL is outside the paired server origin.")
        }
        var request = URLRequest(url: url)
        request.setValue(credential.bearer, forHTTPHeaderField: "Authorization")
        request.timeoutInterval = 300
        return request
    }

    public func instanceFile(_ instance: String, path: String) async throws -> DownloadedFile {
        let route = "/app/v1/file/instance/\(instance)"
        var request = makeRequest("GET", route, query: [URLQueryItem(name: "path", value: path)])
        request.cachePolicy = .reloadIgnoringLocalCacheData
        request.timeoutInterval = 300
        let (data, response) = try await send(request, path: route)
        return DownloadedFile(data: data, filename: Self.filename(response), mimeType: response.mimeType)
    }

    // MARK: Feedback (§9)

    public func feedback(_ instance: String, _ body: FeedbackRequest) async throws -> FeedbackResponse {
        try await post("/app/v1/feedback/\(instance)", json: body)
    }

    // MARK: Artifacts

    public func artifacts(_ instance: String) async throws -> ArtifactsList {
        try await get("/app/v1/artifacts/\(instance)", caching: true)
    }

    public func deleteArtifact(_ instance: String, slug: String) async throws -> ArtifactDeletion {
        try await post("/app/v1/artifacts/\(instance)/delete", json: ["slug": slug])
    }

    public func renameArtifact(_ instance: String, slug: String, title: String) async throws -> ArtifactRename {
        try await post("/app/v1/artifacts/\(instance)/rename", json: ["slug": slug, "title": title])
    }

    /// Pin an artifact to the sidebar, or unpin it (§10.9): one list for every device.
    public func setPin(_ instance: String, slug: String, pinned: Bool) async throws -> PinsResponse {
        try await post("/app/v1/artifacts/\(instance)/pin", json: PinRequest(slug: slug, pinned: pinned))
    }

    /// Pin a document to the sidebar, or unpin it (§10.5.2): the same list as the artifacts'.
    public func setDocPin(_ instance: String, path: String, pinned: Bool) async throws -> PinsResponse {
        try await post("/app/v1/docs/\(instance)/pin", json: DocPinRequest(path: path, pinned: pinned))
    }

    /// Mark an artifact read at `version`, operator-wide. `seen: false` means `version` is no longer current.
    public func markArtifactSeen(_ instance: String, slug: String, version: String) async throws -> PageSeenResponse {
        struct Body: Encodable { let slug: String; let version: String }
        return try await post("/app/v1/artifacts/\(instance)/seen", json: Body(slug: slug, version: version))
    }

    public func artifactPage(_ instance: String, slug: String) async throws -> ArtifactPage {
        try await get("/app/v1/artifacts/\(instance)/page", query: [URLQueryItem(name: "slug", value: slug)])
    }

    public func artifactPlaces(_ instance: String, slug: String, version: String, text: String,
                               marks: [PageMark]) async throws -> ArtifactPlaces {
        struct Body: Encodable {
            let slug: String
            let version: String
            let text: String
            let marks: [PageMark]
        }
        return try await post("/app/v1/artifacts/\(instance)/places",
                              json: Body(slug: slug, version: version, text: text, marks: marks))
    }

    public func openWord(_ instance: String, attachment: String) async throws -> WordArtifact {
        try await post("/app/v1/artifacts/\(instance)/word", json: ["attachment": attachment])
    }

    public func downloadWord(_ instance: String, slug: String, comments: Bool) async throws
        -> (file: DownloadedFile, unplaced: Int) {
        let route = "/app/v1/artifacts/\(instance)/word"
        var query = [URLQueryItem(name: "slug", value: slug)]
        if comments { query.append(URLQueryItem(name: "comments", value: "1")) }
        let request = makeRequest("GET", route, query: query)
        let (data, response) = try await send(request, path: route)
        let file = DownloadedFile(data: data, filename: Self.filename(response), mimeType: response.mimeType)
        let unplaced = Int(response.value(forHTTPHeaderField: "X-Shaft-Unplaced") ?? "") ?? 0
        return (file, unplaced)
    }

    public func artifactState(_ instance: String, slug: String) async throws -> ArtifactState {
        try await get("/app/v1/artifacts/\(instance)/state", query: [URLQueryItem(name: "slug", value: slug)])
    }

    public func setArtifactState(_ instance: String, slug: String, op: String, key: String, json: String?) async throws -> ArtifactState {
        struct Body: Encodable { let slug: String; let op: String; let key: String; let json: String? }
        return try await post("/app/v1/artifacts/\(instance)/state", json: Body(slug: slug, op: op, key: key, json: json))
    }

    public func sendPageMessage(_ instance: String, slug: String, version: String, rev: String,
                                text: String, edited: Bool, mid: String) async throws -> PageMessageResponse {
        struct Body: Encodable {
            let slug: String
            let version: String
            let rev: String
            let text: String
            let edited: Bool
            let mid: String
            let surface: MessageSurface
        }
        return try await post("/app/v1/artifacts/\(instance)/message",
                              json: Body(slug: slug, version: version, rev: rev, text: text,
                                         edited: edited, mid: mid, surface: .device))
    }

    public func deck(_ instance: String, slug: String) async throws -> DeckState {
        try await get("/app/v1/artifacts/\(instance)/deck", query: [URLQueryItem(name: "slug", value: slug)])
    }

    public func deckImage(_ instance: String, slug: String, path: String) async throws -> DeckImage {
        try await get("/app/v1/artifacts/\(instance)/deck/image", query: [
            URLQueryItem(name: "slug", value: slug), URLQueryItem(name: "path", value: path)
        ])
    }

    public func editDeck(_ instance: String, slug: String, edit: DeckEdit) async throws -> DeckState {
        struct Body: Encodable {
            let slug: String
            let edit: DeckEdit
            enum Key: String, CodingKey { case slug }

            func encode(to encoder: any Encoder) throws {
                try edit.encode(to: encoder)
                var fields = encoder.container(keyedBy: Key.self)
                try fields.encode(slug, forKey: .slug)
            }
        }
        return try await post("/app/v1/artifacts/\(instance)/deck", json: Body(slug: slug, edit: edit))
    }

    public func deckVersions(_ instance: String, slug: String) async throws -> [DeckVersion] {
        struct Response: Decodable { let versions: [DeckVersion] }
        let response: Response = try await get("/app/v1/artifacts/\(instance)/deck/versions",
                                               query: [URLQueryItem(name: "slug", value: slug)])
        return response.versions
    }

    public func deckVersion(_ instance: String, slug: String, version: String) async throws -> DeckState {
        try await get("/app/v1/artifacts/\(instance)/deck/version",
                      query: [URLQueryItem(name: "slug", value: slug), URLQueryItem(name: "version", value: version)])
    }

    public func restoreDeck(_ instance: String, slug: String, version: String, slide: String?) async throws -> DeckState {
        try await restoreDeck(instance, slug: slug, version: version, slide: slide, live: nil)
    }

    public func restoreDeck(_ instance: String, slug: String, version: String, slide: String?,
                            live: String?) async throws -> DeckState {
        var body = ["slug": slug, "version": version]
        body["slide"] = slide
        body["live"] = live
        return try await post("/app/v1/artifacts/\(instance)/deck/restore", json: body)
    }

    public func deckGoogleAccounts(_ instance: String) async throws -> [DeckGoogleAccount] {
        struct Response: Decodable { let accounts: [DeckGoogleAccount] }
        let response: Response = try await get("/app/v1/artifacts/\(instance)/deck/google")
        return response.accounts
    }

    public func exportDeckToGoogle(_ instance: String, slug: String, account: String, title: String,
                                   data: Data) async throws -> URL {
        struct Body: Encodable { let slug: String; let account: String; let title: String; let data: Data }
        struct Response: Decodable { let url: URL }
        let path = "/app/v1/artifacts/\(instance)/deck/google"
        let body = try Self.encode(Body(slug: slug, account: account, title: title, data: data), path: path)
        let file = FileManager.default.temporaryDirectory.appending(path: "shaft-pptx-\(UUID())")
        defer { try? FileManager.default.removeItem(at: file) }
        try body.write(to: file)
        var request = makeRequest("POST", path)
        request.timeoutInterval = 300
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        let (reply, _) = try await send(request, path: path, upload: file)
        let response: Response = try Self.decode(reply, path: path)
        return response.url
    }

    // MARK: Documents and comments (§10)

    public func searchDocs(_ query: String, instance: String? = nil) async throws -> DocumentSearchResponse {
        let path = Self.documentSearchPath
        guard !documentSearchUnavailable else { throw APIError.http(status: 404, body: "") }
        var request = makeRequest("GET", path, query: [URLQueryItem(name: "q", value: query)]
                                  + (instance.map { [URLQueryItem(name: "instance", value: $0)] } ?? [])
                                  + [URLQueryItem(name: "archive", value: "1")])
        request.cachePolicy = .reloadIgnoringLocalCacheData
        request.setValue("no-store", forHTTPHeaderField: "Cache-Control")
        do {
            let (data, _) = try await send(request, path: path)
            return try Self.decode(data, path: path)
        } catch let error as APIError where error.status == 404 && error.code != "no_instance" {
            missingDocumentSearch.withLock { $0 = true }
            throw error
        }
    }

    public func docs(_ instance: String, cid: String? = nil) async throws -> DocsList {
        try await get("/app/v1/docs/\(instance)", query: cid.map { [URLQueryItem(name: "cid", value: $0)] } ?? [], caching: true)
    }

    public func doc(_ instance: String, path: String, cid: String? = nil) async throws -> DocumentDetail {
        var query = [URLQueryItem(name: "path", value: path)]
        if let cid { query.append(URLQueryItem(name: "cid", value: cid)) }
        return try await get("/app/v1/docs/\(instance)/doc", query: query)
    }

    public func renameDoc(_ instance: String, path: String, title: String) async throws -> DocumentRename {
        try await post("/app/v1/docs/\(instance)/rename", json: ["path": path, "title": title])
    }

    public func rawDoc(_ instance: String, path: String) async throws -> DownloadedFile {
        let route = "/app/v1/docs/\(instance)/raw"
        let request = makeRequest("GET", route, query: [URLQueryItem(name: "path", value: path)])
        let (data, response) = try await send(request, path: route)
        return DownloadedFile(data: data, filename: Self.filename(response), mimeType: response.mimeType)
    }

    /// A document as a Word file, converted by the server (§10.3): headings, lists, tables and links as Word's own.
    public func wordDoc(_ instance: String, path: String) async throws -> DownloadedFile {
        let route = "/app/v1/docs/\(instance)/word"
        let request = makeRequest("GET", route, query: [URLQueryItem(name: "path", value: path)])
        let (data, response) = try await send(request, path: route)
        return DownloadedFile(data: data, filename: Self.filename(response), mimeType: response.mimeType)
    }

    /// The operator's Google accounts a document can be exported to, and why one cannot (as a deck's).
    public func docGoogleAccounts(_ instance: String) async throws -> [DeckGoogleAccount] {
        struct Response: Decodable { let accounts: [DeckGoogleAccount] }
        let response: Response = try await get("/app/v1/docs/\(instance)/google")
        return response.accounts
    }

    /// A document made a new Google Doc in `account`'s Drive; its address.
    public func exportDocToGoogle(_ instance: String, path: String, account: String) async throws -> URL {
        struct Response: Decodable { let url: URL }
        let response: Response = try await post("/app/v1/docs/\(instance)/google",
                                                json: ["path": path, "account": account], timeout: 180)
        return response.url
    }

    /// Save (or, with `sha` `"none"`, create) a document. `409 stale` carries the current `sha` and `diff`.
    public func saveDoc(_ instance: String, path: String, text: String, sha: String,
                        dir: String? = nil) async throws -> DocSaveResponse {
        try await saveDoc(instance, path: path, text: text, sha: sha, dir: dir, cid: nil)
    }

    public func saveDoc(_ instance: String, path: String, text: String, sha: String,
                        dir: String? = nil, cid: String?) async throws -> DocSaveResponse {
        var body = ["path": path, "text": text, "sha": sha]
        body["dir"] = dir
        body["cid"] = cid
        return try await post("/app/v1/docs/\(instance)/save", json: body)
    }

    /// Autosave (§10.4 with `base`): `text` is merged into what the document holds now, `base` being the version the
    /// operator's text was made from; never refused for being stale. `id`: the same when the same save is sent again, so
    /// that one whose answer was lost is not merged twice.
    public func autosaveDoc(_ instance: String, path: String, text: String, base: String, id: String,
                            cid: String?) async throws -> DocAutosaveResponse {
        var body = ["path": path, "text": text, "base": base, "save_id": id]
        body["cid"] = cid
        return try await post("/app/v1/docs/\(instance)/save", json: body)
    }

    public func docVersions(_ instance: String, path: String) async throws -> DocumentVersions {
        try await get("/app/v1/docs/\(instance)/versions", query: [URLQueryItem(name: "path", value: path)])
    }

    public func docVersion(_ instance: String, path: String, id: Int) async throws -> DocumentVersionDetail {
        try await get("/app/v1/docs/\(instance)/version",
                      query: [URLQueryItem(name: "path", value: path), URLQueryItem(name: "id", value: String(id))])
    }

    public func restoreDoc(_ instance: String, path: String, id: Int, sha: String,
                           cid: String? = nil) async throws -> DocSaveResponse {
        struct Body: Encodable {
            let path: String
            let id: Int
            let sha: String
            let cid: String?
        }
        return try await post("/app/v1/docs/\(instance)/restore", json: Body(path: path, id: id, sha: sha, cid: cid))
    }

    public func decideSuggestions(_ instance: String, doc: String, items: [SuggestionItem], action: SuggestionAction,
                                  cid: String? = nil) async throws -> SuggestionResponse {
        struct Body: Encodable {
            let doc: String
            let items: [SuggestionItem]
            let action: SuggestionAction
            let cid: String?
        }
        return try await post("/app/v1/docs/\(instance)/suggestion",
                              json: Body(doc: doc, items: items, action: action, cid: cid))
    }

    /// Ignore the "lines you saved were dropped" notice on a document: the chat forgets the save it compared against.
    public func ignoreOverwritten(_ instance: String, path: String, cid: String? = nil) async throws -> SaidResponse {
        struct Body: Encodable { let path: String; let cid: String? }
        return try await post("/app/v1/docs/\(instance)/overwritten", json: Body(path: path, cid: cid))
    }

    /// Edits the operator suggests on a document (its Suggest mode): one thread each, decided by the instance.
    public func suggestDoc(_ instance: String, path: String, sha: String, edits: [DocumentsStore.SuggestedEdit],
                           cid: String? = nil) async throws -> SuggestResponse {
        struct Body: Encodable {
            let path: String
            let sha: String
            let suggestions: [DocumentsStore.SuggestedEdit]
            let cid: String?
        }
        return try await post("/app/v1/docs/\(instance)/suggest",
                              json: Body(path: path, sha: sha, suggestions: edits, cid: cid))
    }

    public func deleteDoc(_ instance: String, path: String, sha: String) async throws -> SaidResponse {
        try await post("/app/v1/docs/\(instance)/delete", json: ["path": path, "sha": sha])
    }

    public func setDocFavorite(_ instance: String, path: String, favorite: Bool) async throws -> DocFavoriteResponse {
        struct Body: Encodable { let path: String; let favorite: Bool }
        return try await post("/app/v1/docs/\(instance)/favorite", json: Body(path: path, favorite: favorite))
    }

    /// Mark a document read at `sha`, operator-wide. `seen: false` means `sha` is no longer current.
    public func markDocSeen(_ instance: String, path: String, sha: String) async throws -> PageSeenResponse {
        struct Body: Encodable { let path: String; let sha: String }
        return try await post("/app/v1/docs/\(instance)/seen", json: Body(path: path, sha: sha))
    }

    /// A new thread on `doc` (`anchor` nil: the whole document). `send`: `""` keeps it unsent, `"now"`, `"cycle"`.
    public func comment(_ instance: String, pid: String = APIClient.newPid(), doc: String, anchor: CommentAnchor?,
                        sha: String, text: String, send: String, cid: String? = nil) async throws -> CommentResponse {
        try await post("/app/v1/docs/\(instance)/comment",
                       json: NewThreadBody(pid: pid, doc: doc, anchor: anchor, sha: sha, text: text, send: send,
                                           cid: cid, surface: .device))
    }

    public func reply(_ instance: String, pid: String = APIClient.newPid(), thread: String, text: String,
                      send: String, cid: String? = nil) async throws -> CommentResponse {
        struct Body: Encodable {
            let pid: String
            let thread: String
            let text: String
            let send: String
            let cid: String?
            let surface: MessageSurface
        }
        return try await post("/app/v1/docs/\(instance)/comment",
                              json: Body(pid: pid, thread: thread, text: text, send: send, cid: cid, surface: .device))
    }

    public func editComment(_ instance: String, pid: String, text: String) async throws -> CommentResponse {
        try await post("/app/v1/docs/\(instance)/comment/edit", json: ["pid": pid, "text": text])
    }

    public func deleteComment(_ instance: String, pid: String) async throws -> CommentResponse {
        try await post("/app/v1/docs/\(instance)/comment/delete", json: ["pid": pid])
    }

    /// Send a stored post: `when` `"now"` (a chat message) or `"cycle"` (its inbox).
    public func sendComment(_ instance: String, pid: String, when: String, cid: String? = nil) async throws -> CommentResponse {
        struct Body: Encodable {
            let pid: String
            let when: String
            let cid: String?
            let surface: MessageSurface
        }
        return try await post("/app/v1/docs/\(instance)/comment/send",
                              json: Body(pid: pid, when: when, cid: cid, surface: .device))
    }

    /// `state` `"resolved"` or `"open"`.
    public func setThreadState(_ instance: String, thread: String, state: String) async throws -> CommentResponse {
        try await post("/app/v1/docs/\(instance)/comment/state", json: ["thread": thread, "state": state])
    }

    /// A comment post's id: `p-` + 16 lowercase hex (§1.3).
    public static func newPid() -> String {
        "p-" + UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased().prefix(16)
    }

    // MARK: Push (§11)

    public func registerPush(_ body: PushRegisterRequest) async throws -> PushRegisterResponse {
        try await post("/app/v1/push/register", json: body)
    }

    public func unregisterPush() async throws -> RemovedResponse {
        let path = "/app/v1/push/register"
        let (data, _) = try await send(makeRequest("DELETE", path), path: path)
        return try Self.decode(data, path: path)
    }

    public func pushStatus() async throws -> PushStatus {
        try await get("/app/v1/push/status")
    }

    /// What the next notification shows (§11.4). It takes the events off the server's queue.
    public func pushLatest() async throws -> PushLatest {
        try await pushLatest(instance: nil)
    }

    func pushLatest(instance: String?) async throws -> PushLatest {
        try await pushLatest(instance: instance, meeting: nil)
    }

    /// With `meeting`, only that meeting's events are taken: another meeting's or chat's stay queued for their own push.
    /// `event`, the push's own, narrows it to that one; an older server ignores it.
    func pushLatest(instance: String?, meeting: String?, reminder: String? = nil, approval: String? = nil,
                    event: String? = nil)
        async throws -> PushLatest {
        var query = approval.map { [URLQueryItem(name: "approval", value: $0)] }
            ?? meeting.map { [URLQueryItem(name: "meeting", value: $0)] }
            ?? reminder.map { [URLQueryItem(name: "reminder", value: $0)] }
            ?? instance.map { [URLQueryItem(name: "instance", value: $0)] } ?? []
        if let event { query.append(URLQueryItem(name: "event", value: event)) }
        return try await get("/app/v1/push/latest", query: query)
    }

    public func approvals(etag: String? = nil) async throws -> Conditional<ApprovalsResponse> {
        try await conditionalGet("/app/v1/approvals", etag: etag, caching: true)
    }

    /// Everything the instances wait on the operator for (docs/app-api.md, "Waiting for you").
    public func waiting(etag: String? = nil) async throws -> Conditional<WaitingResponse> {
        try await conditionalGet("/app/v1/waiting", etag: etag, caching: true)
    }

    /// Archive questions as the operator's dismissal (docs/app-api.md, "Waiting for you").
    public func ignoreWaiting(_ request: WaitingIgnoreRequest) async throws -> WaitingIgnoreResponse {
        try await post("/app/v1/waiting/ignore", json: request)
    }

    /// Every reply not read yet, by conversation (docs/app-api.md §24.2, "Unread replies").
    public func unread(etag: String? = nil) async throws -> Conditional<UnreadResponse> {
        try await conditionalGet("/app/v1/unread", etag: etag, caching: true)
    }

    /// Mark conversations read up to the reply the Unread screen showed (docs/app-api.md §24.2).
    public func markUnreadRead(_ request: UnreadReadRequest) async throws -> UnreadReadResponse {
        try await post("/app/v1/unread/read", json: request)
    }

    public func approval(_ id: String, _ decision: Approval.Decision) async throws -> Approval {
        let answer: ApprovalResponse = try await post("/app/v1/approvals/\(id)/\(decision.rawValue)", json: EmptyBody())
        return answer.approval
    }

    // MARK: Cycles (§16)

    /// The jobs an instance scheduled itself and its open promises (the Commitments page).
    public func commitments(_ instance: String) async throws -> InstanceCommitments {
        try await get("/app/v1/commitments/\(instance)", caching: true)
    }

    func commitments(_ instance: String, etag: String?) async throws -> Conditional<InstanceCommitments> {
        try await conditionalGet("/app/v1/commitments/\(instance)", etag: etag, caching: true)
    }

    public func plan(_ instance: String, etag: String? = nil) async throws -> Conditional<CyclePlan> {
        try await conditionalGet("/app/v1/plan/\(instance)", etag: etag, caching: true)
    }

    public func cycles(_ instance: String, before: String? = nil, filter: String = "",
                       etag: String? = nil) async throws -> Conditional<CycleDaysResponse> {
        var query = [URLQueryItem(name: "filter", value: filter)]
        if let before { query.append(URLQueryItem(name: "before", value: before)) }
        return try await conditionalGet("/app/v1/cycles/\(instance)", etag: etag, query: query, caching: before == nil)
    }

    public func cycle(_ instance: String, ts: String) async throws -> CycleDetail {
        try await get("/app/v1/cycles/\(instance)/\(ts)", caching: true)
    }

    // MARK: Settings and services (§15)

    public func usualRoads(_ instance: String) async throws -> UsualRoads {
        try await get("/app/v1/map/\(instance)")
    }

    public func saveUsualRoad(_ instance: String, map: String, road: Int) async throws -> SavedMap {
        struct Body: Encodable { let map: String; let road: Int }
        return try await post("/app/v1/map/\(instance)/usual", json: Body(map: map, road: road))
    }

    public func forgetUsualRoad(_ instance: String, name: String) async throws -> UsualRoads {
        try await post("/app/v1/map/\(instance)/forget", json: ["name": name])
    }

    public func settings(_ instance: String) async throws -> InstanceSettings {
        try await get("/app/v1/settings/\(instance)")
    }

    public func usage(_ instance: String) async throws -> InstanceUsage {
        try await get("/app/v1/usage/\(instance)", caching: true)
    }

    public func saveSetting(_ instance: String, field: SettingField, value: SettingValue,
                            expect: SettingValue) async throws -> SettingSave {
        try await post("/app/v1/settings/\(instance)",
                       json: SettingWrite(field: field, value: value, expect: expect))
    }

    public func setPaused(_ instance: String, paused: Bool) async throws -> InstanceSettings {
        let answer: SettingsResponse = try await post(
            "/app/v1/settings/\(instance)/\(paused ? "pause" : "resume")", json: EmptyBody(), timeout: 70)
        return answer.settings
    }

    public func services() async throws -> ServicesResponse {
        try await get("/app/v1/services")
    }

    public func serverRestart() async throws -> ServerRestart {
        try await serverRestart(timeout: 15)
    }

    /// `open`: also what Restart Now would interrupt (`?open=1`, counted by the server: never on the restart's poll).
    func serverRestart(timeout: TimeInterval, open: Bool = false) async throws -> ServerRestart {
        let path = "/app/v1/server/restart"
        var request = makeRequest("GET", path, query: open ? [URLQueryItem(name: "open", value: "1")] : [])
        request.timeoutInterval = timeout
        let (data, _) = try await send(request, path: path)
        return try Self.decode(data, path: path)
    }

    /// `force`: Restart Now, cutting the open conversations, a reply and the scheduler's runs instead of refusing or
    /// waiting for them (§15.2).
    public func restartServer(force: Bool = false) async throws -> ServerRestart {
        // The server answers within 60 s (server_restart.START_TIMEOUT_S): giving up earlier would call a restart that
        // goes on a failure.
        if force { return try await post("/app/v1/server/restart", json: ForceBody(), timeout: 75) }
        return try await post("/app/v1/server/restart", json: EmptyBody(), timeout: 75)
    }

    private struct ForceBody: Encodable { let force = true }

    public func supervisorSettings() async throws -> SupervisorSettingsResponse {
        try await get("/app/v1/supervisor/settings")
    }

    public func setSupervisorSetting(key: String, value: String?, saw: String?) async throws -> SupervisorSettingSaved {
        // Dictionary values encode nil as null: both fields must be present even when the file has no value.
        let body: [String: String?] = ["key": key, "value": value, "saw": saw]
        return try await post("/app/v1/supervisor/settings", json: body, timeout: 70)
    }

    /// What's new: the server's release notes, newest first (§19). A server older than the route answers `404 not_found`.
    public func changelog() async throws -> ChangelogResponse {
        try await get("/app/v1/changelog", caching: true)
    }

    /// The server's release and the `/app/v1` version it speaks (§19): what `ServerCompatibility` decides on. A server
    /// older than the route answers `404 not_found`.
    public func version() async throws -> ServerVersion {
        try await get("/app/v1/version")
    }

    /// The API restart watcher must not let an individual poll outlast its confirmation deadline.
    func services(timeout: TimeInterval) async throws -> ServicesResponse {
        let path = "/app/v1/services"
        var request = makeRequest("GET", path)
        request.timeoutInterval = timeout
        let (data, _) = try await send(request, path: path)
        return try Self.decode(data, path: path)
    }

    public func restart(service: String) async throws -> ServicesResponse {
        try await post("/app/v1/services/\(service)/restart", json: EmptyBody(), timeout: 100)
    }

    public func cancelSchedulerRestart() async throws -> ServicesResponse {
        try await post("/app/v1/services/scheduler/cancel", json: EmptyBody())
    }

    private struct SettingWrite: Encodable {
        var field: SettingField
        var value: SettingValue
        var expect: SettingValue
    }

    private struct SettingsResponse: Decodable {
        var settings: InstanceSettings
    }

    // MARK: Location

    public func reportLocation(_ report: LocationReport) async throws -> LocationState {
        try await post("/app/v1/location", json: report)
    }

    public func reportLocationBackground(_ state: ArrivalDetection) async throws -> LocationState {
        try await post("/app/v1/location/background", json: ["state": state])
    }

    public func reportCarConnection(at: Date) async throws -> LocationState {
        let stamp = at.formatted(Date.ISO8601FormatStyle(
            timeZoneSeparator: .colon, includingFractionalSeconds: true, timeZone: .current))
        return try await post("/app/v1/location/car", json: ["at": stamp], timeout: 5)
    }

    public func remarkableStatus() async throws -> RemarkableStatus {
        try await get("/app/v1/remarkable")
    }

    public func pairRemarkable(code: String) async throws -> RemarkableStatus {
        let code = code.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        // The server allows 300 seconds for the initial client install and pairing.
        return try await post("/app/v1/remarkable/pair", json: ["code": code], timeout: 330)
    }

    public func unpairRemarkable() async throws -> RemarkableStatus {
        try await post("/app/v1/remarkable/unpair", json: EmptyBody())
    }

    public func location() async throws -> LocationState {
        try await get("/app/v1/location")
    }

    public func forgetLocation() async throws -> LocationForgetResponse {
        let path = "/app/v1/location"
        let (data, _) = try await send(makeRequest("DELETE", path), path: path)
        return try Self.decode(data, path: path)
    }

    // MARK: Setup (§18)

    /// The four starting drives.
    public func setupDrives() async throws -> DrivePresets {
        try await get("/app/v1/setup/drives")
    }

    /// One provider or tool key, into the server's `.env` on the verb's stdin. The answer never carries it.
    public func setupSecret(name: String, value: String) async throws -> SaidResponse {
        try await post("/app/v1/setup/secret", json: ["name": name, "value": value])
    }

    /// Which provider and tool keys the server's `.env` holds (names only, never a value; loopback only).
    public func setupSecrets() async throws -> SetupSecretNames {
        try await get("/app/v1/setup/secrets")
    }

    /// `provider use`: held up to the verb's own limit (`actions.SLOW_S`, 90 s) and a margin.
    public func setupProvider(_ request: ProviderRequest) async throws -> ProviderUseResponse {
        try await post("/app/v1/setup/provider", json: request, timeout: 120)
    }

    /// `provider check`: one live call per configured model, up to `2 × actions.SLOW_S`.
    public func checkProvider(_ provider: String) async throws -> ProviderCheckResponse {
        try await post("/app/v1/setup/provider/check", json: ["provider": provider], timeout: 200)
    }

    /// The models a new instance may run on, and the one it starts on unless another is picked (§18.1).
    public func setupModels() async throws -> InstanceSettings.Model {
        try await get("/app/v1/setup/models")
    }

    /// `shaft kill` then `shaft delete --yes` (its archive always kept): loopback only, the name typed to confirm. The
    /// kill waits up to 120 s for its runs to settle, and the archive may take minutes for a large memory.
    public func deleteInstance(_ instance: String, unsaved: String? = nil) async throws -> DeleteInstanceResponse {
        var body = ["confirm": instance]
        body["unsaved"] = unsaved
        return try await post("/app/v1/instances/\(instance)/delete", json: body, timeout: 480)
    }

    /// `new`, `config set` and `drive set` in a row: `new` alone may take `actions.SLOW_S`.
    public func setupInstance(name: String, operator: String, model: String, drive: String,
                              autonomy: String) async throws -> SetupInstanceResponse {
        try await post("/app/v1/setup/instance",
                       json: ["name": name, "operator": `operator`, "model": model, "drive": drive, "autonomy": autonomy],
                       timeout: 240)
    }

    /// `telegram token <name>`, the bot's token on the verb's stdin (Telegram is asked who the bot is first).
    public func setupTelegram(name: String, token: String) async throws -> SaidResponse {
        try await post("/app/v1/setup/telegram", json: ["name": name, "token": token])
    }

    /// Where the instance's Telegram stands: its bot, the paired account, the service.
    public func telegramStatus(_ instance: String) async throws -> TelegramStatus {
        try await get("/app/v1/setup/telegram/status/\(instance)")
    }

    /// `telegram pair --json`: the code the operator sends to the bot; none when an account is paired already.
    public func telegramPair(_ instance: String) async throws -> TelegramStatus {
        try await post("/app/v1/setup/telegram/pair/\(instance)", json: EmptyBody())
    }

    /// `telegram on`: the Telegram service installed, or restarted to pick up a new bot (the verb's `actions.SLOW_S`).
    public func telegramService() async throws -> SaidResponse {
        try await post("/app/v1/setup/telegram/service", json: EmptyBody(), timeout: 120)
    }

    /// What the operator has granted the instance (§18.6).
    public func access(_ instance: String) async throws -> AccessResponse {
        try await get("/app/v1/access/\(instance)")
    }

    /// One grant or revocation through its verb, answered with the fresh access. The browser's may first install the
    /// shared Chromium, held up to the server's 15 minutes (`app_api.BROWSER_INSTALL_S`): this waits that and a margin.
    public func grantAccess(_ instance: String, _ grant: AccessGrant) async throws -> AccessResponse {
        try await post("/app/v1/access/\(instance)", json: grant,
                       timeout: grant.grant == "browser" ? AccessGrant.browserTimeout : 120)
    }

    /// An instance's stored keys (metadata only, never a value).
    public func instanceKeys(_ instance: String) async throws -> InstanceKeys {
        try await get("/app/v1/keys/\(instance)")
    }

    /// Store or replace one key for an instance. The value goes in the request body alone and is never returned.
    public func setInstanceKey(_ instance: String, name: String, value: String, hosts: [String],
                               header: String? = nil, scheme: String? = nil,
                               replace: Bool = false) async throws -> InstanceKeys {
        struct Body: Encodable {
            let name: String
            let value: String
            let hosts: [String]
            let header: String?
            let scheme: String?
            let replace: Bool?
        }
        return try await post("/app/v1/keys/\(instance)",
                              json: Body(name: name, value: value, hosts: hosts, header: header, scheme: scheme,
                                         replace: replace ? true : nil))
    }

    public func fillInstanceLogin(_ instance: String, name: String, username: String, password: String,
                                  digest: String, cloud: Bool = false,
                                  account: Bool = false) async throws -> InstanceKeys {
        struct Body: Encodable {
            let name: String
            let username: String
            let password: String
            let digest: String
            let cloud: Bool?
            let account: Bool?
        }
        return try await post("/app/v1/keys/\(instance)/login",
                              json: Body(name: name, username: username, password: password, digest: digest,
                                         cloud: cloud ? true : nil, account: account ? true : nil))
    }

    public func sendInstanceLoginCode(_ instance: String, name: String) async throws -> InstanceKeys {
        try await post("/app/v1/keys/\(instance)/code", json: ["name": name])
    }

    public func enterInstanceLoginCode(_ instance: String, name: String, code: String) async throws -> InstanceKeys {
        try await post("/app/v1/keys/\(instance)/code", json: ["name": name, "code": code])
    }

    public func findInstanceDevices(_ instance: String, name: String) async throws -> InstanceKeys {
        try await post("/app/v1/keys/\(instance)/devices", json: ["name": name])
    }

    public func setInstanceDevices(_ instance: String, name: String, digest: String, devices: [String],
                                   commands: Bool) async throws -> InstanceKeys {
        struct Body: Encodable {
            let name: String
            let digest: String
            let devices: [String]
            let commands: Bool
        }
        return try await post("/app/v1/keys/\(instance)/devices",
                              json: Body(name: name, digest: digest, devices: devices, commands: commands))
    }

    /// Reveal the stored user name and password of one instance-created account. Never cached or queued.
    public func revealInstanceAccount(_ instance: String, name: String) async throws -> InstanceAccountSecret {
        let path = "/app/v1/keys/\(instance)/reveal"
        var request = makeRequest("POST", path)
        request.cachePolicy = .reloadIgnoringLocalCacheData
        request.setValue("no-store", forHTTPHeaderField: "Cache-Control")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try Self.encode(["name": name], path: path)
        let (data, _) = try await send(request, path: path)
        return try Self.decode(data, path: path)
    }

    /// Change the user name and/or password of one instance-created account. Omitted fields keep their stored values.
    public func changeInstanceAccount(_ instance: String, name: String, username: String? = nil,
                                      password: String? = nil) async throws -> InstanceKeys {
        struct Body: Encodable {
            let name: String
            let username: String?
            let password: String?
        }
        let path = "/app/v1/keys/\(instance)/account"
        var request = makeRequest("POST", path)
        request.cachePolicy = .reloadIgnoringLocalCacheData
        request.setValue("no-store", forHTTPHeaderField: "Cache-Control")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try Self.encode(Body(name: name, username: username, password: password), path: path)
        let (data, _) = try await send(request, path: path)
        return try Self.decode(data, path: path)
    }

    /// Delete one stored key of an instance by name.
    public func deleteInstanceKey(_ instance: String, name: String) async throws -> InstanceKeys {
        try await post("/app/v1/keys/\(instance)/delete", json: ["name": name])
    }

    /// An instance's standing orders, in force and dropped recently.
    public func orders(_ instance: String) async throws -> StandingOrders {
        try await get("/app/v1/orders/\(instance)")
    }

    /// Add one standing order for an instance (or restore a dropped one with its text).
    public func addOrder(_ instance: String, text: String) async throws -> StandingOrders {
        try await post("/app/v1/orders/\(instance)", json: ["text": text])
    }

    /// Drop one standing order of an instance by id.
    public func dropOrder(_ instance: String, id: String) async throws -> StandingOrders {
        try await post("/app/v1/orders/\(instance)/drop", json: ["id": id])
    }

    /// An instance's urgent alerts, in force and ended recently, with paired devices' Time Sensitive status.
    public func urgentAlerts(_ instance: String) async throws -> UrgentAlerts {
        try await get("/app/v1/urgent-alerts/\(instance)")
    }

    /// Cancel one urgent alert of an instance by id.
    public func cancelUrgentAlert(_ instance: String, id: String) async throws -> UrgentAlerts {
        try await post("/app/v1/urgent-alerts/\(instance)/cancel", json: ["id": id])
    }

    /// The Gmail labels of the operator's Google account `alias`, read live from Google (§18.7): what a mail grant
    /// may name.
    public func googleLabels(_ alias: String) async throws -> GoogleLabels {
        try await get("/app/v1/google/\(alias)/labels")
    }

    /// The calendars of the operator's Google account `alias`, primary first (§18.7): what a calendar grant may name.
    public func googleCalendars(_ alias: String) async throws -> GoogleCalendars {
        try await get("/app/v1/google/\(alias)/calendars")
    }

    public func claudePlan() async throws -> ClaudePlanStatus {
        try await get("/app/v1/plans/claude")
    }

    public func startClaudeLogin(restart: Bool = false) async throws -> URL {
        struct Response: Decodable { let url: URL }
        let fields = restart ? ["restart": true] : [:]
        // Allow the server's 30-second startup refusal time to reach the app.
        let response: Response = try await post("/app/v1/plans/claude/login", json: fields, timeout: 35)
        return response.url
    }

    public func claudeLogin() async throws -> ClaudeLoginStatus {
        try await get("/app/v1/plans/claude/login")
    }

    public func submitClaudeLoginCode(_ code: String) async throws -> ClaudeLoginStatus {
        try await post("/app/v1/plans/claude/login/code", json: ["code": code])
    }

    public func cancelClaudeLogin() async throws -> ClaudeLoginStatus {
        let path = "/app/v1/plans/claude/login"
        let (data, _) = try await send(makeRequest("DELETE", path), path: path)
        return try Self.decode(data, path: path)
    }

    public func googleClients() async throws -> GoogleClients {
        try await get("/app/v1/google/clients")
    }

    public func saveGoogleClient(_ name: String, json: String) async throws -> SaidResponse {
        try await post("/app/v1/google/clients", json: ["client": name, "json": json])
    }

    public func startGoogleLogin(_ alias: String, address: String, client: String) async throws -> URL {
        try await startGoogleLogin(alias, fields: ["address": address, "client": client])
    }

    /// Log the operator's Google account `alias` in again on the server (§1.5 `fix`): Google's consent page for the
    /// browser on the server's Mac (loopback only). Then `googleLogin` says how it went.
    public func startGoogleLogin(_ alias: String) async throws -> URL {
        try await startGoogleLogin(alias, fields: [:])
    }

    private func startGoogleLogin(_ alias: String, fields: [String: String]) async throws -> URL {
        struct Response: Decodable { let url: URL }
        let response: Response = try await post("/app/v1/google/\(alias)/login", json: fields, timeout: 40)
        return response.url
    }

    public func googleLogin(_ alias: String) async throws -> GoogleLoginState {
        try await get("/app/v1/google/\(alias)/login")
    }

    /// Cancel a new account sign-in on loopback. A sign-in that already saved the account returns its done state.
    public func cancelGoogleLogin(_ alias: String) async throws -> GoogleLoginState {
        let path = "/app/v1/google/\(alias)/login"
        let (data, _) = try await send(makeRequest("DELETE", path), path: path)
        return try Self.decode(data, path: path)
    }

    /// Open Google's document picker on the server Mac, then poll for the grants it made.
    public func startGoogleDocuments(_ alias: String, instance: String) async throws -> URL {
        struct Response: Decodable { let url: URL }
        let response: Response = try await post("/app/v1/google/\(alias)/documents", json: ["name": instance], timeout: 40)
        return response.url
    }

    public func googleDocuments(_ alias: String) async throws -> GoogleDocumentsState {
        try await get("/app/v1/google/\(alias)/documents")
    }

    public func messengerChats(_ app: String) async throws -> MessengerChats {
        try await get("/app/v1/messengers/\(app)/chats")
    }

    /// Asks macOS to show the Keychain prompt on the server Mac.
    public func allowSignal() async throws -> SaidResponse {
        try await post("/app/v1/messengers/signal/allow", json: EmptyBody())
    }

    /// Asks macOS to show the Reminders permission prompt on the server Mac.
    public func allowAppleReminders() async throws -> SaidResponse {
        try await post("/app/v1/apple-reminders/allow", json: EmptyBody())
    }

    /// `first-reply`: `resume` (it works on its own after the first answered reply) or `stay`.
    public func setupAutonomy(_ instance: String, then: String) async throws -> SetupAutonomyResponse {
        try await post("/app/v1/setup/autonomy/\(instance)", json: ["then": then])
    }

    /// The hidden opening: the instance writes its welcome in Main, whose id the answer carries.
    public func setupHello(_ instance: String) async throws -> NewThreadResponse {
        try await post("/app/v1/setup/hello/\(instance)", json: EmptyBody())
    }

    // MARK: Plumbing

    private struct EmptyBody: Encodable {}

    private struct NewThreadBody: Encodable {
        var pid: String
        var doc: String
        var anchor: CommentAnchor?
        var sha: String
        var text: String
        var send: String
        var cid: String?
        var surface: MessageSurface

        func encode(to encoder: any Encoder) throws {
            // `anchor` goes as null for the whole document, never absent.
            enum Keys: String, CodingKey { case pid, doc, anchor, sha, text, send, cid, surface }
            var container = encoder.container(keyedBy: Keys.self)
            try container.encode(pid, forKey: .pid)
            try container.encode(doc, forKey: .doc)
            try container.encode(anchor, forKey: .anchor)
            try container.encode(sha, forKey: .sha)
            try container.encode(text, forKey: .text)
            try container.encode(send, forKey: .send)
            try container.encodeIfPresent(cid, forKey: .cid)
            try container.encode(surface, forKey: .surface)
        }
    }

    func makeRequest(_ method: String, _ path: String, query: [URLQueryItem] = []) -> URLRequest {
        var components = URLComponents(url: credential.baseURL.appending(path: path), resolvingAgainstBaseURL: false)!
        if !query.isEmpty {
            components.queryItems = query
            // URLComponents leaves `+` as it is, which the server's query parser reads as a space.
            components.percentEncodedQuery = components.percentEncodedQuery?
                .replacingOccurrences(of: "+", with: "%2B")
        }
        var request = URLRequest(url: components.url!)
        request.httpMethod = method
        request.setValue(credential.bearer, forHTTPHeaderField: "Authorization")
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        return request
    }

    static func cacheKey(_ path: String, query: [URLQueryItem] = []) -> String {
        guard !query.isEmpty else { return path }
        var components = URLComponents()
        components.queryItems = query.sorted {
            ($0.name, $0.value == nil ? 0 : 1, $0.value ?? "") < ($1.name, $1.value == nil ? 0 : 1, $1.value ?? "")
        }
        return path + "?" + (components.percentEncodedQuery ?? "")
    }

    public func cachedValue<T: Decodable & Sendable>(
        _ path: String, query: [URLQueryItem] = [], as: T.Type = T.self
    ) async -> (value: T, etag: String?)? {
        guard let entry = await cache?.decoded(Self.cacheKey(path, query: query), as: T.self) else { return nil }
        return (entry.value, entry.etag)
    }

    /// Restore only while the caller still needs its first answer. A write or a newer read may finish during the lookup.
    @MainActor
    public func restoreCached<T: Decodable & Sendable>(
        _ path: String, query: [URLQueryItem] = [], as: T.Type,
        if needed: () -> Bool, apply: (T, String?) -> Void
    ) async {
        guard needed(), let cached = await cachedValue(path, query: query, as: T.self),
              !Task.isCancelled, needed() else { return }
        apply(cached.value, cached.etag)
    }

    func get<T: Decodable>(_ path: String, query: [URLQueryItem] = [], caching: Bool = false) async throws -> T {
        let (data, response) = try await send(makeRequest("GET", path, query: query), path: path)
        let value: T = try Self.decode(data, path: path)
        if caching, response.statusCode == 200 {
            await cache?.store(data, etag: response.value(forHTTPHeaderField: "ETag"),
                               for: Self.cacheKey(path, query: query))
        }
        return value
    }

    func conditionalGet<T: Decodable & Sendable>(
        _ path: String, etag: String?, query: [URLQueryItem] = [], caching: Bool = false
    ) async throws -> Conditional<T> {
        #if os(iOS)
        let widgetRead = WidgetReloadState.Read(rawValue: path)
        let widgetReadID = widgetRead.map { read in widgetReloadState.withLock { $0.startRead(read) } }
        var widgetValue: T?
        var widgetReadSucceeded = false
        defer {
            if !Task.isCancelled, let widgetRead, let widgetReadID {
                widgetReloadState.withLock {
                    $0.recordRead(widgetRead, id: widgetReadID, value: widgetValue, succeeded: widgetReadSucceeded)
                }
            }
        }
        #endif
        var request = makeRequest("GET", path, query: query)
        if let etag { request.setValue(etag, forHTTPHeaderField: "If-None-Match") }
        let (data, response) = try await send(request, path: path)
        if response.statusCode == 304 {
            #if os(iOS)
            widgetReadSucceeded = true
            #endif
            return .notModified
        }
        let value: T = try Self.decode(data, path: path)
        #if os(iOS)
        widgetReadSucceeded = true
        if widgetRead != nil { widgetValue = value }
        #endif
        let etag = response.value(forHTTPHeaderField: "ETag")
        if caching, response.statusCode == 200 {
            await cache?.store(data, etag: etag, for: Self.cacheKey(path, query: query))
        }
        return .value(value, etag: etag)
    }

    func post<T: Decodable, Body: Encodable>(_ path: String, json body: Body,
                                               timeout: TimeInterval? = nil) async throws -> T {
        var request = makeRequest("POST", path)
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try Self.encode(body, path: path)
        if let timeout { request.timeoutInterval = timeout }
        let (data, _) = try await send(request, path: path)
        return try Self.decode(data, path: path)
    }

    func send(_ request: URLRequest, path: String, upload: URL? = nil) async throws -> (Data, HTTPURLResponse) {
        #if os(iOS)
        let widgetEffect = WidgetReloadState.effect(method: request.httpMethod, path: path)
        if widgetEffect != .none { widgetReloadState.withLock { $0.pendingWrites += 1 } }
        defer {
            if widgetEffect != .none {
                widgetReloadState.withLock {
                    $0.pendingWrites -= 1
                    if widgetEffect == .change { $0.change = UUID() }
                }
            }
        }
        #endif
        do {
            return try await Self.perform(request, session: session, path: path, upload: upload)
        } catch {
            if request.httpMethod == "GET", let failure = APIError.from(error),
               failure.status == 401 || failure.status == 404 {
                let query = request.url.flatMap { URLComponents(url: $0, resolvingAgainstBaseURL: false)?.queryItems } ?? []
                await cache?.remove(Self.cacheKey(path, query: query))
            }
            throw error
        }
    }

    /// Run a request; an error status becomes `APIError` with the server's message (§1.5). `304` passes through.
    static func perform(_ request: URLRequest, session: URLSession, path: String,
                        upload: URL? = nil) async throws -> (Data, HTTPURLResponse) {
        let delegate = OriginRedirectDelegate(origin: request.url!)
        let (data, response) = try await measuredRequest(request, bytes: { $0.count }) {
            if let upload {
                try await session.upload(for: request, fromFile: upload, delegate: delegate)
            } else {
                try await session.data(for: request, delegate: delegate)
            }
        }
        return try checked(data, response, path: path)
    }

    private static func measuredRequest<Payload: Sendable>(
        _ request: URLRequest, bytes: (Payload) -> Int, load: () async throws -> (Payload, URLResponse)
    ) async throws -> (Payload, URLResponse) {
        let ux = UXLog.shared
        let revision = ux.requestRevision(for: request.url)
        let started = revision.map { _ in ContinuousClock.now }
        func measure(status: Int?, bytes: Int) {
            guard let started, let revision, !Task.isCancelled,
                  let url = request.url, let method = request.httpMethod,
                  let components = URLComponents(url: url, resolvingAgainstBaseURL: false) else { return }
            let route = components.percentEncodedPath
            // Document searches can contain private text. Only measure the route.
            let query = route.hasSuffix(documentSearchPath) ? nil : components.percentEncodedQuery
            let path = route + (query.map { "?" + $0 } ?? "")
            ux.recordRequest(method: method, path: path, ms: UXWire.milliseconds(ContinuousClock.now - started),
                             status: status, bytes: bytes, revision: revision)
        }
        let payload: Payload
        let response: URLResponse
        do {
            (payload, response) = try await load()
        } catch {
            guard let apiError = APIError.from(error), !Task.isCancelled else { throw CancellationError() }
            measure(status: nil, bytes: 0)
            throw apiError
        }
        measure(status: (response as? HTTPURLResponse)?.statusCode, bytes: bytes(payload))
        return (payload, response)
    }

    /// An answer's data when it is one, else the `APIError` it stands for.
    static func checked(_ data: Data, _ response: URLResponse?, path: String) throws -> (Data, HTTPURLResponse) {
        guard let http = response as? HTTPURLResponse else {
            throw APIError.decoding(path: path, message: "not an HTTP response")
        }
        if (200..<300).contains(http.statusCode) || http.statusCode == 304 { return (data, http) }
        throw responseError(data, status: http.statusCode)
    }

    private static func responseError(_ data: Data, status: Int) -> APIError {
        if let body = try? SHAFTJSON.decoder().decode(ErrorBody.self, from: data) {
            return .server(status: status, error: body.error)
        }
        let text = String(decoding: data.prefix(300), as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
        return .http(status: status, body: text)
    }

    static func decode<T: Decodable>(_ data: Data, path: String) throws -> T {
        do {
            return try SHAFTJSON.decoder().decode(T.self, from: data)
        } catch {
            throw APIError.decoding(path: path, message: String(describing: error))
        }
    }

    static func encode<T: Encodable>(_ value: T, path: String) throws -> Data {
        do {
            return try SHAFTJSON.encoder().encode(value)
        } catch {
            throw APIError.decoding(path: path, message: "could not encode the request: \(error)")
        }
    }

    /// The file name from `Content-Disposition`: `filename*=UTF-8''…` first, then `filename="…"`.
    static func filename(_ response: HTTPURLResponse) -> String? {
        guard let disposition = response.value(forHTTPHeaderField: "Content-Disposition") else { return nil }
        for part in disposition.split(separator: ";").map({ $0.trimmingCharacters(in: .whitespaces) }) {
            if part.lowercased().hasPrefix("filename*="), let range = part.range(of: "''") {
                return String(part[range.upperBound...]).removingPercentEncoding
            }
        }
        for part in disposition.split(separator: ";").map({ $0.trimmingCharacters(in: .whitespaces) }) {
            if part.lowercased().hasPrefix("filename=") {
                return String(part.dropFirst("filename=".count)).trimmingCharacters(in: CharacterSet(charactersIn: "\""))
            }
        }
        return nil
    }
}

/// Which platform this build is, as `pair` and `push/register` name it.
public enum Platform {
    #if os(macOS)
    public static let current = "macos"
    #else
    public static let current = "ios"
    #endif
}

/// Refuse redirects to another origin before URLSession can send credentials there.
final class OriginRedirectDelegate: NSObject, URLSessionDataDelegate, Sendable {
    let origin: URL
    private let refused = Mutex(false)
    var refusedRedirect: Bool { refused.withLock { $0 } }

    init(origin: URL) { self.origin = origin }

    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping @Sendable (URLRequest?) -> Void) {
        guard let url = request.url, LocalFiles.serverOrigin(url) == LocalFiles.serverOrigin(origin) else {
            refused.withLock { $0 = true }
            completionHandler(nil)
            return
        }
        completionHandler(request)
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, willCacheResponse response: CachedURLResponse,
                    completionHandler: @escaping @Sendable (CachedURLResponse?) -> Void) {
        let noStore = dataTask.originalRequest?.value(forHTTPHeaderField: "Cache-Control") == "no-store"
        completionHandler(noStore ? nil : response)
    }
}

private struct ThreadPin: Encodable {
    let id: String
    let pinned: Bool
}

private struct ThreadMove: Encodable {
    let id: String
    let after: String?
    enum CodingKeys: String, CodingKey { case id, after }
    func encode(to encoder: any Encoder) throws {
        var box = encoder.container(keyedBy: CodingKeys.self)
        try box.encode(id, forKey: .id)
        try box.encode(after, forKey: .after)
    }
}

private struct ThreadAssignment: Encodable {
    let cid: String
    let groupId: String?
    enum CodingKeys: String, CodingKey { case cid, groupId = "group_id" }
    func encode(to encoder: any Encoder) throws {
        var box = encoder.container(keyedBy: CodingKeys.self)
        try box.encode(cid, forKey: .cid)
        try box.encode(groupId, forKey: .groupId)       // null is "in none", never absent
    }
}

private struct InstanceMove: Encodable {
    let name: String
    let after: String?
    enum CodingKeys: String, CodingKey { case name, after }
    func encode(to encoder: any Encoder) throws {
        var box = encoder.container(keyedBy: CodingKeys.self)
        try box.encode(name, forKey: .name)
        try box.encode(after, forKey: .after)
    }
}

private struct PinRequest: Encodable {
    var slug: String
    var pinned: Bool
}

private struct DocPinRequest: Encodable {
    var path: String
    var pinned: Bool
}
