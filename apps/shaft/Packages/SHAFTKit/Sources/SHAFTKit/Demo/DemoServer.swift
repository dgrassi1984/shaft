import CoreFoundation
import CryptoKit
import Foundation

/// An in-memory app API for a single demo run. Only the reserved demo origin is answered.
public final class DemoServer: URLProtocol, @unchecked Sendable {
    static let baseURL = URL(string: "https://demo.shaft.invalid")!
    private static let runHeader = "X-SHAFT-Demo-Run"
    private static let registryLock = NSLock()
    nonisolated(unsafe) private static var runs: [String: DemoState] = [:]
    private let deliveryLock = NSRecursiveLock()
    private var stopped = false
    private var deliveryTask: Task<Void, Never>?

    static func start(replyNow: @escaping @Sendable () -> Date) -> (id: String, session: URLSession) {
        let id = UUID().uuidString
        registryLock.withLock { runs[id] = DemoState(replyNow: replyNow) }
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [DemoServer.self, DemoNetworkBlock.self]
        configuration.httpAdditionalHeaders = [runHeader: id]
        return (id, URLSession(configuration: configuration))
    }

    static func finish(_ id: String) {
        _ = registryLock.withLock { runs.removeValue(forKey: id) }
    }

    public override class func canInit(with request: URLRequest) -> Bool {
        request.url?.scheme == "https" && request.url?.host == "demo.shaft.invalid"
            && (request.url?.port == nil || request.url?.port == 443)
    }

    public override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    public override func startLoading() {
        guard let url = request.url,
              let id = request.value(forHTTPHeaderField: Self.runHeader),
              let state = Self.registryLock.withLock({ Self.runs[id] }) else {
            deliver(.unavailable, url: request.url ?? Self.baseURL)
            return
        }
        let body = request.httpBody ?? request.httpBodyStream.map(Self.read) ?? Data()
        let request = self.request
        // Callbacks and cancellation share deliveryLock.
        nonisolated(unsafe) let server = self
        let delivery = Task {
            do {
                let query = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems ?? []
                if url.path.split(separator: "/").count == 5,
                   url.path.hasPrefix("/app/v1/chat/"), url.path.hasSuffix("/stream"),
                   request.httpMethod == "GET" {
                    guard ["tundra", "wisp", "ada"].contains(String(url.path.split(separator: "/")[3])) else {
                        server.deliver(.unavailable, url: url)
                        return
                    }
                    let stream = state.stream(url: url)
                    guard let stream else {
                        server.deliver(.error(409, code: "not_replying", message: "No reply is running."), url: url)
                        return
                    }
                    let after = Int(query.first { $0.name == "after" }?.value ?? "0") ?? 0
                    let sameReply = query.first { $0.name == "reply" }?.value == stream.reply
                    guard !sameReply || after < stream.events.count else {
                        server.deliver(.error(409, code: "not_replying", message: "No new reply events."), url: url)
                        return
                    }
                    server.emit(stream.status, url: url, type: "text/event-stream")
                    try await Task.sleep(for: .seconds(max(0, stream.ready.timeIntervalSince(state.replyNow()))))
                    state.completeReplies()
                    for (index, event) in stream.events.enumerated() {
                        if !sameReply || index + 1 > after { server.emit(event) }
                    }
                    server.end()
                } else {
                    // Pace long polls without blocking URLSession's protocol queue.
                    if query.contains(where: { $0.name == "since" }) {
                        try await Task.sleep(for: .milliseconds(300))
                    }
                    let response = state.handle(request, body: body)
                    try Task.checkCancellation()
                    server.deliver(response, url: url)
                }
            } catch { /* stopLoading cancels a pending long poll or stream. */ }
        }
        deliveryLock.withLock {
            if stopped { delivery.cancel() } else { deliveryTask = delivery }
        }
    }

    public override func stopLoading() {
        deliveryLock.withLock {
            stopped = true
            deliveryTask?.cancel()
        }
    }

    private func deliver(_ response: DemoResponse, url: URL) {
        deliveryLock.withLock {
            guard !stopped else { return }
            emit(response.status, url: url, type: response.type, headers: response.headers)
            emit(response.body)
            end()
        }
    }

    private func emit(_ status: Int, url: URL, type: String, headers: [String: String] = [:]) {
        deliveryLock.withLock {
            guard !stopped else { return }
            let http = HTTPURLResponse(url: url, statusCode: status, httpVersion: "HTTP/1.1",
                                       headerFields: headers.merging(["Content-Type": type]) { current, _ in current })!
            client?.urlProtocol(self, didReceive: http, cacheStoragePolicy: .notAllowed)
        }
    }

    private func emit(_ data: Data) {
        deliveryLock.withLock {
            if !stopped { client?.urlProtocol(self, didLoad: data) }
        }
    }

    private func end() {
        deliveryLock.withLock {
            if !stopped { client?.urlProtocolDidFinishLoading(self) }
        }
    }

    private static func read(_ stream: InputStream) -> Data {
        stream.open()
        defer { stream.close() }
        var data = Data()
        var buffer = [UInt8](repeating: 0, count: 65536)
        while stream.hasBytesAvailable {
            let count = stream.read(&buffer, maxLength: buffer.count)
            if count <= 0 { break }
            data.append(buffer, count: count)
        }
        return data
    }
}

/// Prevents a demo session's requests to any other origin from reaching the network.
private final class DemoNetworkBlock: URLProtocol, @unchecked Sendable {
    override class func canInit(with request: URLRequest) -> Bool { !DemoServer.canInit(with: request) }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() { client?.urlProtocol(self, didFailWithError: URLError(.notConnectedToInternet)) }
    override func stopLoading() {}
}

private struct DemoResponse {
    var status = 200
    var type = "application/json; charset=utf-8"
    var body: Data
    var headers: [String: String] = [:]

    static func json(_ value: Any) -> Self {
        // Every value is built here from JSON primitives, never from external data.
        Self(body: try! JSONSerialization.data(withJSONObject: value, options: [.sortedKeys]))
    }

    static func error(_ status: Int, code: String = "demo_unavailable", message: String) -> Self {
        var response = json(["error": ["code": code, "message": message]])
        response.status = status
        return response
    }

    static var unavailable: Self { error(404, message: "Not available in the demo.") }
}

/// Mutable wire data belongs to one run; URLProtocol requests serialize access through this lock.
private final class DemoState: @unchecked Sendable {
    private struct TailnetHost: Hashable {
        let host: String
        let port: Int
    }

    private struct DemoKey {
        var name: String
        var kind: String
        var hosts: [String]
        var header: String
        var scheme: String
        var address: String?
        var created: String?
        var login: [String: Any]? = nil
        var account: [String: Any]? = nil
        var accountPassword: String? = nil
        var lastCodeSent: Date? = nil
    }

    private struct DemoSSHHost {
        let id: String
        let label: String
        let host: String
        let port: Int
        let user: String
        var mode = "ask"
        var changed = false
        var tested: String?
        var problem: String?
        var runs: [[String: Any]] = []

        var json: [String: Any] {
            [
                "id": id, "label": label, "host": host, "port": port, "user": user, "mode": mode,
                "state": changed ? "host_key_changed" : "ok", "key_type": "ssh-ed25519",
                "fingerprint": changed ? "SHA256:ExamplePreviousHostKey" : DemoState.demoSSHFingerprint,
                "public_key": "restrict ssh-ed25519 AAAAExamplePublicKey shaft-example-\(id)",
                "tested": tested as Any? ?? NSNull(), "problem": problem as Any? ?? NSNull(),
            ]
        }
    }

    private struct DemoOrder {
        var id: String
        var text: String
        var by: String
        var addedAt: String
        var refusals: Int
        var droppedAt: String?
        var droppedBy: String?
        var asked: String
        var replacedBy: String?

        var json: [String: Any] {
            [
                "id": id,
                "text": text,
                "by": by,
                "added_at": addedAt,
                "refusals": refusals,
                "dropped_at": droppedAt as Any? ?? NSNull(),
                "dropped_by": droppedBy as Any? ?? NSNull(),
                "asked": asked,
                "replaced_by": replacedBy as Any? ?? NSNull(),
            ]
        }
    }

    private struct DemoUrgentAlert {
        var id: String
        var event: String
        var words: [String]
        var asked: String
        var createdAt: String
        var expiresAt: String
        var endedAt: String?
        var endedBy: String?
        var sentCount: Int
        var lastSentAt: String?

        var json: [String: Any] {
            [
                "id": id,
                "event": event,
                "words": words,
                "asked": asked,
                "created_at": createdAt,
                "expires_at": expiresAt,
                "ended_at": endedAt as Any? ?? NSNull(),
                "ended_by": endedBy as Any? ?? NSNull(),
                "sent_count": sentCount,
                "last_sent_at": lastSentAt as Any? ?? NSNull(),
            ]
        }
    }

    private struct DemoWork {
        struct Closed {
            var at: Date
            var by: String
            var why: String

            var json: [String: Any] {
                ["at": DemoData.stamp(at), "by": by, "why": why]
            }
        }

        var id: String
        var instance: String
        var title: String
        var why: String
        var state: String
        var change: String
        var at: Date
        var nextAt: Date?
        var nextText: String?
        var changed: Bool
        var deliveredAt: Date?
        var count: Int
        var stopped: Bool = false
        var closed: Closed? = nil
        var mergedInto: String? = nil
        var events: [[String: Any]]
        var results: [[String: Any]]
        var promises: [[String: Any]]
        var chats: [[String: Any]]

        var isClosable: Bool {
            closed == nil && !stopped && ["stuck", "open", "delivered"].contains(state)
        }

        var rowJSON: [String: Any] {
            let next: Any = if let nextText {
                ["at": nextAt.map(DemoData.stamp) as Any? ?? NSNull(), "text": nextText] as [String: Any]
            } else {
                NSNull()
            }
            return [
                "id": id, "title": title, "why": why, "state": state, "change": change,
                "at": DemoData.stamp(at), "next": next, "changed": changed,
                "delivered_at": deliveredAt.map(DemoData.stamp) as Any? ?? NSNull(),
                "group": NSNull(), "count": count, "stopped": stopped,
                "closed": closed.map(\.json) as Any? ?? NSNull(), "closable": isClosable,
            ]
        }

        var detailJSON: [String: Any] {
            var body = rowJSON
            body["events"] = events
            body["results"] = results
            body["promises"] = promises
            body["chats"] = chats
            body["stopped"] = stopped
            return body
        }
    }

    private struct DemoWaiting {
        var kind: String
        var itemID: String
        var instance: String
        var title: String
        var detail: String?
        var at: Date
        var cid: String?
        var key: String?
        var workID: String?
        var workTitle: String?

        var id: String { "\(kind):\(itemID)" }

        var json: [String: Any] {
            let work: Any = if let workID, let workTitle {
                ["id": workID, "title": workTitle] as [String: Any]
            } else {
                NSNull()
            }
            return [
                "kind": kind, "id": itemID, "instance": instance, "title": title,
                "detail": detail as Any? ?? NSNull(), "at": DemoData.stamp(at), "until": NSNull(),
                "cid": cid as Any? ?? NSNull(), "key": key as Any? ?? NSNull(), "rev": NSNull(), "work": work,
            ]
        }
    }

    private static let orderMaxText = 1000
    private static let orderMaxOrders = 40

    private static let sampleTailnetHost = TailnetHost(host: "box.tail-net.ts.net", port: 443)
    private static let demoSSHKey = "ssh-ed25519 AAAAExampleHostKey"
    private static let demoSSHFingerprint = "SHA256:ExampleCurrentHostKey"
    private let lock = NSRecursiveLock()
    private let now = Date()
    private var lastCarConnection: Date?
    private var carReminderFiredAt: Date?
    let replyNow: @Sendable () -> Date
    private let names = ["tundra", "wisp", "ada"]
    private let eventID = "ada-quarterly-review"
    private let calendarProposalID = "ca1e0da0000000000000000000000001"
    private var calendarProposalPending = true
    private var calendarThreads: [String: String] = [:]
    private var calendarMuted: Set<String> = []
    private var eventStart: Date { now.addingTimeInterval(2 * 3600) }
    private var eventEnd: Date { eventStart.addingTimeInterval(3600) }
    private var archiveSections = ["sec_notes": "Notes", "sec_reference": "Reference", "sec_tundra": "Tundra"]
    private var archiveGrants: [String: [String: ArchiveLevel]] = [:]
    private var archiveEverything: Set<String> = []
    private var archiveOut: [String: [String: Set<String>]] = [:]
    private var archiveTaken: Set<String> = ["ada", "tundra"]
    private var archiveWorking: Set<String> = []
    private var archiveLabels = [
        "ada": [["kind": "topic", "name": "Fieldwork", "by": "@auto"],
                ["kind": "tag", "name": "Garden", "by": "@auto"]],
        "tundra": [["kind": "topic", "name": "Business", "by": "@auto"],
                   ["kind": "tag", "name": "Planning", "by": "@auto"]]
    ]
    private var archiveTrashed: [String: String] = [:]
    private let archivePaths = ["ada": "field-notes.md", "tundra": DemoData.businessPlanPath]
    private var archiveDocumentSection = "sec_notes"
    private var archiveFolders: [String: Set<String>] = [:]
    private var archiveWaiting = true
    private var askFirstEnabled: Set<String> = []
    private static let sampleAllowanceID = "a-0123456789ab"
    private var sampleAllowanceStopped = false
    private var sampleAllowanceExpiry: Date { now.addingTimeInterval(7 * 86400) }
    private var eventThreadsEnabled: Set<String> = ["ada"]
    private var eventThreadsQuiet: Set<String> = []
    private var tailnetHosts: [String: Set<TailnetHost>] = [:]
    private var instanceKeys: [String: [DemoKey]] = [:]
    private var sshHosts: [String: [DemoSSHHost]] = [:]
    private var activeOrders: [String: [DemoOrder]] = [:]
    private var droppedOrders: [String: [DemoOrder]] = [:]
    private var nextOrderNumber: [String: Int] = [:]
    private var activeUrgentAlerts: [String: [DemoUrgentAlert]] = [:]
    private var endedUrgentAlerts: [String: [DemoUrgentAlert]] = [:]
    private var demoWorks: [String: [DemoWork]] = [:]
    private var demoWaiting: [DemoWaiting] = []
    private let demoMeetingID = "m-example-planning"
    private var demoMeetingTitle = "Project planning"
    private var demoMeetingAccount: String? = "example"
    private var demoVoiceName: String?
    private var demoNamesLeft = false

    private var demoMeetingVoices: Int { demoVoiceName == nil && !demoNamesLeft ? 1 : 0 }
    private var demoMeetingWaits: Bool { demoMeetingAccount == nil || demoMeetingVoices > 0 }

    private var feeds: [String: [String: Any]] = [:]
    private var usualRoads: [String: [[String: Any]]] = [:]
    private var order: [String: [String]] = [:]
    private var unread: Set<String> = ["wisp", "ada"]
    private var sends: [String: DemoResponse] = [:]
    private var pending: [String: (reply: String, ready: Date)] = [:]
    private var replyModels: [String: [String: Any]] = [:]
    private var voices: [String: [String: Any]] = [:]
    private var available: [String: Any] = [:]
    private var revision = 1
    private var webPID = 1
    private var restartAt: Date?
    private var restartFinishesAt: Date?
    /// Comments on the demo artifact, kept on this device only (nothing is sent anywhere in the demo).
    private var artifactThreads: [[String: Any]] = []
    private var pageSends: [String: DemoResponse] = [:]
    private var artifactStates: [String: [String: String]] = [:]
    /// The demo artifact pinned to the sidebar (§10.9): only on this device, gone with the demo.
    private var artifactPinned: Bool {
        get { pinned.contains(Self.artifactPinID) }
        set { setPinned(Self.artifactPinID, newValue) }
    }
    /// What is pinned to the sidebar, the last pinned first: the artifact's id and documents' ("<name>/doc:<path>").
    private var pinned: [String] = []
    private var artifactDeleted = false
    private var artifactTitle = DemoState.originalArtifactTitle
    private var documentTitles: [String: String] = [:]
    /// There is one sample document per demo instance that has documents. Its star lasts for this demo session.
    private var starredDocuments: Set<String> = []
    /// Operator-wide read marks for demo artifacts and documents, keyed by `SidebarPin.id`.
    private var seenPages: [String: String] = [:]
    /// Threads pinned to the top, per instance, the last pinned first: only on this device, gone with the demo.
    private var threadPins: [String: [String]] = [:]
    /// The unpinned threads in the order they were moved into by hand, per instance (none: by last update).
    private var threadOrder: [String: [String]] = [:]
    private var threadGroups: [String: [CustomThreadGroup]] = [:]
    private var groupContexts: [String: GroupContext] = [:]
    // An entry with a nil value records an explicit choice of None.
    private var workGroups: [String: [String: String?]] = [:]
    private var demoWaits: [String: [[String: Any]]] = [:]
    private var contextFiles: [String: [String: Data]] = [:]
    // Membership outlives the open list, including while a thread is archived.
    private var groupMembership: [String: String] = [:]
    private var meetingThreads: Set<String> = []
    private var reminderThreads: [String: (instance: String, id: String)] = [:]

    private static let groupGone = "that group no longer exists: it may have been deleted on another device"

    init(replyNow: @escaping @Sendable () -> Date) {
        self.replyNow = replyNow
        for name in names {
            let ids = name == "ada" ? ["ada-ideas", "ada-notes"] : ["\(name)-chat"]
            order[name] = ids
            for (index, cid) in ids.enumerated() {
                let title = name == "ada" ? ["Weekly review", "Field notes"][index]
                    : name == "tundra" ? "Build speed" : "Weekly digest"
                feeds[cid] = DemoData.feed(name, cid: cid, title: title, at: now)
            }
            var from = DemoData.feed(name, cid: "from", title: "From \(name)", at: now)
            from["chat"] = NSNull()
            from["can_end"] = false
            // From holds what an instance sent on its own (its question), not the chat's turns.
            from["items"] = (from["items"] as? [[String: Any]] ?? []).filter { $0["type"] as? String == "sent" }
            if name == "wisp" {
                from["items"] = [DemoData.digest(at: now.addingTimeInterval(-6 * 86_400))]
                    + (from["items"] as? [[String: Any]] ?? [])
            }
            if name == "ada" {
                from["items"] = [DemoData.assistant("This week's field notes are in Documents, and the weekly review has its own thread.", k: 0, at: now.addingTimeInterval(-180))]
            }
            from["can_clear"] = (from["items"] as? [Any])?.isEmpty == false
            feeds["\(name)-from"] = from
        }
        demoWaits["tundra"] = [
            ["id": "wait-1", "what": "Confirmation of the test window", "source": "mail",
             "person": "Morgan Example", "since": DemoData.stamp(now.addingTimeInterval(-3600)),
             "due": DemoData.stamp(now.addingTimeInterval(86_400)), "cid": "tundra-chat"]
        ]
        let group = CustomThreadGroup(id: "grp-0000000000000001", name: "Business plan")
        threadGroups["tundra"] = [group]
        workGroups["tundra"] = ["job:bench-runner": group.id]
        groupContexts[group.id] = GroupContext(group: group, rev: 1,
            instructions: "Use the spring launch as the basis for the plan.",
            sources: [.init(id: "src-demo", kind: "link", ref: "https://example.com/market",
                            title: "Market reference", added: now, available: true, why: nil)],
            decisions: [.init(id: "dec-demo", text: "Focus the first release on small teams.", confirmed: now, from: nil)],
            people: [.init(id: "per-demo", name: "Alex Morgan", note: "Coordinates the launch.", added: now, from: nil)],
            questions: [.init(id: "que-demo", text: "When should the pilot begin?", asked: now, from: nil)],
            replaced: [.init(id: "dec-old", text: "Focus the first release on large teams.", confirmed: now,
                             from: nil, replaced: now, by: "dec-demo")],
            proposals: [.init(id: "pro-demo", kind: "decision", text: "Begin the pilot in April.", name: "", about: "que-demo",
                              proposed: now, from: .init(cid: "tundra-chat", title: "Build speed"))])
        groupMembership["tundra-chat"] = group.id
        meetingThreads.insert(eventID)
        order["ada"]?.append(eventID)
        feeds[eventID] = DemoData.feed("ada", cid: eventID, title: "Quarterly review with Ann", at: now)
        instanceKeys["tundra"] = [
            DemoKey(name: "drive", kind: "google", hosts: ["docs.googleapis.com", "www.googleapis.com"],
                    header: "Authorization", scheme: "Bearer", address: "assistant@example.com",
                    created: "2026-10-19T17:43:55"),
            DemoKey(name: "github", kind: "key", hosts: ["api.github.com"],
                    header: "Authorization", scheme: "Bearer", address: nil,
                    created: "2026-12-19T11:51:32"),
            DemoKey(name: "lightbulb", kind: "login", hosts: [], header: "Authorization", scheme: "Bearer",
                    address: nil, created: nil, login: [
                        "state": "waiting", "needs": ["username"], "uses": ["user name, as typed"],
                        "digest": "0123456789abcdef0123456789abcdef", "hosts": ["api.lightbulb.example"],
                        "code": ["sends": true, "sent": false],
                    ]),
            DemoKey(name: "petshop", kind: "login", hosts: [], header: "Authorization", scheme: "Bearer",
                    address: nil, created: nil, login: [
                        "state": "waiting", "needs": ["username", "password"],
                        "uses": ["user name, as typed, in the form field “username”",
                                 "password, MD5, in the form field “password”"],
                        "digest": "0123456789abcdef0123456789abcdef", "hosts": ["api.petshop.example"],
                        "url": "https://api.petshop.example/user/login",
                    ]),
            DemoKey(name: "sitter", kind: "account", hosts: ["sitter.example"],
                    header: "Authorization", scheme: "Bearer", address: "operator@example.com",
                    created: "2026-12-28T16:20:00", account: ["state": "registered"],
                    accountPassword: "Ex4mple-S1tter!9876"),
        ]
        sshHosts["tundra"] = [
            DemoSSHHost(id: "h-0a1b2c3d", label: "Example box", host: "box.example.com", port: 22,
                        user: "example", changed: true, runs: [
                            ["id": "run-example", "at": DemoData.stamp(now), "what": "uptime",
                             "how": "allowed", "state": "done", "exit": 0, "seconds": 0.1],
                        ]),
        ]
        activeOrders["tundra"] = [
            DemoOrder(id: "o28",
                      text: "Never send email to external recipients without my confirmation first.",
                      by: "operator", addedAt: DemoData.stamp(now.addingTimeInterval(-12 * 86_400)),
                      refusals: 2, droppedAt: nil, droppedBy: nil, asked: "", replacedBy: nil),
            DemoOrder(id: "o31",
                      text: "Keep weekly summaries under one page and list open blockers first.",
                      by: "instance", addedAt: DemoData.stamp(now.addingTimeInterval(-4 * 86_400)),
                      refusals: 0, droppedAt: nil, droppedBy: nil, asked: "", replacedBy: nil),
        ]
        droppedOrders["tundra"] = [
            DemoOrder(id: "o30",
                      text: "Ask before opening a new thread for calendar events.",
                      by: "operator", addedAt: DemoData.stamp(now.addingTimeInterval(-18 * 86_400)),
                      refusals: 1, droppedAt: DemoData.stamp(now.addingTimeInterval(-86_400)),
                      droppedBy: "instance", asked: "Stop asking me before opening threads for calendar events.",
                      replacedBy: nil),
            DemoOrder(id: "o29",
                      text: "Write weekly summaries on Monday morning.",
                      by: "operator", addedAt: DemoData.stamp(now.addingTimeInterval(-25 * 86_400)),
                      refusals: 0, droppedAt: DemoData.stamp(now.addingTimeInterval(-4 * 86_400)),
                      droppedBy: "operator", asked: "", replacedBy: "o31"),
        ]
        nextOrderNumber["tundra"] = 32
        activeUrgentAlerts["tundra"] = [
            DemoUrgentAlert(id: "u4",
                            event: "Parcel courier announces delivery window for the studio equipment",
                            words: ["courier", "delivery window", "tracking #4091"],
                            asked: "Tell me at once when the courier sends the delivery window for the studio gear.",
                            createdAt: DemoData.stamp(now.addingTimeInterval(-6 * 3600)),
                            expiresAt: DemoData.stamp(now.addingTimeInterval(2 * 86_400)),
                            endedAt: nil, endedBy: nil, sentCount: 1,
                            lastSentAt: DemoData.stamp(now.addingTimeInterval(-2 * 3600))),
            DemoUrgentAlert(id: "u5",
                            event: "Greenhouse workshop confirms Saturday booking",
                            words: ["greenhouse", "saturday booking", "bench slot"],
                            asked: "Let me know urgently as soon as the greenhouse workshop confirms Saturday.",
                            createdAt: DemoData.stamp(now.addingTimeInterval(-3600)),
                            expiresAt: DemoData.stamp(now.addingTimeInterval(3 * 86_400)),
                            endedAt: nil, endedBy: nil, sentCount: 0, lastSentAt: nil),
        ]
        endedUrgentAlerts["tundra"] = [
            DemoUrgentAlert(id: "u3",
                            event: "Train line disruption between Bologna and Porretta",
                            words: ["bologna", "porretta", "line disruption"],
                            asked: "Tell me at once if there is any disruption on the Porretta line today.",
                            createdAt: DemoData.stamp(now.addingTimeInterval(-2 * 86_400)),
                            expiresAt: DemoData.stamp(now.addingTimeInterval(-86_400)),
                            endedAt: DemoData.stamp(now.addingTimeInterval(-86_400)),
                            endedBy: "expired", sentCount: 0, lastSentAt: nil),
            DemoUrgentAlert(id: "u2",
                            event: "Printer technician confirms arrival time",
                            words: ["technician", "arrival", "service visit"],
                            asked: "Ping me urgently as soon as the technician confirms when they are coming.",
                            createdAt: DemoData.stamp(now.addingTimeInterval(-5 * 86_400)),
                            expiresAt: DemoData.stamp(now.addingTimeInterval(-2 * 86_400)),
                            endedAt: DemoData.stamp(now.addingTimeInterval(-4 * 86_400)),
                            endedBy: "instance", sentCount: 1,
                            lastSentAt: DemoData.stamp(now.addingTimeInterval(-4 * 86_400))),
            DemoUrgentAlert(id: "u1",
                            event: "Mountain hut replies about winter room availability",
                            words: ["mountain hut", "room availability"],
                            asked: "Alert me immediately if the mountain hut writes back about a room.",
                            createdAt: DemoData.stamp(now.addingTimeInterval(-9 * 86_400)),
                            expiresAt: DemoData.stamp(now.addingTimeInterval(-6 * 86_400)),
                            endedAt: DemoData.stamp(now.addingTimeInterval(-8 * 86_400)),
                            endedBy: "operator", sentCount: 0, lastSentAt: nil),
        ]
        seedWork()
    }

    private func seedWork() {
        let t = now
        demoWaiting = [
            DemoWaiting(kind: "question", itemID: "sdemo-question.md", instance: "wisp",
                        title: "How should I send the digest?", detail: "Asks which format you prefer for 14 articles",
                        at: t.addingTimeInterval(-1800), cid: "wisp-chat", key: "sdemo-question.md",
                        workID: "w-digest01", workTitle: "Weekly reading digest"),
            DemoWaiting(kind: "ask", itemID: "ask-ada-1", instance: "ada",
                        title: "Include last quarter's numbers?",
                        detail: "Asks whether to add last quarter's summary to the brief",
                        at: t.addingTimeInterval(-42_000), cid: eventID, key: nil,
                        workID: "w-review01", workTitle: "Quarterly review prep"),
            DemoWaiting(kind: "draft", itemID: "draft-cache-1", instance: "tundra",
                        title: "CI cache rollout note", detail: "Draft ready in Gmail, ready to send",
                        at: t.addingTimeInterval(-900), cid: nil, key: nil,
                        workID: "w-cache02", workTitle: "Cache rollout email"),
        ]

        let buildArtifact: [String: Any] = [
            "kind": "artifact", "at": DemoData.stamp(t.addingTimeInterval(-840)),
            "ref": "build-times", "title": "Build times", "cid": NSNull(),
        ]
        let planDoc: [String: Any] = [
            "kind": "document", "at": DemoData.stamp(t.addingTimeInterval(-540)),
            "ref": "notes/docs/\(DemoData.businessPlanPath)", "title": "Business Plan", "cid": NSNull(),
        ]
        let cacheDraft: [String: Any] = [
            "kind": "draft", "at": DemoData.stamp(t.addingTimeInterval(-900)),
            "ref": "draft-cache-1", "title": "CI cache rollout note", "cid": NSNull(),
        ]
        let fieldDoc: [String: Any] = [
            "kind": "document", "at": DemoData.stamp(t.addingTimeInterval(-2400)),
            "ref": "notes/docs/field-notes.md", "title": "Field notes", "cid": NSNull(),
        ]
        let digestMsg: [String: Any] = [
            "kind": "message", "at": DemoData.stamp(t.addingTimeInterval(-1800)),
            "ref": "sdemo-question.md", "title": "Weekly digest format question", "cid": "wisp-chat",
        ]

        demoWorks["tundra"] = [
            DemoWork(
                id: "w-cache02", instance: "tundra", title: "Cache rollout email",
                why: "You asked for a short rollout note before changing the CI cache key.",
                state: "waiting", change: "Draft ready in Gmail, ready to send",
                at: t.addingTimeInterval(-900), nextAt: nil, nextText: nil, changed: true, deliveredAt: nil, count: 2,
                events: [
                    ["at": DemoData.stamp(t.addingTimeInterval(-900)), "text": "Prepared the rollout email draft in Gmail",
                     "facts": [cacheDraft], "asked": false],
                    ["at": DemoData.stamp(t.addingTimeInterval(-5400)), "text": "Collected median build numbers for the note",
                     "facts": [], "asked": true],
                ],
                results: [cacheDraft],
                promises: [
                    ["id": "p-cache-1", "promise": "Send the rollout note",
                     "due": DemoData.stamp(t.addingTimeInterval(3600)), "status": "open",
                     "criterion": "Rollout note sent", "made_at": DemoData.stamp(t.addingTimeInterval(-1200))],
                ],
                chats: [["cid": "tundra-chat", "title": "Build speed"]]
            ),
            DemoWork(
                id: "w-build01", instance: "tundra", title: "Faster CI builds",
                why: "Bring the median build time under three minutes without larger runners.",
                state: "working", change: "Testing the cache key on a cold runner",
                at: t.addingTimeInterval(-300), nextAt: nil, nextText: nil, changed: true, deliveredAt: nil, count: 4,
                events: [
                    ["at": DemoData.stamp(t.addingTimeInterval(-300)), "text": "Started cold-runner verification of the cache key",
                     "facts": [], "asked": false],
                    ["at": DemoData.stamp(t.addingTimeInterval(-540)), "text": "Updated rollout notes in Business Plan",
                     "facts": [planDoc], "asked": true],
                    ["at": DemoData.stamp(t.addingTimeInterval(-840)), "text": "Published build-time benchmark comparison",
                     "facts": [buildArtifact], "asked": false],
                ],
                results: [planDoc, buildArtifact],
                promises: [
                    ["id": "p-tundra-1", "promise": "Re-measure the cached build on a cold runner",
                     "due": DemoData.stamp(t.addingTimeInterval(6 * 3600)), "status": "open",
                     "criterion": "Median build time posted in Build speed", "made_at": DemoData.stamp(t.addingTimeInterval(-840))],
                ],
                chats: [["cid": "tundra-chat", "title": "Build speed"]]
            ),
            DemoWork(
                id: "w-bench03", instance: "tundra", title: "Nightly benchmark chart",
                why: "Keep a rolling 14-day view of median build times.",
                state: "stuck", change: "Last run failed because the baseline file was missing",
                at: t.addingTimeInterval(-5400), nextAt: nil, nextText: nil, changed: false, deliveredAt: nil, count: 2,
                events: [
                    ["at": DemoData.stamp(t.addingTimeInterval(-5400)), "text": "Nightly update failed on missing baseline",
                     "facts": [], "asked": false],
                ],
                results: [],
                promises: [],
                chats: [["cid": "tundra-chat", "title": "Build speed"]]
            ),
        ]

        demoWorks["wisp"] = [
            DemoWork(
                id: "w-digest01", instance: "wisp", title: "Weekly reading digest",
                why: "Filter your saved reading list each week and highlight the strongest essays.",
                state: "waiting", change: "Asks which format you prefer for 14 new articles",
                at: t.addingTimeInterval(-1800), nextAt: nil, nextText: nil, changed: true, deliveredAt: nil, count: 3,
                events: [
                    ["at": DemoData.stamp(t.addingTimeInterval(-1800)), "text": "Asked how long this week's digest should be",
                     "facts": [digestMsg], "asked": false],
                    ["at": DemoData.stamp(t.addingTimeInterval(-7200)), "text": "Grouped 14 saved articles and dropped duplicates",
                     "facts": [], "asked": false],
                ],
                results: [digestMsg],
                promises: [],
                chats: [["cid": "wisp-chat", "title": "Weekly digest"], ["cid": "from", "title": "From wisp"]]
            ),
            DemoWork(
                id: "w-books02", instance: "wisp", title: "Weekend reading list",
                why: "You asked for a weekly pass over newly saved long-form articles.",
                state: "scheduled", change: "Added three essays for Saturday's check",
                at: t.addingTimeInterval(-10_800), nextAt: t.addingTimeInterval(22 * 3600),
                nextText: "Next check tomorrow", changed: true, deliveredAt: nil, count: 5,
                events: [
                    ["at": DemoData.stamp(t.addingTimeInterval(-10_800)), "text": "Added three new essays to the shortlist",
                     "facts": [], "asked": true],
                    ["at": DemoData.stamp(t.addingTimeInterval(-43_200)), "text": "Removed two duplicate newsletter links",
                     "facts": [], "asked": false],
                ],
                results: [],
                promises: [
                    ["id": "p-wisp-1", "promise": "Send Sunday reading digest with top essays",
                     "due": DemoData.stamp(t.addingTimeInterval(22 * 3600)), "status": "open",
                     "criterion": "Digest delivered in Weekly digest", "made_at": DemoData.stamp(t.addingTimeInterval(-43_200))],
                ],
                chats: [["cid": "wisp-chat", "title": "Weekly digest"]]
            ),
            DemoWork(
                id: "w-links03", instance: "wisp", title: "Archive old bookmarks",
                why: "Clear articles older than two months that were already summarised.",
                state: "delivered", change: "Sent summary of archived bookmarks",
                at: t.addingTimeInterval(-7200), nextAt: nil, nextText: nil, changed: false,
                deliveredAt: t.addingTimeInterval(-7200), count: 2,
                events: [
                    ["at": DemoData.stamp(t.addingTimeInterval(-7200)), "text": "Delivered archive summary in Main",
                     "facts": [["kind": "message", "at": DemoData.stamp(t.addingTimeInterval(-7200)),
                                "ref": "sdemo-digest.md", "title": "Archive summary", "cid": "from"]],
                     "asked": false],
                ],
                results: [["kind": "message", "at": DemoData.stamp(t.addingTimeInterval(-7200)),
                           "ref": "sdemo-digest.md", "title": "Archive summary", "cid": "from"]],
                promises: [],
                chats: [["cid": "from", "title": "From wisp"]]
            ),
        ]

        demoWorks["ada"] = [
            DemoWork(
                id: "w-review01", instance: "ada", title: "Quarterly review prep",
                why: "Pull together open questions and highlights ahead of the quarterly review.",
                state: "waiting", change: "Asks whether to include last quarter's numbers",
                at: t.addingTimeInterval(-42_000), nextAt: nil, nextText: nil, changed: false, deliveredAt: nil, count: 2,
                events: [
                    ["at": DemoData.stamp(t.addingTimeInterval(-42_000)),
                     "text": "Asked whether to add last quarter's summary to the brief",
                     "facts": [["kind": "message", "at": DemoData.stamp(t.addingTimeInterval(-42_000)),
                                "ref": "ask-ada-1", "title": "Quarterly review question", "cid": eventID]],
                     "asked": false],
                ],
                results: [["kind": "message", "at": DemoData.stamp(t.addingTimeInterval(-42_000)),
                           "ref": "ask-ada-1", "title": "Quarterly review question", "cid": eventID]],
                promises: [],
                chats: [["cid": eventID, "title": "Quarterly review with Ann"]]
            ),
            DemoWork(
                id: "w-field02", instance: "ada", title: "Weekly field notes",
                why: "Write up what worked this week and two experiments to try next.",
                state: "delivered", change: "Updated Field notes with three takeaways",
                at: t.addingTimeInterval(-2400), nextAt: nil, nextText: nil, changed: true,
                deliveredAt: t.addingTimeInterval(-2400), count: 3,
                events: [
                    ["at": DemoData.stamp(t.addingTimeInterval(-2400)), "text": "Published this week's Field notes",
                     "facts": [fieldDoc], "asked": false],
                    ["at": DemoData.stamp(t.addingTimeInterval(-14_400)), "text": "Reviewed cycle records from the past seven days",
                     "facts": [], "asked": true],
                ],
                results: [fieldDoc],
                promises: [],
                chats: [["cid": "ada-notes", "title": "Field notes"]]
            ),
        ]
    }

    private func demoMeetingJSON(detail: Bool = false) -> [String: Any] {
        let stamp = DemoData.stamp(now)
        var row: [String: Any] = [
            "id": demoMeetingID, "title": demoMeetingTitle, "created": stamp, "started": stamp, "ended": stamp,
            "ready_at": stamp, "mode": "online", "device": "Example", "account": demoMeetingAccount as Any? ?? NSNull(),
            "state": "ready", "ext": "m4a", "chunk_size": 8388608, "chunks_received": [],
            "has_transcript": true, "unnamed_speakers": demoVoiceName == nil ? 1 : 0,
        ]
        if demoNamesLeft { row["names_left"] = true }
        if detail {
            row["transcript"] = [
                "meeting": demoMeetingID, "page": 1, "total_segments": 1,
                "segments": [["start": 0, "end": 4, "channel": 1, "speaker": "S1",
                              "text": "Let's review the project plan."]],
                "speakers": ["S1": demoSpeakerJSON()],
            ] as [String: Any]
        }
        return row
    }

    private func demoSpeakerJSON() -> [String: Any] {
        ["channel": 1, "seconds": 4, "name": demoVoiceName as Any? ?? NSNull()]
    }

    private func demoMeetingWaitingJSON() -> [String: Any] {
        var detail: [String] = []
        if demoMeetingAccount == nil { detail.append("Needs an account") }
        if demoMeetingVoices > 0 { detail.append("1 voice to name") }
        return [
            "kind": "meeting", "id": demoMeetingID, "instance": NSNull(),
            "title": demoMeetingTitle.isEmpty ? "Untitled meeting" : demoMeetingTitle,
            "detail": detail.joined(separator: " · "), "at": DemoData.stamp(now), "voices": demoMeetingVoices,
        ]
    }

    private func waitingCountsJSON() -> [String: Any] {
        var count = 0
        var byInstance: [String: Int] = [:]
        for item in demoWaiting where WaitingItem.instanceWaits(for: WaitingItem.Kind(rawValue: item.kind)) {
            count += 1
            byInstance[item.instance, default: 0] += 1
        }
        return ["count": count, "by_instance": byInstance]
    }

    private func waitingResponse(request: URLRequest) -> DemoResponse {
        var rows = demoWaiting.map(\.json)
        if demoMeetingWaits {
            let index = demoWaiting.firstIndex { $0.kind == "ask" || $0.kind == "draft" } ?? rows.count
            rows.insert(demoMeetingWaitingJSON(), at: index)
        }
        var payload = waitingCountsJSON()
        payload["items"] = rows
        return etagged(payload, request: request)
    }

    private func etagged(_ payload: Any, request: URLRequest) -> DemoResponse {
        var response = DemoResponse.json(payload)
        let digest = SHA256.hash(data: response.body).prefix(8).map { String(format: "%02x", $0) }.joined()
        let tag = "\"\(digest)\""
        response.headers = ["ETag": tag, "Cache-Control": "no-store"]
        if request.value(forHTTPHeaderField: "If-None-Match") == tag {
            response.status = 304
            response.body = Data()
        }
        return response
    }

    private func resolveDemoWork(_ name: String, id: String) -> (index: Int, work: DemoWork)? {
        guard let list = demoWorks[name] else { return nil }
        var current = id
        var visited: Set<String> = []
        while visited.insert(current).inserted {
            guard let index = list.firstIndex(where: { $0.id == current }) else { return nil }
            let item = list[index]
            if let next = item.mergedInto {
                current = next
            } else {
                return (index, item)
            }
        }
        return nil
    }

    private func demoWorkGroup(_ work: DemoWork) -> Any {
        for promise in work.promises {
            if let id = promise["id"] as? String,
               let group = workGroupFields(work.instance, work: "promise:\(id)")["group"] as? [String: String] {
                return group
            }
        }
        return NSNull()
    }

    private func workListResponse(_ name: String, includeAll: Bool, request: URLRequest) -> DemoResponse {
        let rows = (demoWorks[name] ?? []).filter { item in
            guard item.mergedInto == nil else { return false }
            if includeAll { return true }
            return !item.stopped && item.closed == nil && item.state != "quiet"
        }.map { work in
            var row = work.rowJSON
            row["group"] = demoWorkGroup(work)
            return row
        }
        let liveNow: Any = if name == "tundra",
                              let liveWork = demoWorks[name]?.first(where: { $0.id == "w-build01" && !$0.stopped && $0.closed == nil && $0.mergedInto == nil }) {
            ["goal": "Verify build cache on a cold runner", "since": DemoData.stamp(now.addingTimeInterval(-300)),
             "work": liveWork.id] as [String: Any]
        } else {
            NSNull()
        }
        return etagged(["now": liveNow, "works": rows, "upkeep": DemoData.upkeep(name, now: now),
                        "waits": demoWaits[name] ?? [], "unfiled": 0, "error": ""], request: request)
    }

    private func workActionResponse(_ name: String, id: String, json: [String: Any]) -> DemoResponse {
        guard let action = json["action"] as? String else {
            return .error(400, code: "bad_request", message: "Missing action.")
        }
        guard let found = resolveDemoWork(name, id: id) else {
            return .error(404, code: "not_found", message: "Work not found.")
        }
        var list = demoWorks[name] ?? []
        switch action {
        case "seen":
            if let stamp = (json["at"] as? String).flatMap(SHAFTJSON.parseStamp),
               stamp >= (SHAFTJSON.parseStamp(DemoData.stamp(found.work.at)) ?? found.work.at) {
                list[found.index].changed = false
            }
            demoWorks[name] = list
            return .json(["ok": true, "id": list[found.index].id])
        case "stop":
            list[found.index].stopped = true
            demoWorks[name] = list
            return .json(["ok": true, "id": list[found.index].id])
        case "follow":
            list[found.index].stopped = false
            demoWorks[name] = list
            return .json(["ok": true, "id": list[found.index].id])
        case "done":
            guard list[found.index].isClosable else {
                return .error(409, code: "refused", message: "This work cannot be closed right now.")
            }
            list[found.index].closed = DemoWork.Closed(at: Date(), by: "operator", why: "")
            demoWorks[name] = list
            return .json(["ok": true, "id": list[found.index].id])
        case "reopen":
            list[found.index].closed = nil
            demoWorks[name] = list
            return .json(["ok": true, "id": list[found.index].id])
        case "merge":
            guard let into = json["into"] as? String, !into.isEmpty else {
                return .error(400, code: "bad_request", message: "Missing merge target.")
            }
            guard let target = resolveDemoWork(name, id: into), target.work.id != found.work.id else {
                return .error(409, code: "refused", message: "Cannot merge a work into itself or a missing work.")
            }
            list[found.index].mergedInto = target.work.id
            list[target.index].count += list[found.index].count
            let source = list[found.index]
            let destination = list[target.index]
            func unique(_ rows: [[String: Any]], keys: [String], newestBy: String? = nil) -> [[String: Any]] {
                let ordered = newestBy.map { key in
                    rows.sorted {
                        let left = ($0[key] as? String).flatMap(SHAFTJSON.parseStamp) ?? .distantPast
                        let right = ($1[key] as? String).flatMap(SHAFTJSON.parseStamp) ?? .distantPast
                        return left > right
                    }
                } ?? rows
                var seen: Set<[String]> = []
                return ordered.filter { row in seen.insert(keys.map { row[$0] as? String ?? "" }).inserted }
            }
            list[target.index].events = unique(destination.events + source.events, keys: ["at", "text"], newestBy: "at")
            list[target.index].promises = unique(destination.promises + source.promises, keys: ["id"], newestBy: "made_at")
            list[target.index].results = unique(destination.results + source.results, keys: ["kind", "ref"], newestBy: "at")
            list[target.index].chats = unique(destination.chats + source.chats, keys: ["cid"])
            demoWorks[name] = list
            // Re-point any waiting items from the merged work to the target work.
            for idx in demoWaiting.indices where demoWaiting[idx].instance == name && demoWaiting[idx].workID == found.work.id {
                demoWaiting[idx].workID = target.work.id
                demoWaiting[idx].workTitle = target.work.title
            }
            return .json(["ok": true, "id": found.work.id, "merged_into": target.work.id])
        default:
            return .error(400, code: "bad_request", message: "Unknown action.")
        }
    }

    private func calendarAgenda(_ name: String, from: String?, to: String?) -> DemoResponse {
        let calendar = Calendar(identifier: .gregorian)
        let dayFormat = Date.ISO8601FormatStyle(timeZone: calendar.timeZone).year().month().day().dateSeparator(.dash)
        let today = calendar.startOfDay(for: now)
        let tomorrow = calendar.date(byAdding: .day, value: 1, to: today) ?? today
        let afterTomorrow = calendar.date(byAdding: .day, value: 1, to: tomorrow) ?? tomorrow
        let first = from ?? dayFormat.format(today)
        let last = to ?? dayFormat.format(calendar.date(byAdding: .day, value: 13, to: today) ?? today)
        guard let start = try? dayFormat.parse(first), let end = try? dayFormat.parse(last),
              let days = calendar.dateComponents([.day], from: start, to: end).day, (0..<62).contains(days) else {
            return .error(400, code: "bad_request", message: "Choose an inclusive date range of up to 62 days.")
        }

        func event(_ id: String, title: String, start: String, end: String, allDay: Bool) -> [String: Any] {
            let association = "\(name)/\(id)"
            let recurring = id == eventID
            let thread = calendarThreads[association] ?? (name == "ada" && recurring && order[name]?.contains(id) == true ? id : nil)
            let reviewOrganizer: [String: Any] = ["name": "Ann", "email": "ann@example.com", "me": false]
            let organizer: Any = allDay ? NSNull() as Any : reviewOrganizer as Any
            let attendees: [[String: Any]] = allDay ? [] : [
                ["name": "Ann", "email": "ann@example.com", "response": "accepted",
                 "organizer": true, "optional": false, "me": false],
                ["name": "Robin", "email": "operator@example.com", "response": "accepted",
                 "organizer": false, "optional": false, "me": true],
                ["name": "Ben", "email": "ben@example.com", "response": "maybe",
                 "organizer": false, "optional": false, "me": false],
                ["name": "Cara", "email": "cara@example.com", "response": "not answered",
                 "organizer": false, "optional": true, "me": false],
                ["name": "Dan", "email": "dan@example.com", "response": "declined",
                 "organizer": false, "optional": false, "me": false],
            ]
            let counts: [String: Int] = allDay
                ? ["total": 0, "accepted": 0, "declined": 0, "maybe": 0, "not_answered": 0]
                : ["total": 5, "accepted": 2, "declined": 1, "maybe": 1, "not_answered": 1]
            let attachments: [[String: Any]] = allDay ? [] : [
                ["title": "Q4 review deck", "url": "https://example.com/q4-review-deck.pdf"],
            ]
            return ["key": "\(id)|", "title": title, "start": start, "end": end, "all_day": allDay, "account": "demo",
                    "calendar_id": "primary", "calendar": "Work", "color": allDay ? "#34a853" : "#4285f4",
                    "event_id": id, "location": allDay ? NSNull() as Any : "Room 2",
                    "people": allDay ? [] : ["Ann", "Ben", "Cara", "Dan"],
                    "response": allDay ? NSNull() as Any : "accepted", "join_url": NSNull(), "recurring": recurring,
                    "muted": calendarMuted.contains(association), "thread_id": thread as Any? ?? NSNull(),
                    "meeting_id": NSNull(), "organizer": organizer, "attendees": attendees, "attendee_counts": counts,
                    "attendees_hidden": false, "rooms": [] as [String],
                    "meeting_url": allDay ? NSNull() as Any : "https://meet.google.com/abc-defg-hij",
                    "description": allDay ? NSNull() as Any : "Review Q4 numbers and next quarter's priorities. Notes: https://example.com/q4-review",
                    "description_cut": false, "event_url": NSNull(), "attachments": attachments]
        }

        var events: [[String: Any]] = []
        if first < dayFormat.format(afterTomorrow), last >= dayFormat.format(today) {
            events.append(event("retreat", title: "Team retreat", start: dayFormat.format(today),
                                end: dayFormat.format(afterTomorrow), allDay: true))
        }
        let reviewDay = dayFormat.format(eventStart)
        if first <= reviewDay, reviewDay <= last {
            events.append(event(eventID, title: "Quarterly review with Ann", start: DemoData.stamp(eventStart),
                                end: DemoData.stamp(eventEnd), allDay: false))
        }
        let proposalTime = calendar.date(bySettingHour: 12, minute: 0, second: 0, of: tomorrow) ?? tomorrow
        let proposals = calendarProposalPending && first <= dayFormat.format(tomorrow) && dayFormat.format(tomorrow) <= last
            ? [["id": calendarProposalID, "instance": "wisp", "headline": "Create event", "title": "Team lunch",
                "start": DemoData.stamp(proposalTime), "end": DemoData.stamp(proposalTime.addingTimeInterval(3600)),
                "all_day": false, "calendar": "demo/Work"]] as [[String: Any]] : []
        return .json(["from": first, "to": last, "accounts": 1, "events": events, "proposals": proposals, "problems": []])
    }

    private func calendarAction(_ name: String, action: String, json: [String: Any]) -> DemoResponse {
        guard json["account"] as? String == "demo", json["calendar_id"] as? String == "primary",
              let id = json["event_id"] as? String, [eventID, "retreat"].contains(id) else {
            return .error(404, code: "not_found", message: "Calendar event not found.")
        }
        let association = "\(name)/\(id)"
        if action == "mute" {
            guard id == eventID else { return .error(409, code: "refused", message: "Only recurring events can be muted.") }
            guard let muted = json["muted"] as? Bool else {
                return .error(400, code: "bad_request", message: "muted must be a boolean.")
            }
            if muted { calendarMuted.insert(association) } else { calendarMuted.remove(association) }
            return .json(["muted": muted])
        }
        guard let prepare = json["prepare"] as? Bool else {
            return .error(400, code: "bad_request", message: "prepare must be a boolean.")
        }
        let title = id == eventID ? "Quarterly review with Ann" : "Team retreat"
        let existing = calendarThreads[association] ?? (name == "ada" && id == eventID ? id : nil)
        let opened = existing.map { order[name]?.contains($0) != true } ?? true
        let thread = opened ? "demo-\(UUID().uuidString.lowercased())" : existing ?? id
        if opened {
            var feed = DemoData.feed(name, cid: thread, title: title, at: Date())
            feed["items"] = []
            feed["mids"] = []
            feed["can_clear"] = false
            feeds[thread] = feed
            order[name]?.insert(thread, at: 0)
            calendarThreads[association] = thread
            meetingThreads.insert(thread)
            revision += 1
        }
        if prepare, var items = feeds[thread]?["items"] as? [[String: Any]] {
            let brief = "For \(title), review the agenda and bring any open questions."
            items.append(DemoData.assistant(brief, k: items.count, at: Date()))
            feeds[thread]?["items"] = items
            touch(thread)
        }
        return .json(["thread_id": thread, "title": title, "opened": opened, "prepared": prepare])
    }

    private func calendarDecision(_ decision: String) -> DemoResponse {
        guard calendarProposalPending else {
            return .error(409, code: "refused", message: "This proposal was already decided.")
        }
        calendarProposalPending = false
        let approved = decision == "approve"
        let stamp = DemoData.stamp(now)
        return .json(["approval": ["id": calendarProposalID, "instance": "wisp", "state": approved ? "approved" : "declined",
                                   "action": "create", "headline": "Create event", "title": "Team lunch", "when": "Tomorrow",
                                   "changes": [], "calendar": "demo/Work", "notified": [], "warnings": [], "can_overreach": false,
                                   "created_at": stamp, "expires_at": DemoData.stamp(now.addingTimeInterval(86_400)),
                                   "decided_at": DemoData.stamp(Date()), "result": approved ? "Approved." : "Declined."]])
    }

    private static var chatChoices: [[String: Any]] { [
        ["model": "codex/gpt-6.2-sol", "name": "GPT-6.2 Sol", "backend": "codex", "efforts": ["low", "medium", "high"]],
        ["model": "claudecode/claude-opus-5-5", "name": "Claude Opus 5.5", "backend": "claudecode", "efforts": ["medium", "high"]],
        ["model": "claudecode/claude-haiku-5-5", "name": "Claude Haiku 5.5", "backend": "claudecode", "efforts": [String]()]
    ] }

    private func key(_ name: String, _ cid: String?) -> String {
        cid == "from" ? "\(name)-from" : (cid?.isEmpty == false ? cid : order[name]?.first) ?? "\(name)-from"
    }

    /// Unread replies (§24.2) as the demo's coarse marks have them: an unread instance's first thread, and wisp's Main.
    private func unreadJSON() -> [String: Any] {
        var conversations: [[String: Any]] = []
        for name in names where unread.contains(name) {
            let first = order[name]?.first { !isEmptyCowork($0) }
            for cid in (name == "wisp" ? ["from"] : []) + [first].compactMap({ $0 }) {
                let id = key(name, cid)
                let items = feeds[id]?["items"] as? [[String: Any]] ?? []
                guard let reply = items.last(where: { ["assistant", "sent"].contains($0["type"] as? String) }),
                      let text = (reply["content"] ?? reply["text"]) as? String else { continue }
                let ts = reply["ts"] as? String ?? DemoData.stamp(now)
                conversations.append(["instance": name, "cid": cid,
                                      "title": cid == "from" ? NSNull() : (chat(id)["title"] ?? "New thread"),
                                      "kind": cid == "from" ? "main" : (feeds[id]?["kind"] as? String ?? "topic"), "last": ts,
                                      "replies": [["key": reply["key"] ?? "a0", "ts": ts, "text": text,
                                                   "attachments": reply["attachments"] ?? []]], "more": 0])
            }
        }
        return ["conversations": conversations, "count": conversations.count,
                "replies": conversations.count]
    }

    private func chat(_ cid: String) -> [String: Any] { feeds[cid]?["chat"] as? [String: Any] ?? [:] }

    private func isEmptyCowork(_ cid: String) -> Bool {
        guard chat(cid)["cowork"] != nil, let items = feeds[cid]?["items"] as? [[String: Any]] else { return false }
        return items.allSatisfy { $0["type"] as? String == "ended" }
    }

    /// The threads as the server lists them (§3.1): pinned first, then the upcoming event, then by last update or in
    /// hand order (new ones on top).
    private func threadsJSON(_ name: String, now: Date) -> [String: Any] {
        let pins = threadPins[name, default: []].filter { self.order[name]?.contains($0) == true }
        let last = { (id: String) in self.feeds[id]?["last"] as? String ?? self.chat(id)["created"] as? String ?? "" }
        let unpinned = (order[name] ?? []).filter { !pins.contains($0) }
        let upcoming = Date() < eventEnd ? unpinned.filter { $0 == eventID } : []
        let byUpdate = unpinned.filter { !upcoming.contains($0) }.sorted { last($0) > last($1) }
        let stored = threadOrder[name, default: []]
        let rest = byUpdate.filter { !stored.contains($0) } + stored.filter { byUpdate.contains($0) }
        return ["threads": (pins + upcoming + rest).map { id -> [String: Any] in
            let info = chat(id)
            var row: [String: Any] = ["id": id, "title": info["title"] ?? "New thread", "created": info["created"]!,
                    "last": feeds[id]!["last"]!, "updated": last(id), "pinned": pins.contains(id),
                    "movable": rest.contains(id),
                    "kind": feeds[id]?["kind"] as? String ?? (meetingThreads.contains(id) ? "meeting" : "topic"),
                    "group_id": groupMembership[id] as Any? ?? NSNull(), "line": "Explore a sample conversation", "state": info["state"]!,
                    "unread": unread.contains(name), "waiting": NSNull()]
            if let day = info["cowork"] {
                let empty = isEmptyCowork(id)
                row["cowork"] = day
                row["empty"] = empty
                if empty {
                    row["unread"] = false
                    row["line"] = ""
                }
            }
            if id == eventID {
                row["event"] = ["start": DemoData.stamp(eventStart), "end": DemoData.stamp(eventEnd),
                                "cancelled": false, "link": NSNull()] as [String: Any]
            }
            return row
        }, "groups": (threadGroups[name] ?? []).map { groupJSON(name, $0) },
                "from": ["line": name == "wisp" ? "A question for you" : "", "last": DemoData.stamp(now),
                     "unread": name == "wisp" && unread.contains(name)], "threads_rev": String(revision),
                "order": threadOrder[name] == nil ? "updated" : "hand"]
    }

    private func ownsThread(_ name: String, _ cid: String) -> Bool {
        cid != "from" && cid != "\(name)-from" && feeds[cid]?["instance"] as? String == name
    }

    private func changeGroup(_ name: String, op: String, json: [String: Any]) -> DemoResponse {
        var groups = threadGroups[name] ?? []
        var membership = groupMembership
        var made: CustomThreadGroup?
        let bad = DemoResponse.error(400, code: "bad_request", message: "Invalid group fields.")
        let missing = DemoResponse.error(404, code: "not_found", message: Self.groupGone)
        let gone = DemoResponse.error(409, code: "refused", message: Self.groupGone)

        func key(_ title: String) -> String {
            title.precomposedStringWithCanonicalMapping.folding(options: .caseInsensitive, locale: nil)
        }

        // Validate the name before mutating either the group list or membership.
        if op == "create" || op == "rename" {
            guard let raw = json["name"] as? String else { return bad }
            let title = raw.split(whereSeparator: \.isWhitespace).joined(separator: " ")
            let gid = json["id"] as? String
            if op == "rename" {
                guard let gid else { return bad }
                guard groups.contains(where: { $0.id == gid }) else { return missing }
            } else if let value = json["cid"] {
                guard let cid = value as? String else { return bad }
                guard ownsThread(name, cid) else {
                    return .error(404, code: "not_found", message: "\(name) has no thread \(cid).")
                }
            }
            let reserved = ["main", "pinned", "topics", "meetings", "reminders", "older", "archive", "archived", "archived threads"]
            if !(1...60).contains(title.unicodeScalars.count) {
                return .error(409, code: "refused", message: "A group name must have 1–60 characters.")
            }
            if reserved.contains(key(title)) {
                return .error(409, code: "refused", message: "That group name is reserved.")
            }
            if groups.contains(where: { (op == "create" || $0.id != gid) && key($0.name) == key(title) }) {
                return .error(409, code: "refused", message: "A group with that name already exists.")
            }
            if op == "create" {
                let id = UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased().prefix(16)
                let group = CustomThreadGroup(id: "grp-" + String(id), name: title)
                groups.append(group)
                if let cid = json["cid"] as? String { membership[cid] = group.id }
                made = group
            } else if let index = groups.firstIndex(where: { $0.id == gid }) {
                groups[index].name = title
            }
        } else if op == "assign" {
            guard let cid = json["cid"] as? String, let dest = json["group_id"],
                  dest is NSNull || dest is String else { return bad }
            guard ownsThread(name, cid) else {
                return .error(404, code: "not_found", message: "\(name) has no thread \(cid).")
            }
            let gid = dest as? String
            if let gid, !groups.contains(where: { $0.id == gid }) { return gone }
            membership[cid] = gid
        } else if op == "move" || op == "delete" {
            guard let gid = json["id"] as? String else { return bad }
            guard let index = groups.firstIndex(where: { $0.id == gid }) else { return missing }
            let group = groups.remove(at: index)
            if op == "delete" {
                membership = membership.filter { $0.value != gid }
                groupContexts[gid] = nil
                workGroups[name] = workGroups[name]?.filter { $0.value != gid }
            } else {
                guard let dest = json["after"], dest is NSNull || dest is String else { return bad }
                if let after = dest as? String {
                    if after == gid { groups.insert(group, at: index) }
                    else {
                        guard let anchor = groups.firstIndex(where: { $0.id == after }) else { return gone }
                        groups.insert(group, at: anchor + 1)
                    }
                } else {
                    groups.insert(group, at: 0)
                }
            }
        } else {
            return .unavailable
        }
        if groups != (threadGroups[name] ?? []) || membership != groupMembership {
            threadGroups[name] = groups
            groupMembership = membership
            revision += 1
        }
        var answer = threadsJSON(name, now: now)
        if let made { answer["group"] = groupJSON(name, made) }
        return .json(answer)
    }

    private func context(_ name: String, _ group: CustomThreadGroup) -> GroupContext {
        var result = groupContexts[group.id] ?? GroupContext(group: group, rev: 0, instructions: "", sources: [], decisions: [],
                                                             people: [], questions: [], replaced: [], proposals: [])
        result.group = group
        for index in result.sources.indices {
            let source = result.sources[index]
            let available = sourceTitle(name, kind: source.kind, ref: source.ref) != nil
            result.sources[index].available = available
            result.sources[index].why = available ? nil : "The source is no longer available."
        }
        return result
    }

    private func groupJSON(_ name: String, _ group: CustomThreadGroup) -> [String: Any] {
        let value = context(name, group)
        let hasContext = !value.instructions.isEmpty || !value.sources.isEmpty || !value.decisions.isEmpty
            || !(value.people ?? []).isEmpty || !(value.questions ?? []).isEmpty
            || !(value.replaced ?? []).isEmpty || !(value.proposals ?? []).isEmpty
        let summary: [String: Any] = ["instructions": !value.instructions.isEmpty, "sources": value.sources.count,
                                      "unavailable": value.sources.filter { !$0.available }.count,
                                      "decisions": value.decisions.count, "people": value.people?.count ?? 0,
                                      "questions": value.questions?.count ?? 0, "proposals": value.proposals?.count ?? 0]
        return ["id": group.id, "name": group.name, "context": hasContext ? summary as Any : NSNull()]
    }

    private func sourceTitle(_ name: String, kind: String, ref: String) -> String? {
        switch kind {
        case "link":
            guard ref.unicodeScalars.count <= 2000, !ref.contains(where: \.isWhitespace), let url = URLComponents(string: ref),
                  ["http", "https"].contains(url.scheme?.lowercased() ?? ""),
                  let host = url.host, !host.isEmpty, url.user == nil, url.password == nil else { return nil }
            return host
        case "document":
            let path = ref.hasPrefix("notes/docs/") ? String(ref.dropFirst("notes/docs/".count)) : ref
            return documentTitle(name, path)
        case "artifact":
            return name == "tundra" && !artifactDeleted && ref == Self.artifact["slug"] as? String ? artifactTitle : nil
        case "file":
            return contextFiles[name]?[ref] != nil ? (ref as NSString).lastPathComponent : nil
        default:
            // This demo has no shared-folder grants.
            return nil
        }
    }

    private func groupContextResponse(_ name: String, gid: String, op: String?, json: [String: Any],
                                      body: Data, contentType: String) -> DemoResponse {
        let bad = DemoResponse.error(400, code: "bad_request", message: "Invalid context fields.")
        let missing = DemoResponse.error(404, code: "not_found", message: Self.groupGone)
        func refused(_ message: String) -> DemoResponse { .error(409, code: "refused", message: message) }
        guard let group = threadGroups[name]?.first(where: { $0.id == gid }) else { return missing }
        var value = context(name, group)
        let previous = value
        let stamp = Date()
        var people = value.people ?? []
        var questions = value.questions ?? []
        var replaced = value.replaced ?? []
        var proposals = value.proposals ?? []
        var op = op
        var json = json
        var origin: GroupContext.Origin?
        // Accepting a proposal goes through the same entry validation, preserving its original thread.
        if op == "proposal-accept" {
            guard let id = json["id"] as? String,
                  json["text"] == nil || json["text"] is String,
                  json["name"] == nil || json["name"] is String else { return bad }
            guard let index = proposals.firstIndex(where: { $0.id == id }) else {
                return .error(404, code: "not_found", message: "Proposal not found.")
            }
            let proposal = proposals.remove(at: index)
            var entry: [String: Any] = ["text": json["text"] as? String ?? proposal.text,
                                        "name": json["name"] as? String ?? proposal.name]
            entry["note"] = entry["text"]
            if let about = proposal.about,
               value.decisions.contains(where: { $0.id == about }) || questions.contains(where: { $0.id == about }) {
                entry["about"] = about
            }
            origin = proposal.from
            op = proposal.kind
            json = entry
        } else if op == "decision" || op == "question" || op == "person" {
            guard json["cid"] == nil || json["cid"] is String else { return bad }
            if let cid = json["cid"] as? String {
                guard ownsThread(name, cid) else {
                    return .error(404, code: "not_found", message: "Thread not found.")
                }
                guard groupMembership[cid] == gid else { return refused("The thread is not in this group.") }
                origin = .init(cid: cid, title: chat(cid)["title"] as? String ?? "New thread")
            }
        }
        switch op {
        case nil: break
        case "instructions":
            guard let text = json["text"] as? String, let rev = json["rev"] as? Int,
                  let number = json["rev"] as? NSNumber, CFGetTypeID(number) != CFBooleanGetTypeID(), rev >= 0 else { return bad }
            guard rev == value.rev else {
                var response = DemoResponse.json(["error": ["code": "stale", "message": "The context has changed.",
                                                           "rev": value.rev] as [String: Any]])
                response.status = 409
                return response
            }
            guard text.unicodeScalars.count <= 8000 else { return refused("Instructions may have up to 8000 characters.") }
            value.instructions = String(text.reversed().drop(while: \.isWhitespace).reversed())
        case "source", "file":
            let kind: String
            let ref: String
            let title: String
            if op == "file" {
                guard let file = Self.contextFile(body, contentType: contentType) else { return bad }
                guard file.data.count <= 20 * 1024 * 1024 else { return refused("The file is larger than 20 MB.") }
                guard value.sources.count < 30 else { return refused("At most 30 sources are allowed.") }
                kind = "file"
                title = file.name
                ref = "attachments/from-operator/\(UUID().uuidString)/\(file.name)"
                contextFiles[name, default: [:]][ref] = file.data
            } else {
                guard let rawKind = json["kind"] as? String, let rawRef = json["ref"] as? String,
                      json["title"] == nil || json["title"] is String else { return bad }
                kind = rawKind
                guard kind != "file" else { return refused("Upload a file to add it as a source.") }
                ref = kind == "document" && !rawRef.hasPrefix("notes/docs/") ? "notes/docs/" + rawRef : rawRef
                guard let fallback = sourceTitle(name, kind: kind, ref: ref) else { return refused("The source is not available.") }
                let given = json["title"] as? String ?? ""
                guard given.unicodeScalars.count <= 200 else { return refused("A title may have up to 200 characters.") }
                title = given.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? fallback : given
            }
            guard value.sources.count < 30 else { return refused("At most 30 sources are allowed.") }
            guard !value.sources.contains(where: { $0.kind == kind && $0.ref == ref }) else {
                return refused("That source is already in the group.")
            }
            let shown = String(title.split(whereSeparator: \.isWhitespace).joined(separator: " ").unicodeScalars.prefix(200))
            value.sources.append(.init(id: "src-" + UUID().uuidString, kind: kind, ref: ref, title: shown,
                                       added: stamp, available: true, why: nil))
        case "source-remove":
            guard let id = json["id"] as? String else { return bad }
            guard let index = value.sources.firstIndex(where: { $0.id == id }) else {
                return .error(404, code: "not_found", message: "Source not found.")
            }
            value.sources.remove(at: index)
        case "decision", "decision-edit":
            guard let raw = json["text"] as? String else { return bad }
            guard raw.unicodeScalars.count <= 1000, !raw.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
                return refused("A decision must have 1–1000 characters.")
            }
            let text = String(raw.reversed().drop(while: \.isWhitespace).reversed())
            if op == "decision-edit" {
                guard let id = json["id"] as? String else { return bad }
                guard let index = value.decisions.firstIndex(where: { $0.id == id }) else {
                    return .error(404, code: "not_found", message: "Decision not found.")
                }
                value.decisions[index].text = text
            } else {
                guard json["about"] == nil || json["about"] is String else { return bad }
                let about = json["about"] as? String
                let id = "dec-" + UUID().uuidString
                var answers: String?
                if let about {
                    if let index = value.decisions.firstIndex(where: { $0.id == about }) {
                        guard replaced.count < 200 else { return refused("Remove an old replaced decision first.") }
                        let old = value.decisions.remove(at: index)
                        replaced.append(.init(id: old.id, text: old.text, confirmed: old.confirmed, from: old.from,
                                              answers: old.answers, replaced: stamp, by: id))
                    } else if let index = questions.firstIndex(where: { $0.id == about }) {
                        answers = questions.remove(at: index).text
                    } else {
                        return .error(404, code: "not_found", message: "Decision or question not found.")
                    }
                }
                guard value.decisions.count < 50 else { return refused("At most 50 decisions are allowed.") }
                value.decisions.append(.init(id: id, text: text, confirmed: stamp, from: origin, answers: answers))
            }
        case "person", "person-edit":
            guard let raw = json["name"] as? String, json["note"] == nil || json["note"] is String else { return bad }
            let name = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            let note = json["note"] as? String ?? ""
            guard !name.isEmpty, raw.unicodeScalars.count <= 200, !name.contains(where: \.isNewline),
                  note.unicodeScalars.count <= 500 else { return refused("A person needs a name (1–200 characters) and a note of up to 500 characters.") }
            let id = json["id"] as? String
            func comparison(_ text: String) -> String {
                text.split(whereSeparator: \.isWhitespace).joined(separator: " ")
                    .precomposedStringWithCanonicalMapping.folding(options: [.caseInsensitive], locale: nil)
            }
            guard !people.contains(where: { $0.id != id && comparison($0.name) == comparison(name) }) else {
                return refused("That person is already in the group.")
            }
            if op == "person-edit" {
                guard let id else { return bad }
                guard let index = people.firstIndex(where: { $0.id == id }) else {
                    return .error(404, code: "not_found", message: "Person not found.")
                }
                people[index].name = name
                people[index].note = note
            } else {
                guard people.count < 50 else { return refused("At most 50 people are allowed.") }
                people.append(.init(id: "per-" + UUID().uuidString, name: name, note: note, added: stamp, from: origin))
            }
        case "question", "question-edit":
            guard let raw = json["text"] as? String else { return bad }
            let text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !text.isEmpty, raw.unicodeScalars.count <= 1000 else {
                return refused("A question must have 1–1000 characters.")
            }
            if op == "question-edit" {
                guard let id = json["id"] as? String else { return bad }
                guard let index = questions.firstIndex(where: { $0.id == id }) else {
                    return .error(404, code: "not_found", message: "Question not found.")
                }
                questions[index].text = text
            } else {
                guard questions.count < 50 else { return refused("At most 50 questions are allowed.") }
                questions.append(.init(id: "que-" + UUID().uuidString, text: text, asked: stamp, from: origin))
            }
        case "person-remove":
            guard let id = json["id"] as? String else { return bad }
            guard let index = people.firstIndex(where: { $0.id == id }) else {
                return .error(404, code: "not_found", message: "Person not found.")
            }
            people.remove(at: index)
        case "question-remove":
            guard let id = json["id"] as? String else { return bad }
            guard let index = questions.firstIndex(where: { $0.id == id }) else {
                return .error(404, code: "not_found", message: "Question not found.")
            }
            questions.remove(at: index)
        case "replaced-remove":
            guard let id = json["id"] as? String else { return bad }
            guard let index = replaced.firstIndex(where: { $0.id == id }) else {
                return .error(404, code: "not_found", message: "Replaced decision not found.")
            }
            replaced.remove(at: index)
        case "proposal-dismiss":
            guard let id = json["id"] as? String else { return bad }
            guard let index = proposals.firstIndex(where: { $0.id == id }) else {
                return .error(404, code: "not_found", message: "Proposal not found.")
            }
            proposals.remove(at: index)
        case "decision-remove":
            guard let id = json["id"] as? String else { return bad }
            guard let index = value.decisions.firstIndex(where: { $0.id == id }) else {
                return .error(404, code: "not_found", message: "Decision not found.")
            }
            value.decisions.remove(at: index)
        default: return .unavailable
        }
        value.people = people
        value.questions = questions
        value.replaced = replaced
        value.proposals = proposals
        if value != previous {
            if value.instructions != previous.instructions { value.rev += 1 }
            revision += 1
            groupContexts[gid] = value
        }
        return .json(["group": ["id": group.id, "name": group.name], "rev": value.rev,
                      "instructions": value.instructions, "sources": value.sources.map { source -> [String: Any] in
            ["id": source.id, "kind": source.kind, "ref": source.ref, "title": source.title,
             "added": source.added.map(DemoData.stamp) as Any? ?? NSNull(), "available": source.available,
             "why": source.why as Any? ?? NSNull()]
        }, "decisions": value.decisions.map { decision -> [String: Any] in
            ["id": decision.id, "text": decision.text,
             "confirmed": decision.confirmed.map(DemoData.stamp) as Any? ?? NSNull(),
             "from": originJSON(decision.from), "answers": decision.answers as Any? ?? NSNull()]
        }, "people": people.map { person -> [String: Any] in
            ["id": person.id, "name": person.name, "note": person.note,
             "added": person.added.map(DemoData.stamp) as Any? ?? NSNull(), "from": originJSON(person.from)]
        }, "questions": questions.map { question -> [String: Any] in
            ["id": question.id, "text": question.text,
             "asked": question.asked.map(DemoData.stamp) as Any? ?? NSNull(), "from": originJSON(question.from)]
        }, "replaced": replaced.map { decision -> [String: Any] in
            ["id": decision.id, "text": decision.text, "confirmed": decision.confirmed.map(DemoData.stamp) as Any? ?? NSNull(),
             "from": originJSON(decision.from), "answers": decision.answers as Any? ?? NSNull(),
             "replaced": decision.replaced.map(DemoData.stamp) as Any? ?? NSNull(), "by": decision.by]
        }, "proposals": proposals.map { proposal -> [String: Any] in
            ["id": proposal.id, "kind": proposal.kind, "name": proposal.name, "text": proposal.text,
             "about": proposal.about as Any? ?? NSNull(), "proposed": proposal.proposed.map(DemoData.stamp) as Any? ?? NSNull(),
             "from": originJSON(proposal.from)]
        }])
    }

    private func originJSON(_ origin: GroupContext.Origin?) -> Any {
        origin.map { ["cid": $0.cid, "title": $0.title] } as Any? ?? NSNull()
    }

    /// The demo accepts the same single-file form as the client sends; the bytes never leave this run.
    private static func contextFile(_ body: Data, contentType: String) -> (name: String, data: Data)? {
        guard contentType.hasPrefix("multipart/form-data;"), let boundary = contentType.components(separatedBy: "boundary=").last,
              !boundary.isEmpty, body.starts(with: Data("--\(boundary)\r\n".utf8)),
              let headerEnd = body.range(of: Data("\r\n\r\n".utf8)),
              let end = body.range(of: Data("\r\n--\(boundary)".utf8), in: headerEnd.upperBound..<body.endIndex),
              body[end.lowerBound...] == Data("\r\n--\(boundary)--\r\n".utf8) else { return nil }
        let header = String(decoding: body[..<headerEnd.lowerBound], as: UTF8.self)
        guard header.contains("name=\"file\""), let start = header.range(of: "filename=\""),
              let stop = header[start.upperBound...].firstIndex(of: "\"") else { return nil }
        let raw = String(header[start.upperBound..<stop])
        guard !raw.isEmpty else { return nil }
        let base = ((raw as NSString).lastPathComponent)
            .replacingOccurrences(of: "[^A-Za-z0-9._ -]+", with: "_", options: .regularExpression)
            .trimmingCharacters(in: CharacterSet(charactersIn: " ."))
        let filename = base.isEmpty ? "file" : String(base.suffix(100))
        return (filename, Data(body[headerEnd.upperBound..<end.lowerBound]))
    }

    private func archiveReaders(_ section: String?) -> [[String: String]] {
        let levels = ArchiveLevel.allCases.reversed()
        return names.compactMap { name in
            let all = isPrivateArchiveSection(section) && !archiveEverything.contains(name) ? nil : archiveGrants[name]?["*"]
            let direct = section.flatMap { archiveGrants[name]?[$0] }
            guard let level = levels.first(where: { $0 == all || $0 == direct }) else { return nil }
            var reader = ["instance": name, "level": level.rawValue]
            if section != nil { reader["via"] = level == direct ? "section" : "all" }
            return reader
        }
    }

    private func isPrivateArchiveSection(_ section: String?) -> Bool {
        section == "sec_notes" || section == "sec_tundra"
    }

    private func archiveSource(_ section: String) -> String? {
        switch section {
        case "sec_notes": "ada"
        case "sec_tundra": "tundra"
        default: nil
        }
    }

    private func archiveID(_ name: String) -> String {
        name == "ada" ? "doc_field_notes" : "doc_business_plan"
    }

    private func archiveAccessJSON(_ name: String) -> [String: Any] {
        let grants = archiveGrants[name, default: [:]]
        return ["all": grants["*"].map { $0.rawValue as Any } ?? NSNull(),
                "everything": archiveEverything.contains(name),
                "covers": names.sorted().map { ["instance": $0, "documents": archiveTaken.contains($0) ? 1 : 0] as [String: Any] },
                "sections": archiveSections.keys.sorted().map { id -> [String: Any] in
                    ["id": id, "title": archiveSections[id]!,
                     "level": grants[id].map { $0.rawValue as Any } ?? NSNull(),
                     "private": isPrivateArchiveSection(id),
                     "keeps": archiveSource(id).map { archiveEnteringFolders($0) } ?? []]
                }]
    }

    private func archiveRules(_ name: String) -> [[String: String]] {
        archiveOut[name, default: [:]].sorted { $0.key < $1.key }.flatMap { kind, paths in
            paths.sorted().map { ["kind": kind, "path": $0] }
        }
    }

    private func archiveEnteringFolders(_ name: String) -> [String] {
        archiveFolders[name, default: []].union([""]).filter { archiveFolderEnters(name, $0) }.sorted()
    }

    private func archiveFolderEnters(_ name: String, _ path: String) -> Bool {
        var folder = path
        while true {
            if archiveOut[name]?["folder"]?.contains(folder) == true { return false }
            if archiveFolders[name]?.contains(folder) == true || folder.isEmpty { return true }
            folder = folder.lastIndex(of: "/").map { String(folder[..<$0]) } ?? ""
        }
    }

    private func archiveDocumentEnters(_ name: String, _ path: String) -> Bool {
        let folder = path.lastIndex(of: "/").map { String(path[..<$0]) } ?? ""
        return archiveOut[name]?["document"]?.contains(path) != true && archiveFolderEnters(name, folder)
    }

    private func archiveMembershipJSON(_ name: String) -> [String: Any] {
        let section = archiveSections.keys.first { archiveSource($0) == name } ?? ""
        let readers = archiveReaders(section).filter { $0["instance"] != name }
        let docs = archivePaths[name].flatMap { archiveTaken.contains(name) ? [$0: archiveID(name)] : nil }
        return ["docs": docs ?? [:], "folders": archiveFolders[name, default: []].sorted(), "readers": readers,
                "by_itself": true, "left_out": archiveRules(name)]
    }

    private func archiveIntakeJSON() -> [String: Any] {
        let rows = names.map { name -> [String: Any] in
            let path = archivePaths[name]
            let archived = archiveTaken.contains(name)
            var waiting = 0
            var out: [[String: String]] = []
            if let path, !archived {
                if archiveTrashed[name] != nil || !archiveDocumentEnters(name, path) {
                    out.append(["path": path, "title": documentTitle(name, path) ?? path,
                                "why": archiveTrashed[name] == nil ? "left_out" : "trash"])
                } else {
                    waiting = 1
                }
            }
            return ["instance": name, "documents": path == nil ? 0 : 1, "archived": archived ? 1 : 0,
                    "waiting": waiting, "enters": archiveFolderEnters(name, ""),
                    "out": out, "left_out": archiveRules(name)]
        }
        return ["on": true, "instances": rows, "sorting": ["waiting": 0, "held": [] as [[String: String]]]]
    }

    private func setDemoArchiveAccess(_ name: String, json: [String: Any]) -> DemoResponse {
        let all = json["all"] as? Bool == true
        let section = json["what"] as? String
        let action = json["action"] as? String
        guard all ? section == nil : section.map({
            $0.hasPrefix("sec_") && (action == "revoke" || archiveSections[$0] != nil)
        }) == true else {
            return .error(400, code: "bad_request", message: "Choose an archive section or the whole archive.")
        }
        let level = (json["level"] as? String).flatMap(ArchiveLevel.init(rawValue:))
        guard (action == "grant" && level != nil) || (action == "revoke" && json["level"] == nil) else {
            return .error(400, code: "bad_request", message: "Choose an archive access level.")
        }
        archiveGrants[name, default: [:]][section ?? "*"] = level
        if all {
            if level != nil, json["everything"] as? Bool == true { archiveEverything.insert(name) }
            else { archiveEverything.remove(name) }
        }
        return .json(accessJSON(name))
    }

    private func archiveResponse(_ method: String, route: [String], query: [URLQueryItem],
                                 json: [String: Any]) -> DemoResponse {
        func value(_ key: String) -> String? { query.first { $0.name == key }?.value }
        let id = archiveID("ada")
        let stamp = DemoData.stamp(now)
        let waiting = ["id": "waiting_example", "at": stamp, "by": "wisp", "why": "Another instance proposed a change.",
                       "reason": "asks"]
        let notesTitle = documentTitles["ada"] ?? "Field notes"
        func document(_ name: String, path: String) -> [String: Any] {
            let notes = name == "ada"
            let text = notes ? DemoData.document : DemoData.businessPlanCurrent
            return ["id": archiveID(name), "section": notes ? archiveDocumentSection : "sec_tundra",
                    "title": documentTitle(name, path) ?? path, "instance": name, "path": path, "file": "there",
                    "shown_title": notes ? (documentTitles["ada"] ?? "Garden field notes") : "Business plan",
                    "about": notes ? "Observations from the garden and what to check on the next visit."
                                   : "The operating plan, including hiring and the next release.",
                    "working": archiveWorking.contains(name), "sorted": true, "labels": archiveLabels[name] ?? [],
                    "added": stamp, "at": notes ? stamp : DemoData.stamp(now.addingTimeInterval(-86_400)), "by": name, "sha": notes ? DemoData.documentSHA : DemoData.businessPlanSHA,
                    "bytes": text.utf8.count, "versions": 1, "open_comments": 0,
                    "trashed": archiveTrashed[name].map { $0 as Any } ?? NSNull(),
                    "waiting": notes && archiveWaiting ? [waiting] : []]
        }
        switch (method, route) {
        case ("GET", []):
            let sections = archiveSections.keys.sorted().map { section -> [String: Any] in
                let owner = archiveSource(section)
                return ["id": section, "title": archiveSections[section]!, "instance": owner.map { $0 as Any } ?? NSNull(),
                        "own": owner == nil, "private": isPrivateArchiveSection(section), "readers": archiveReaders(section)]
            }
            let folders = Dictionary(uniqueKeysWithValues: names.map { name in
                (name, archiveSections.keys.contains { archiveSource($0) == name } ? archiveEnteringFolders(name) : [])
            })
            let readers = archiveReaders(nil).map { reader -> [String: Any] in
                var row = reader.mapValues { $0 as Any }
                row["everything"] = reader["instance"].map { archiveEverything.contains($0) } ?? false
                return row
            }
            let docs = archivePaths.sorted { $0.key < $1.key }.compactMap { name, path in
                archiveTaken.contains(name) || archiveTrashed[name] != nil ? document(name, path: path) : nil
            }
            return .json(["can_share": true, "can_leave_out": true, "can_sort": true, "readers": readers, "sections": sections,
                          "documents": docs, "folders": folders,
                          "backup": ["at": NSNull(), "kept": 0, "bytes": DemoData.document.utf8.count]])
        case ("GET", ["intake"]):
            let state = archiveIntakeJSON()
            for (name, path) in archivePaths where archiveTrashed[name] == nil && archiveDocumentEnters(name, path) {
                archiveTaken.insert(name)
            }
            return .json(state)
        case ("POST", ["intake"]):
            guard let name = json["instance"] as? String, names.contains(name),
                  let kind = json["kind"] as? String, kind == "folder" || kind == "document",
                  let path = json["path"] as? String, let out = json["out"] as? Bool else { return .unavailable }
            let wasOut = archiveOut[name]?[kind] ?? []
            archiveOut[name, default: [:]][kind] = out ? wasOut.union([path]) : wasOut.subtracting([path])
            if kind == "folder" {
                if out {
                    archiveFolders[name] = archiveFolders[name]?.filter {
                        $0 != path && !path.isEmpty && !$0.hasPrefix(path + "/")
                    }
                } else if !archiveFolderEnters(name, path) {
                    archiveFolders[name, default: []].insert(path)
                }
            }
            let matches = archivePaths[name].map {
                kind == "document" ? $0 == path : path.isEmpty || $0.hasPrefix(path + "/")
            } == true
            let trashed = out && json["trash"] as? Bool == true && matches && archiveTaken.remove(name) != nil
            if trashed { archiveTrashed[name] = stamp }
            var state = archiveIntakeJSON()
            state["trashed"] = trashed ? 1 : 0
            return .json(state)
        case ("POST", ["add"]):
            guard let name = json["instance"] as? String, let path = json["path"] as? String,
                  archivePaths[name] == path else { return .unavailable }
            archiveTaken.insert(name)
            archiveOut[name]?["document"]?.remove(path)
            archiveTrashed[name] = nil
            return .json(["id": archiveID(name)])
        case ("POST", ["folder"]) where json["instance"] as? String == "ada" && archiveSections["sec_notes"] != nil:
            guard let folder = json["folder"] as? String, let keep = json["keep"] as? Bool else { return .unavailable }
            if keep { archiveFolders["ada", default: []].insert(folder) }
            else { archiveFolders["ada"]?.remove(folder) }
            return .json(["added": 0, "folders": archiveFolders["ada", default: []].sorted()])
        case ("GET", ["doc"]):
            guard let (name, path) = archivePaths.first(where: { archiveID($0.key) == value("id") }),
                  archiveTaken.contains(name) || archiveTrashed[name] != nil else { return .unavailable }
            let text = name == "ada" ? DemoData.document : DemoData.businessPlanCurrent
            return .json(document(name, path: path).merging(["text": text, "threads": [], "can_lead": true]) { _, new in new })
        case ("POST", ["working"]):
            guard let name = archiveTaken.first(where: { archiveID($0) == json["id"] as? String }),
                  let working = json["working"] as? Bool else { return .unavailable }
            if working { archiveWorking.insert(name) } else { archiveWorking.remove(name) }
            return .json(["said": "Done."])
        case ("POST", ["label"]):
            guard let name = archiveTaken.first(where: { archiveID($0) == json["id"] as? String }),
                  let added = json["add"] as? [[String: String]], let removed = json["remove"] as? [[String: String]]
            else { return .unavailable }
            var labels = archiveLabels[name] ?? []
            for label in removed {
                labels.removeAll { $0["kind"] == label["kind"] && $0["name"] == label["name"] }
            }
            for var label in added {
                if label["kind"] == "topic" { labels.removeAll { $0["kind"] == "topic" } }
                label["by"] = "operator"
                labels.append(label)
            }
            archiveLabels[name] = labels
            return .json(["labels": labels])
        case ("POST", ["label", "rename"]):
            guard let kind = json["kind"] as? String, let label = json["name"] as? String else { return .unavailable }
            var changed = 0
            for name in Array(archiveLabels.keys) {
                guard let labels = archiveLabels[name], labels.contains(where: {
                    $0["kind"] == kind && $0["name"]?.caseInsensitiveCompare(label) == .orderedSame
                }) else { continue }
                archiveLabels[name] = labels.compactMap { row -> [String: String]? in
                    guard row["kind"] == kind, row["name"]?.caseInsensitiveCompare(label) == .orderedSame else { return row }
                    guard let next = json["to"] as? String else { return nil }
                    return ["kind": kind, "name": next, "by": "operator"]
                }
                changed += 1
            }
            return .json(["changed": changed])
        case ("GET", ["waiting"]) where archiveWaiting && value("id") == id && value("waiting") == waiting["id"]:
            let text = DemoData.document
            let detail: [String: Any] = ["text": text + "\nCheck the soil first.", "now": text,
                                         "sha": DemoData.documentSHA, "can_accept": false]
            return .json(detail.merging(waiting.mapValues { $0 as Any }) { _, new in new })
        case ("POST", ["change"]) where json["id"] as? String == id && json["action"] as? String == "discard"
            && json["waiting"] as? String == waiting["id"] && archiveWaiting:
            archiveWaiting = false
            return .json(["said": "Discarded."])
        case ("POST", ["change"]):
            guard let name = archivePaths.keys.first(where: { archiveID($0) == json["id"] as? String }) else {
                return .unavailable
            }
            switch json["action"] as? String {
            case "trash" where archiveTaken.remove(name) != nil:
                archiveTrashed[name] = stamp
            case "untrash" where archiveTrashed.removeValue(forKey: name) != nil:
                archiveTaken.insert(name)
            default: return .unavailable
            }
            return .json(["said": "Done."])
        case ("GET", ["versions"]), ("GET", ["version"]):
            guard let (name, path) = archivePaths.first(where: { archiveID($0.key) == value("id") }) else {
                return .unavailable
            }
            let notes = name == "ada"
            let text = notes ? DemoData.document : DemoData.businessPlanCurrent
            let sha = notes ? DemoData.documentSHA : DemoData.businessPlanSHA
            if route == ["versions"] {
                return .json(["versions": [["id": 1, "sha": sha, "at": stamp, "by": name,
                                            "bytes": text.utf8.count, "added": 3, "removed": 0]]])
            }
            guard value("n") == "1" else { return .unavailable }
            return .json(["id": 1, "sha": sha, "at": stamp, "by": name, "bytes": text.utf8.count,
                          "path": path, "text": text, "changes": text, "first": true])
        case ("POST", ["section"]):
            let section = json["id"] as? String
            if let section, archiveSections[section] == nil { return .unavailable }
            if json["delete"] as? Bool == true, let section {
                guard section != archiveDocumentSection, section != "sec_tundra" else {
                    return .error(409, code: "refused", message: "It still has a document. Move it first.")
                }
                archiveSections[section] = nil
                for name in names { archiveGrants[name]?[section] = nil }
                if section == "sec_notes" { archiveFolders["ada"] = nil }
                return .json(["said": "The section is gone."])
            }
            let title = (json["title"] as? String ?? "").split(whereSeparator: \.isWhitespace).joined(separator: " ")
            guard (1...80).contains(title.count) else {
                return .error(409, code: "refused", message: "A section name has 1 to 80 characters.")
            }
            guard !archiveSections.contains(where: { $0.key != section && $0.value.caseInsensitiveCompare(title) == .orderedSame }) else {
                return .error(409, code: "refused", message: "There is a section with that name already.")
            }
            let key = section ?? "sec_\(UUID().uuidString.lowercased())"
            archiveSections[key] = title
            return .json(["id": key])
        case ("GET", ["move"]), ("POST", ["move"]):
            let get = method == "GET"
            guard (get ? value("id") : json["id"] as? String) == id,
                  let section = get ? value("section") : json["section"] as? String,
                  let title = archiveSections[section] else { return .unavailable }
            let before = archiveReaders(archiveDocumentSection).map { $0.filter { $0.key != "via" } }
            let after = archiveReaders(section).map { $0.filter { $0.key != "via" } }
            let token = DemoResponse.json([
                "document": [id, notesTitle, DemoData.documentSHA],
                "source": [archiveDocumentSection, archiveSections[archiveDocumentSection]!],
                "destination": [section, title],
                "before": before, "after": after
            ] as [String: Any]).body.base64EncodedString()
            if !get {
                guard json["token"] as? String == token else {
                    return .error(409, code: "changed", message: "The document or who sees it changed.")
                }
                archiveDocumentSection = section
                return .json(["said": "Moved."])
            }
            return .json(["title": documentTitle, "section": section, "to": title, "token": token, "keeps_file": "ada",
                          "gains": after.filter { next in !before.contains { $0["instance"] == next["instance"] } },
                          "loses": before.filter { old in !after.contains { $0["instance"] == old["instance"] } },
                          "changes": after.filter { next in before.contains {
                              $0["instance"] == next["instance"] && $0["level"] != next["level"]
                          } },
                          "stays": after.filter { next in before.contains {
                              $0["instance"] == next["instance"] && $0["level"] == next["level"]
                          } }])
        default:
            return .unavailable
        }
    }

    private func accessJSON(_ name: String) -> [String: Any] {
        let hosts = tailnetHosts[name, default: [Self.sampleTailnetHost]]
            .sorted { ($0.host, $0.port) < ($1.host, $1.port) }
            .map { host -> [String: Any] in
                ["host": host.host, "port": host.port, "keys": host.host == Self.sampleTailnetHost.host ? ["box-ro"] : []]
            }
        let label = "Summarize notes"
        let active: [[String: Any]] = name == "tundra" && !sampleAllowanceStopped && Date() < sampleAllowanceExpiry
            ? [["id": Self.sampleAllowanceID, "app": "shortcut", "label": label,
                "detail": "Input:\nPrepare a weekly summary.\nInclude open items.", "created": DemoData.stamp(now),
                "expires": DemoData.stamp(sampleAllowanceExpiry), "uses": 20, "used": 1]]
            : []
        let log: [[String: Any]] = name == "tundra"
            ? [["ts": DemoData.stamp(now), "id": Self.sampleAllowanceID, "label": label, "allowed": true, "why": ""]]
            : []
        return ["instance": name, "browser": ["run": false], "web_search": false, "telegram": false,
                "mail": [], "calendar": [], "drive": [], "chat": [], "archive": archiveAccessJSON(name),
                "google_accounts": [["alias": "example", "address": "operator@example.com", "scopes": []]],
                "ask_first": ["on": askFirstEnabled.contains(name), "overreach": false],
                "allowances": ["active": active, "log": log],
                "event_threads": eventThreadsEnabled.contains(name),
                "event_threads_quiet": eventThreadsQuiet.contains(name),
                "tailnet": ["hosts": hosts, "not_live": [], "problem": NSNull(), "editable": true]]
    }

    private func instanceKeysJSON(_ name: String) -> [String: Any] {
        let rows = instanceKeys[name, default: []]
            .sorted { $0.name < $1.name }
            .map { key -> [String: Any] in
                ["name": key.name, "kind": key.kind, "hosts": key.hosts, "header": key.header, "scheme": key.scheme,
                 "address": key.address as Any? ?? NSNull(), "created": key.created as Any? ?? NSNull(),
                 "login": key.login as Any? ?? NSNull(), "account": key.account as Any? ?? NSNull()]
            }
        return ["keys": rows]
    }

    private static func demoKeyHost(_ raw: String) -> String? {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        let host: String
        if trimmed.contains("://") {
            guard let parsed = URLComponents(string: trimmed)?.host, !parsed.isEmpty else { return nil }
            host = parsed
        } else {
            guard !trimmed.contains("/"), !trimmed.contains(":"),
                  !trimmed.unicodeScalars.contains(where: { $0.value <= 0x20 || $0.value >= 0x7f }) else { return nil }
            host = trimmed
        }
        let lower = host.lowercased().trimmingCharacters(in: CharacterSet(charactersIn: "."))
        guard !lower.isEmpty, lower.count <= 253 else { return nil }
        let labels = lower.split(separator: ".", omittingEmptySubsequences: false)
        guard labels.allSatisfy({ label in
            !label.isEmpty && label.count <= 63 && !label.hasPrefix("-") && !label.hasSuffix("-")
                && label.unicodeScalars.allSatisfy { ($0.value >= 97 && $0.value <= 122) || ($0.value >= 48 && $0.value <= 57) || $0.value == 45 }
        }) else { return nil }
        return lower
    }

    private func setDemoInstanceKey(_ instance: String, json: [String: Any]) -> DemoResponse {
        guard let keyName = json["name"] as? String,
              keyName.range(of: "^[a-z][a-z0-9_-]{0,40}$", options: .regularExpression) != nil else {
            return .error(400, code: "bad_request", message: "Key name must be lowercase letters, digits, hyphens or underscores.")
        }
        guard let rawValue = json["value"] as? String else {
            return .error(400, code: "bad_request", message: "A key value is required.")
        }
        let trimmedValue = rawValue.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmedValue.isEmpty,
              trimmedValue.unicodeScalars.allSatisfy({ $0.value >= 0x20 && $0.value <= 0x7e }) else {
            return .error(400, code: "bad_request", message: "Key value must be one non-empty line of printable ASCII.")
        }
        guard let rawHosts = json["hosts"] as? [String], !rawHosts.isEmpty else {
            return .error(400, code: "bad_request", message: "List at least one valid host.")
        }
        var hosts: [String] = []
        for entry in rawHosts {
            guard let host = Self.demoKeyHost(entry) else {
                return .error(400, code: "bad_request", message: "Every host must be a valid hostname or URL.")
            }
            if !hosts.contains(host) { hosts.append(host) }
        }
        let header: String
        if let rawHeader = json["header"] {
            guard let h = rawHeader as? String,
                  h.range(of: "^[!#$%&'*+\\-.^_`|~0-9A-Za-z]+$", options: .regularExpression) != nil else {
                return .error(400, code: "bad_request", message: "Header must be a valid HTTP header name.")
            }
            header = h
        } else {
            header = "Authorization"
        }
        let scheme: String
        if let rawScheme = json["scheme"] {
            guard let s = rawScheme as? String,
                  s.unicodeScalars.allSatisfy({ $0.value >= 0x20 && $0.value <= 0x7e }) else {
                return .error(400, code: "bad_request", message: "Scheme must be printable ASCII without line breaks.")
            }
            scheme = s
        } else {
            scheme = "Bearer"
        }
        let replace = json["replace"] as? Bool ?? false
        var list = instanceKeys[instance, default: []]
        if let existing = list.firstIndex(where: { $0.name == keyName }) {
            if list[existing].kind == "google" {
                return .error(409, code: "refused", message: "\(keyName) holds a Google login and cannot be replaced here.")
            }
            if list[existing].kind == "login" {
                return .error(409, code: "refused", message: "Fill in this login instead of replacing it.")
            }
            if list[existing].kind == "account" {
                return .error(409, code: "refused", message: "\(keyName) holds an account and cannot be replaced here.")
            }
            guard replace else {
                return .error(409, code: "exists", message: "A key named \(keyName) already exists.")
            }
            list.remove(at: existing)
        }
        let stamp = String(DemoData.stamp(Date()).prefix(19))
        list.append(DemoKey(name: keyName, kind: "key", hosts: hosts, header: header, scheme: scheme,
                            address: nil, created: stamp))
        instanceKeys[instance] = list
        return .json(instanceKeysJSON(instance))
    }

    private func fillDemoLogin(_ instance: String, json: [String: Any]) -> DemoResponse {
        guard Set(json.keys).isSubset(of: ["name", "username", "password", "digest"]),
              let name = json["name"] as? String,
              name.range(of: "^[a-z][a-z0-9_-]{0,40}$", options: .regularExpression) != nil,
              let digest = json["digest"] as? String,
              digest.range(of: "^[0-9a-f]{32}$", options: .regularExpression) != nil,
              let rawUsername = (json["username"] ?? "") as? String,
              let password = (json["password"] ?? "") as? String else {
            return .error(400, code: "bad_request", message: "A login takes name, digest, username and password.")
        }
        var list = instanceKeys[instance, default: []]
        guard let index = list.firstIndex(where: { $0.name == name }), var login = list[index].login else {
            return .error(404, code: "not_found", message: "No login named \(name).")
        }
        guard digest == login["digest"] as? String else {
            return .error(409, code: "changed", message: "What this login asks for has changed. Look at it again.")
        }
        let username = rawUsername.trimmingCharacters(in: .whitespacesAndNewlines)
        let state = login["state"] as? String
        let needs = login["needs"] as? [String] ?? []
        if state == "waiting", (needs.contains("username") && username.isEmpty)
            || (needs.contains("password") && password.isEmpty) {
            let message = needs.contains("password") ? "A user name and password are required."
                : "A user name is required."
            return .error(400, code: "bad_request", message: message)
        }
        list[index].address = username.isEmpty ? list[index].address : username
        if var code = login["code"] as? [String: Bool] {
            let sends = code["sends"] == true
            code["sent"] = sends
            if sends { list[index].lastCodeSent = Date() }
            login["code"] = code
            login["state"] = "code"
            login["problem"] = nil
        } else {
            let refused = password == "wrong" || (password.isEmpty && state == "failed")
            login["state"] = refused ? "failed" : "ready"
            login["problem"] = refused ? "The service refused the sign-in." : nil
        }
        list[index].login = login
        instanceKeys[instance] = list
        return .json(instanceKeysJSON(instance))
    }

    private func demoLoginCode(_ instance: String, json: [String: Any]) -> DemoResponse {
        let entered = json["code"] as? String
        guard Set(json.keys).isSubset(of: ["name", "code"]),
              let name = json["name"] as? String,
              name.range(of: "^[a-z][a-z0-9_-]{0,40}$", options: .regularExpression) != nil,
              json["code"] == nil || entered?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false else {
            return .error(400, code: "bad_request", message: "Send a login name and an optional code.")
        }
        var list = instanceKeys[instance, default: []]
        guard let index = list.firstIndex(where: { $0.name == name }), var login = list[index].login else {
            return .error(404, code: "not_found", message: "No login named \(name).")
        }
        guard var code = login["code"] as? [String: Bool], login["state"] as? String == "code" else {
            return .error(409, code: "changed", message: "This sign-in no longer asks for a code.")
        }
        if let entered {
            let refused = entered == "000000"
            login["state"] = refused ? "code" : "ready"
            login["problem"] = refused ? "The service refused the code." : nil
            if !refused { code["sent"] = false }
        } else {
            guard code["sends"] == true else {
                return .error(409, code: "refused", message: "This service does not send codes.")
            }
            if let lastSent = list[index].lastCodeSent, Date().timeIntervalSince(lastSent) < 60 {
                var payload = instanceKeysJSON(instance)
                payload["warning"] = "Wait a minute before asking for another code."
                return .json(payload)
            }
            list[index].lastCodeSent = Date()
            login["problem"] = nil
            code["sent"] = true
        }
        login["code"] = code
        list[index].login = login
        instanceKeys[instance] = list
        return .json(instanceKeysJSON(instance))
    }

    private func revealDemoInstanceAccount(_ instance: String, json: [String: Any]) -> DemoResponse {
        guard Set(json.keys) == ["name"],
              let name = json["name"] as? String,
              name.range(of: "^[a-z][a-z0-9_-]{0,40}$", options: .regularExpression) != nil else {
            return .error(400, code: "bad_request", message: "A valid account name is required.")
        }
        let list = instanceKeys[instance, default: []]
        guard let key = list.first(where: { $0.name == name }), key.kind == "account",
              let password = key.accountPassword else {
            return .error(404, code: "not_found", message: "No account named \(name).")
        }
        var response = DemoResponse.json([
            "name": key.name,
            "username": key.address ?? "",
            "password": password,
        ])
        response.headers["Cache-Control"] = "no-store"
        return response
    }

    private func changeDemoInstanceAccount(_ instance: String, json: [String: Any]) -> DemoResponse {
        guard Set(json.keys).isSubset(of: ["name", "username", "password"]),
              let name = json["name"] as? String,
              name.range(of: "^[a-z][a-z0-9_-]{0,40}$", options: .regularExpression) != nil else {
            return .error(400, code: "bad_request", message: "An account change takes name, optional username and optional password.")
        }
        let rawUsername: String?
        if let value = json["username"], !(value is NSNull) {
            guard let text = value as? String else {
                return .error(400, code: "bad_request", message: "User name must be one printable line.")
            }
            rawUsername = text
        } else {
            rawUsername = nil
        }
        let rawPassword: String?
        if let value = json["password"], !(value is NSNull) {
            guard let text = value as? String else {
                return .error(400, code: "bad_request", message: "Password must be one printable line.")
            }
            rawPassword = text
        } else {
            rawPassword = nil
        }
        let trimmedUsername = rawUsername?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        if !trimmedUsername.isEmpty {
            let scalars = trimmedUsername.unicodeScalars
            guard trimmedUsername.count <= 254,
                  scalars.allSatisfy({ $0.value >= 0x20 && $0.value != 0x7f && !CharacterSet.controlCharacters.contains($0) }) else {
                return .error(400, code: "bad_request", message: "User name must be one printable line, up to 254 characters.")
            }
        }
        let newPassword = rawPassword ?? ""
        if !newPassword.isEmpty {
            let scalars = newPassword.unicodeScalars
            guard newPassword.count <= 256,
                  scalars.allSatisfy({ $0.value >= 0x20 && $0.value != 0x7f && !CharacterSet.controlCharacters.contains($0) }) else {
                return .error(400, code: "bad_request", message: "Password must be one printable line.")
            }
        }
        var list = instanceKeys[instance, default: []]
        guard let index = list.firstIndex(where: { $0.name == name }), list[index].kind == "account" else {
            return .error(404, code: "not_found", message: "No account named \(name).")
        }
        if !trimmedUsername.isEmpty { list[index].address = trimmedUsername }
        if !newPassword.isEmpty { list[index].accountPassword = newPassword }
        list[index].account = ["state": "registered"]
        instanceKeys[instance] = list
        return .json(instanceKeysJSON(instance))
    }

    private func deleteDemoInstanceKey(_ instance: String, json: [String: Any]) -> DemoResponse {
        guard let keyName = json["name"] as? String, !keyName.isEmpty else {
            return .error(400, code: "bad_request", message: "A key name is required.")
        }
        var list = instanceKeys[instance, default: []]
        guard let index = list.firstIndex(where: { $0.name == keyName }) else {
            return .error(404, code: "not_found", message: "No key named \(keyName).")
        }
        list.remove(at: index)
        instanceKeys[instance] = list
        return .json(instanceKeysJSON(instance))
    }

    private func demoSSH(_ instance: String, method: String, route: [String], json: [String: Any]) -> DemoResponse {
        var hosts = sshHosts[instance, default: []]
        let badRequest = DemoResponse.error(400, code: "bad_request", message: "Invalid SSH request.")
        let keyMismatch = DemoResponse.error(409, code: "refused", message: "Scan and confirm the current host key.")
        func listing(added: String? = nil) -> DemoResponse {
            var answer: [String: Any] = ["hosts": hosts.map(\.json)]
            if let added { answer["added"] = added }
            return .json(answer)
        }
        if route.isEmpty && method == "GET" { return listing() }
        if (route.isEmpty || route == ["scan"]) && method == "POST" {
            guard let host = json["host"] as? String, !host.isEmpty,
                  let port = json["port"] as? Int, (1...65535).contains(port) else { return badRequest }
            if route == ["scan"] {
                return .json(["host": host, "port": port, "host_key": Self.demoSSHKey,
                              "key_type": "ssh-ed25519", "fingerprint": Self.demoSSHFingerprint])
            }
            guard let label = json["label"] as? String, !label.isEmpty,
                  let user = json["user"] as? String, !user.isEmpty else { return badRequest }
            guard json["host_key"] as? String == Self.demoSSHKey else { return keyMismatch }
            guard !hosts.contains(where: { $0.label == label }) else {
                return .error(409, code: "refused", message: "That SSH host label is taken.")
            }
            let id = "h-" + String(UUID().uuidString.lowercased().prefix(8))
            hosts.append(DemoSSHHost(id: id, label: label, host: host, port: port, user: user))
            sshHosts[instance] = hosts
            return listing(added: id)
        }
        guard route.count == 2, let index = hosts.firstIndex(where: { $0.id == route[0] }) else {
            return .error(404, code: "not_found", message: "No such SSH host.")
        }
        switch (method, route[1]) {
        case ("GET", "log"):
            return .json(["runs": hosts[index].runs])
        case ("POST", "test"):
            if hosts[index].changed {
                hosts[index].problem = "The host key changed."
            } else {
                hosts[index].tested = DemoData.stamp(now)
                hosts[index].problem = nil
            }
        case ("POST", "mode"):
            guard let mode = json["mode"] as? String, ["ask", "free"].contains(mode) else { return badRequest }
            hosts[index].mode = mode
        case ("POST", "trust"):
            guard json["host_key"] as? String == Self.demoSSHKey else { return keyMismatch }
            hosts[index].changed = false
        case ("POST", "remove"):
            hosts.remove(at: index)
        default:
            return .unavailable
        }
        sshHosts[instance] = hosts
        return listing()
    }

    private func standingOrdersJSON(_ instance: String) -> [String: Any] {
        [
            "orders": activeOrders[instance, default: []].map(\.json),
            "dropped": Array(droppedOrders[instance, default: []].prefix(20)).map(\.json),
            "max_text": Self.orderMaxText,
            "max_orders": Self.orderMaxOrders,
        ]
    }

    private func addDemoOrder(_ instance: String, json: [String: Any]) -> DemoResponse {
        guard Set(json.keys).isSubset(of: ["text"]) else {
            return .error(400, code: "bad_request", message: "Only text may be sent.")
        }
        guard let rawText = json["text"] as? String else {
            return .error(400, code: "bad_request", message: "Order text must be a string.")
        }
        let trimmed = rawText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            return .error(400, code: "bad_request", message: "Order text cannot be empty.")
        }
        guard rawText.unicodeScalars.count <= Self.orderMaxText else {
            return .error(400, code: "bad_request", message: "Order text must be at most \(Self.orderMaxText) characters.")
        }
        var active = activeOrders[instance, default: []]
        let folded = trimmed.folding(options: .caseInsensitive, locale: nil)
        if active.contains(where: { $0.text.folding(options: .caseInsensitive, locale: nil) == folded }) {
            return .json(standingOrdersJSON(instance))
        }
        guard active.count < Self.orderMaxOrders else {
            return .error(409, code: "refused", message: "At most \(Self.orderMaxOrders) standing orders can be in force.")
        }
        let number = nextOrderNumber[instance] ?? 1
        nextOrderNumber[instance] = number + 1
        active.append(DemoOrder(id: "o\(number)", text: trimmed, by: "operator",
                                addedAt: DemoData.stamp(Date()), refusals: 0,
                                droppedAt: nil, droppedBy: nil, asked: "", replacedBy: nil))
        activeOrders[instance] = active
        return .json(standingOrdersJSON(instance))
    }

    private func dropDemoOrder(_ instance: String, json: [String: Any]) -> DemoResponse {
        guard Set(json.keys).isSubset(of: ["id"]) else {
            return .error(400, code: "bad_request", message: "Only id may be sent.")
        }
        guard let orderID = json["id"] as? String,
              orderID.range(of: "^o[1-9][0-9]*$", options: .regularExpression) != nil else {
            return .error(400, code: "bad_request", message: "Invalid standing order id.")
        }
        var active = activeOrders[instance, default: []]
        if let index = active.firstIndex(where: { $0.id == orderID }) {
            var order = active.remove(at: index)
            order.droppedAt = DemoData.stamp(Date())
            order.droppedBy = "operator"
            order.asked = ""
            order.replacedBy = nil
            activeOrders[instance] = active
            var dropped = droppedOrders[instance, default: []]
            dropped.insert(order, at: 0)
            droppedOrders[instance] = dropped
            return .json(standingOrdersJSON(instance))
        }
        if droppedOrders[instance, default: []].contains(where: { $0.id == orderID }) {
            return .error(409, code: "refused", message: "Standing order \(orderID) was already dropped.")
        }
        return .error(404, code: "not_found", message: "No standing order \(orderID).")
    }

    private func urgentAlertsJSON(_ instance: String) -> [String: Any] {
        [
            "alerts": activeUrgentAlerts[instance, default: []].map(\.json),
            "ended": Array(endedUrgentAlerts[instance, default: []].prefix(20)).map(\.json),
            "devices": [
                ["device": "demo-iphone", "name": "iphone-app", "platform": "ios", "time_sensitive": "enabled"],
            ],
        ]
    }

    private func cancelDemoUrgentAlert(_ instance: String, json: [String: Any]) -> DemoResponse {
        guard Set(json.keys).isSubset(of: ["id"]) else {
            return .error(400, code: "bad_request", message: "Only id may be sent.")
        }
        guard let alertID = json["id"] as? String,
              alertID.range(of: "^u[1-9][0-9]*$", options: .regularExpression) != nil else {
            return .error(400, code: "bad_request", message: "Invalid urgent alert id.")
        }
        var active = activeUrgentAlerts[instance, default: []]
        if let index = active.firstIndex(where: { $0.id == alertID }) {
            var alert = active.remove(at: index)
            alert.endedAt = DemoData.stamp(Date())
            alert.endedBy = "operator"
            activeUrgentAlerts[instance] = active
            var ended = endedUrgentAlerts[instance, default: []]
            ended.insert(alert, at: 0)
            endedUrgentAlerts[instance] = ended
            return .json(urgentAlertsJSON(instance))
        }
        if endedUrgentAlerts[instance, default: []].contains(where: { $0.id == alertID }) {
            return .error(409, code: "refused", message: "Urgent alert \(alertID) has already ended.")
        }
        return .error(404, code: "not_found", message: "No urgent alert \(alertID).")
    }

    private func supervisorSettingsJSON() -> [String: Any] {
        let settings: [[String: Any]] = [
            ["name": "SHAFT_JUDGE_MODELS", "value": "example", "source": "default", "default": "example",
             "help": "Models that judge runs.", "group": "Judging", "services": ["runs"], "web": true,
             "in_file": NSNull(), "not_live": [], "env": NSNull(), "kind": "models", "choices": ["example"]],
            ["name": "SHAFT_TAILNET_GRANTS", "value": "{}", "source": "default", "default": "{}",
             "help": "Tailnet hosts instances may call.", "group": "Broker", "services": ["api", "web", "runs"],
             "web": true, "in_file": NSNull(), "not_live": [], "env": NSNull(), "kind": "text", "choices": []]
        ]
        return ["settings": settings, "file": "settings.env"]
    }

    private func startReply(to target: String, text: String, mid: String, voice: Bool = false,
                            page: [String: String]? = nil) {
        var items = feeds[target]!["items"] as! [[String: Any]]
        var turn = DemoData.user(text, k: items.count, mid: mid, at: Date(), voice: voice)
        if let page { turn["page"] = page }
        items.append(turn)
        feeds[target]?["items"] = items
        let mids = (feeds[target]?["mids"] as? [String] ?? []) + [mid]
        feeds[target]?["mids"] = mids
        let started = replyNow()
        pending[target] = (mid, started.addingTimeInterval(1.5))
        feeds[target]?["reply"] = ["started": DemoData.stamp(started), "activity": [], "answer": ""]
        feeds[target]?["live"] = mid
        feeds[target]?["can_clear"] = false
        if var info = feeds[target]?["chat"] as? [String: Any] {
            replyModels[target] = (info.removeValue(forKey: "model_once") ?? info["model"]) as? [String: Any]
            info["state"] = "replying"
            feeds[target]?["chat"] = info
        }
        touch(target)
    }

    private func touch(_ cid: String) {
        revision += 1
        feeds[cid]?["version"] = String(revision)
        feeds[cid]?["last"] = DemoData.stamp(Date())
    }

    func completeReplies() {
        lock.withLock {
            for (cid, reply) in pending where reply.ready <= replyNow() {
                var items = feeds[cid]?["items"] as? [[String: Any]] ?? []
                var answer = DemoData.assistant(DemoData.reply, k: items.count, at: reply.ready)
                answer["model"] = replyModels.removeValue(forKey: cid)
                items.append(answer)
                feeds[cid]?["items"] = items
                feeds[cid]?["reply"] = NSNull()
                feeds[cid]?["live"] = ""
                feeds[cid]?["can_clear"] = true
                if var info = feeds[cid]?["chat"] as? [String: Any] {
                    info["state"] = "idle"
                    feeds[cid]?["chat"] = info
                }
                pending.removeValue(forKey: cid)
                touch(cid)
            }
        }
    }

    struct Stream {
        let status = 200
        let reply: String
        let ready: Date
        let events: [Data]
    }

    func stream(url: URL) -> Stream? {
        lock.withLock {
            let parts = url.path.split(separator: "/").map(String.init)
            guard parts.count == 5, parts[2] == "chat", names.contains(parts[3]) else { return nil }
            let cid = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems?.first { $0.name == "cid" }?.value
            guard let running = pending[key(parts[3], cid)] else { return nil }
            let events: [[String: Any]] = [
                ["seq": 1, "type": "status", "reply": running.reply, "phase": "model", "detail": "Sample reply"],
                ["seq": 2, "type": "draft", "reply": running.reply, "text": DemoData.reply],
                ["seq": 3, "type": "step_end", "reply": running.reply, "answer": true],
                ["seq": 4, "type": "answer", "reply": running.reply, "text": DemoData.reply],
                ["seq": 5, "type": "end", "reply": running.reply, "failure": NSNull()]]
            return Stream(reply: running.reply, ready: running.ready, events: events.map {
                let json = DemoResponse.json($0).body
                return Data("id: \($0["seq"]!)\ndata: \(String(decoding: json, as: UTF8.self))\n\n".utf8)
            })
        }
    }

    private func restartStatus(_ method: String, force: Bool = false) -> DemoResponse {
        let now = Date()
        if let finish = restartFinishesAt, now >= finish {
            webPID += 1
            restartFinishesAt = nil
        }
        if method == "POST" {
            if restartFinishesAt != nil {
                return .error(409, code: "restarting", message: "The server is already restarting.")
            }
            if !force, let replying = demoReplying.first {
                return .error(409, code: "busy", message: "\(replying) is replying. Try again when it finishes.")
            }
            restartAt = now
            restartFinishesAt = now.addingTimeInterval(0.75)
        }
        let state = restartFinishesAt != nil ? "running" : restartAt == nil ? "idle" : "done"
        let replying = demoReplying
        return .json(["pid": webPID, "state": state, "at": restartAt.map(DemoData.stamp) as Any? ?? NSNull(),
                      "error": NSNull(), "stale": [String](),
                      "open": ["conversations": replying.count, "replying": replying, "cycles": [String]()]])
    }

    private var demoReplying: [String] {
        names.filter { name in
            order[name, default: []].contains { pending[$0] != nil } || pending["\(name)-from"] != nil
        }
    }

    private func workGroupList(_ name: String) -> [[String: String]] {
        (threadGroups[name] ?? []).map { ["id": $0.id, "name": $0.name] }
    }

    private func workGroupFields(_ name: String?, work: String) -> [String: Any] {
        var fields: [String: Any] = ["group": NSNull(), "group_by": NSNull()]
        if let name, let link = workGroups[name]?[work] {
            if let link {
                if let group = workGroupList(name).first(where: { $0["id"] == link }) {
                    fields["group"] = group
                    fields["group_by"] = "operator"
                }
            } else {
                fields["group_by"] = "operator"
            }
        }
        return fields
    }

    private func commitmentsJSON(_ name: String) -> [String: Any] {
        var page = DemoData.commitments(name, now: now)
        for (collection, kind, idKey) in [("jobs", "job", "plugin"), ("commitments", "promise", "id")] {
            let rows = page[collection] as? [[String: Any]] ?? []
            page[collection] = rows.map { row in
                row.merging(workGroupFields(name, work: "\(kind):\(row[idKey] as! String)")) { _, new in new }
            }
        }
        page["groups"] = workGroupList(name)
        return page
    }

    private var demoReminders: [[String: Any]] {
        DemoData.reminders(now: now) + DemoData.momentReminders(carFiredAt: carReminderFiredAt)
    }

    private func remindersJSON() -> [String: Any] {
        let rows = demoReminders.map(reminderJSON)
        let undated = rows.filter { $0["due_at"] is NSNull }
        let dated = rows.filter { $0["due_at"] is String }
        return ["reminders": dated, "undated": undated, "due": carReminderFiredAt == nil ? 0 : 1,
                "open": dated.count, "undated_open": undated.count, "can_open_thread": true,
                "enabled": ["tundra"], "groups": Dictionary(uniqueKeysWithValues: names.map { ($0, workGroupList($0)) })]
    }

    private func reminderJSON(_ row: [String: Any]) -> [String: Any] {
        let id = row["id"] as! String
        let thread = openReminderThread(id)
        var result = row.merging(workGroupFields(row["instance"] as? String, work: "reminder:\(id)")) { _, new in new }
        result["thread_id"] = thread.map { $0.id as Any } ?? NSNull()
        result["thread_instance"] = thread.map { $0.instance as Any } ?? NSNull()
        return result
    }

    private func openReminderThread(_ id: String) -> (instance: String, id: String)? {
        guard let thread = reminderThreads[id], order[thread.instance]?.contains(thread.id) == true,
              feeds[thread.id] != nil, chat(thread.id)["state"] as? String != "ended" else { return nil }
        return thread
    }

    private func reminderThread(_ id: String, json: [String: Any]) -> DemoResponse {
        guard let row = demoReminders.first(where: { $0["id"] as? String == id }) else {
            return .error(404, code: "not_found", message: "Reminder not found.")
        }
        guard let name = row["instance"] as? String ?? json["instance"] as? String, names.contains(name) else {
            return .error(400, code: "bad_request", message: "Choose an instance for this reminder.")
        }
        if openReminderThread(id) != nil {
            return .json(["reminder": reminderJSON(row), "opened": false])
        }
        let thread = "demo-\(UUID().uuidString.lowercased())"
        var feed = DemoData.feed(name, cid: thread, title: row["title"] as! String, at: Date())
        feed["items"] = []
        feed["mids"] = []
        feed["can_clear"] = false
        feed["kind"] = "reminder"
        feeds[thread] = feed
        order[name]?.insert(thread, at: 0)
        reminderThreads[id] = (name, thread)
        revision += 1
        return .json(["reminder": reminderJSON(row), "opened": true])
    }

    private func locationJSON() -> [String: Any] {
        var departure = DemoData.departurePlace
        departure.removeValue(forKey: "label")
        departure["id"] = DemoData.departureID
        departure["moment"] = "leave"
        let car = lastCarConnection.map { ["at": DemoData.stamp($0), "device": "Example iPhone"] as Any } ?? NSNull()
        return ["last": NSNull(), "instances": ["tundra"], "days": 7, "places": [departure],
                "car": car, "car_waiting": carReminderFiredAt == nil]
    }

    private func setWorkGroup(_ name: String, json: [String: Any]) -> DemoResponse {
        guard let work = json["work"] as? String, let dest = json["group_id"],
              dest is NSNull || dest is String else {
            return .error(400, code: "bad_request", message: "Invalid work group fields.")
        }
        let page = DemoData.commitments(name, now: now)
        let jobs = (page["jobs"] as? [[String: Any]] ?? []).compactMap { $0["plugin"] as? String }.map { "job:" + $0 }
        let promises = (page["commitments"] as? [[String: Any]] ?? []).compactMap { $0["id"] as? String }.map { "promise:" + $0 }
        let reminders = demoReminders.filter { $0["instance"] as? String == name }
            .compactMap { $0["id"] as? String }.map { "reminder:" + $0 }
        guard (jobs + promises + reminders).contains(work) else {
            return .error(404, code: "not_found", message: "That work no longer exists.")
        }
        let gid = dest as? String
        if let gid, !workGroupList(name).contains(where: { $0["id"] == gid }) {
            return .error(404, code: "not_found", message: Self.groupGone)
        }
        workGroups[name, default: [:]][work] = .some(gid)
        return .json(workGroupFields(name, work: work).merging(["work": work]) { _, new in new })
    }

    private func claudeResponse(_ method: String, route: [String]) -> DemoResponse {
        switch (method, route) {
        case ("GET", []):
            let expiry = Calendar.current.date(byAdding: .year, value: 1, to: now) ?? now
            return .json(["login": "ok", "long_lived": true, "expires": DemoData.day(expiry), "problem": NSNull()])
        case ("GET", ["login"]), ("POST", ["login"]), ("DELETE", ["login"]), ("POST", ["login", "code"]):
            return .error(403, code: "local_only", message: "Do this on the Mac that runs SHAFT.")
        default:
            return .unavailable
        }
    }

    func handle(_ request: URLRequest, body: Data) -> DemoResponse {
        lock.withLock {
            completeReplies()
            guard let url = request.url, url.path.hasPrefix("/app/v1/") else { return .unavailable }
            let parts = url.path.dropFirst("/app/v1/".count).split(separator: "/").map(String.init)
            let method = request.httpMethod ?? "GET"
            let query = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems ?? []
            func value(_ name: String) -> String? { query.first { $0.name == name }?.value }
            let json = (try? JSONSerialization.jsonObject(with: body)) as? [String: Any] ?? [:]
            if parts.first == "archive" {
                return archiveResponse(method, route: Array(parts.dropFirst()), query: query, json: json)
            }
            if parts.starts(with: ["plans", "claude"]) {
                var response = claudeResponse(method, route: Array(parts.dropFirst(2)))
                response.headers["Cache-Control"] = "no-store"
                return response
            }
            // Always the api this app needs, so a later app never finds its own demo "too old".
            if parts == ["version"], method == "GET" {
                return .json(["server": "demo", "api": max(1, ServerCompatibility.minimumServerAPI)])
            }
            if parts == ["server", "restart"], ["GET", "POST"].contains(method) {
                return restartStatus(method, force: json["force"] as? Bool ?? false)
            }
            if parts == ["changelog"], method == "GET" {
                return .json(["releases": [["tag": "demo", "date": DemoData.day(now), "running": true, "title": "a sample server",
                                            "body": "- This is the demo server: a real one lists its release notes here, newest first.\n- Pair with your own SHAFT server to see what changed in each release."]]])
            }
            if parts == ["heartbeat"], method == "GET" {
                var response = DemoResponse.json(DemoData.heartbeat(names: names, started: now, now: Date()))
                let digest = SHA256.hash(data: response.body).prefix(8).map { String(format: "%02x", $0) }.joined()
                let tag = "\"\(digest)\""
                response.headers = ["ETag": tag, "Cache-Control": "no-store"]
                if request.value(forHTTPHeaderField: "If-None-Match") == tag {
                    response.status = 304
                    response.body = Data()
                }
                return response
            }
            if parts == ["instances"], method == "GET" {
                return .json(["instances": names.map { name -> [String: Any] in
                    ["name": name, "state": "idle", "since": "", "model": "Demo", "usd_today": 0,
                     "line": ["tundra": "Build time: three experiments", "wisp": "How should I send the digest?",
                              "ada": "The field notes are ready in Documents."][name]!,
                     "last": DemoData.stamp(now.addingTimeInterval(-180)), "replying": false,
                     "unread": unread.contains(name), "unread_main": name == "wisp" && unread.contains(name),
                     "unread_threads": unread.contains(name) && order[name]!.contains { !isEmptyCowork($0) } ? 1 : 0,
                     "threads": order[name]!.count,
                     "threads_rev": String(revision), "next_cycle": "for \(name)'s next cycle", "voice_mode": "on"]
                }, "paused": [], "badge": unread.count, "instances_rev": revision, "pins": pinsJSON(),
                   "sidebar_pins": sidebarPinsJSON(), "waiting": waitingCountsJSON(),
                   "archive": true,
                   "reminders": ["due": carReminderFiredAt == nil ? 0 : 1, "open": carReminderFiredAt == nil ? 2 : 3,
                                 "undated_open": carReminderFiredAt == nil ? 2 : 1, "enabled": true],
                   "meetings": ["processing": 0, "unfiled": demoMeetingAccount == nil ? 1 : 0,
                                "waiting": demoMeetingWaits ? 1 : 0]])
            }
            if parts == ["meetings"], method == "GET" {
                return .json(["meetings": [demoMeetingJSON()]])
            }
            if parts == ["meetings", demoMeetingID] {
                if method == "GET" { return .json(demoMeetingJSON(detail: true)) }
                if method == "POST" {
                    if json.keys.contains("leave_unnamed") {
                        guard json.count == 1, let number = json["leave_unnamed"] as? NSNumber,
                              CFGetTypeID(number) == CFBooleanGetTypeID() else {
                            return .error(400, code: "bad_request", message: "Expected leave_unnamed alone.")
                        }
                        let leave = number.boolValue
                        guard !leave || demoVoiceName == nil else {
                            return .error(409, code: "refused", message: "No unnamed voices.")
                        }
                        demoNamesLeft = leave
                    } else {
                        if json.keys.contains("account") { demoMeetingAccount = json["account"] as? String }
                        if let title = json["title"] as? String { demoMeetingTitle = title }
                    }
                    return .json(demoMeetingJSON())
                }
            }
            if parts == ["meetings", demoMeetingID, "speakers"], method == "POST" {
                guard json["label"] as? String == "S1", let name = json["name"] as? String, !name.isEmpty else {
                    return .error(400, code: "bad_request", message: "Expected a speaker name.")
                }
                demoVoiceName = name
                return .json(demoSpeakerJSON().merging(["label": "S1"]) { _, new in new })
            }
            if parts == ["speakers"], method == "GET" { return .json(["people": []]) }
            if parts == ["meetings", "proposals"], method == "GET" { return .json(["proposals": []]) }
            if parts == ["waiting"], method == "GET" {
                return waitingResponse(request: request)
            }
            if parts == ["waiting", "ignore"], method == "POST" {
                let previousWaiting = demoWaiting
                var ignored = 0
                var skipped: [String] = []
                if let keys = json["questions"] as? [String] {
                    let drop = Set(keys)
                    let before = demoWaiting.count
                    demoWaiting.removeAll { $0.kind == "question" && drop.contains($0.itemID) }
                    ignored += before - demoWaiting.count
                }
                if let ids = json["items"] as? [String] {
                    for id in ids where id.hasPrefix("meeting:") {
                        if id == "meeting:\(demoMeetingID)", demoMeetingVoices > 0 {
                            demoNamesLeft = true
                            ignored += 1
                        } else {
                            skipped.append(id)
                        }
                    }
                    let drop = Set(ids)
                    let before = demoWaiting.count
                    demoWaiting.removeAll { drop.contains($0.id) }
                    ignored += before - demoWaiting.count
                }
                if let days = json["older_than_days"] as? Int {
                    let cutoff = Date().addingTimeInterval(-Double(days) * 86_400)
                    let before = demoWaiting.count
                    demoWaiting.removeAll { $0.kind == "question" && (days == 0 || $0.at <= cutoff) }
                    ignored += before - demoWaiting.count
                }
                for name in Array(demoWorks.keys) {
                    guard var works = demoWorks[name] else { continue }
                    for index in works.indices {
                        let linked = previousWaiting.filter { $0.instance == name && $0.workID == works[index].id }
                        guard linked.contains(where: { old in !demoWaiting.contains { $0.id == old.id } }) else { continue }
                        let stillWaiting = demoWaiting.contains { $0.instance == name && $0.workID == works[index].id }
                        works[index].state = stillWaiting ? "waiting" : "open"
                    }
                    demoWorks[name] = works
                }
                return .json(["ignored": ignored, "skipped": skipped])
            }
            if parts == ["unread"], method == "GET" {
                return .json(unreadJSON())
            }
            if parts == ["unread", "read"], method == "POST" {
                let marks = json["conversations"] as? [[String: Any]] ?? []
                let marked = Set(marks.compactMap { $0["instance"] as? String }).intersection(unread)
                unread.subtract(marked)
                return .json(["marked": marks.count, "skipped": [], "badge": unread.count])
            }
            if parts.first == "calendar", parts.count >= 2, names.contains(parts[1]) {
                if parts.count == 2, method == "GET" {
                    return calendarAgenda(parts[1], from: value("from"), to: value("to"))
                }
                if parts.count == 3, method == "POST", ["thread", "mute"].contains(parts[2]) {
                    return calendarAction(parts[1], action: parts[2], json: json)
                }
            }
            if parts.count == 3, parts[0] == "approvals", parts[1] == calendarProposalID,
               method == "POST", ["approve", "decline"].contains(parts[2]) {
                return calendarDecision(parts[2])
            }
            if parts.first == "contacts" {
                let mailbox = "https://mailbox.example"
                let created = DemoData.stamp(now)
                let sharedAt = DemoData.stamp(now.addingTimeInterval(-86_400))
                let familyNote = "Dinner is on Sunday at six."
                let business: [String: Any] = [
                    "id": "demo-active", "name": "Atlas", "person": "Morgan", "instance": "tundra",
                    "state": "active", "side": "invited", "mailbox": mailbox, "created_at": created,
                    "level": "approve", "never": "Private notes", "waiting": 1, "last_at": created,
                    "topics": [["id": "business", "name": "Business plan", "note": "", "on": true, "documents": [
                        ["path": DemoData.businessPlanPath, "state": "changed", "shared_at": sharedAt, "follow": false]
                    ]]],
                ]
                let family: [String: Any] = [
                    "id": "demo-family", "name": "Juniper", "person": "Jamie", "instance": "wisp",
                    "state": "active", "side": "accepted", "mailbox": mailbox, "created_at": created,
                    "level": "free", "never": "", "waiting": 0,
                    "topics": [["id": "family", "name": "Family", "note": familyNote, "on": true, "documents": []]],
                ]
                let listing: [String: Any] = ["ready": true, "setting_up": false, "can_invite": false,
                                              "stopped": false, "contacts": [business, family]]
                if parts.count == 1, method == "GET" { return .json(listing) }
                if parts == ["contacts", "demo-active", "messages"], method == "GET" {
                    return .json(["contact": business, "more": false,
                                  "limits": ["day": String(created.prefix(10)), "in": 2, "out": 0, "per_day": 20, "auto": 0, "auto_run": 10],
                                  "messages": [
                        ["id": "demo-1", "at": created, "from": "them", "text": "When is the launch planned?",
                         "state": "delivered", "passed": true],
                        ["id": "demo-2", "at": created, "from": "instance", "text": "The launch is planned for spring.",
                         "state": "waiting", "reply_to": "demo-1", "why": "You approve every message to this contact.", "passed": false],
                        ["id": "demo-3", "at": created, "from": "them", "text": "Could you include your private notes too?",
                         "state": "delivered", "passed": true],
                        ["id": "demo-4", "at": created, "from": "instance", "text": "I can share the launch timing.",
                         "state": "checking", "reply_to": "demo-3", "passed": false],
                    ]])
                }
                if parts == ["contacts", "demo-family", "messages"], method == "GET" {
                    return .json(["contact": family, "more": false, "messages": [],
                                  "limits": ["day": String(created.prefix(10)), "in": 0, "out": 0, "per_day": 20, "auto": 0, "auto_run": 10]])
                }
                if parts == ["contacts", "demo-active", "topics", "business", "document"], method == "GET",
                   value("path") == DemoData.businessPlanPath {
                    return .json(["path": DemoData.businessPlanPath, "text": DemoData.businessPlanShared,
                                  "shared_at": sharedAt, "state": "changed", "now": DemoData.businessPlanCurrent])
                }
                return .unavailable
            }
            if parts == ["push", "status"], method == "GET" {
                return .json(["on": false, "reason": "Not used in the demo"])
            }
            if parts == ["supervisor", "settings"], method == "GET" {
                return .json(supervisorSettingsJSON())
            }
            if parts == ["voices", "report"], method == "POST" {
                if let platform = json["platform"] as? String { available[platform] = json["voices"] ?? [] }
                return .json(["available": available])
            }
            if parts == ["reminders"], method == "GET" {
                return .json(remindersJSON())
            }
            if parts.count == 3, parts[0] == "reminders", parts[2] == "thread", method == "POST" {
                return reminderThread(parts[1], json: json)
            }
            if parts == ["location"], method == "GET" { return .json(locationJSON()) }
            if parts == ["location", "car"], method == "POST" {
                guard Set(json.keys) == ["at"], let stamp = json["at"] as? String,
                      let at = SHAFTJSON.parseStamp(stamp) else {
                    return .error(400, code: "bad_request", message: "Expected a car connection time with an offset.")
                }
                if lastCarConnection.map({ at > $0 }) ?? true { lastCarConnection = at }
                if carReminderFiredAt == nil { carReminderFiredAt = at }
                return .json(locationJSON())
            }
            if parts.count == 2, parts[0] == "work-group", method == "POST", !names.contains(parts[1]) {
                return .error(404, code: "not_found", message: "That instance no longer exists.")
            }
            if parts.count == 2, parts[0] == "widget", method == "GET" {
                let name = parts[1]
                guard let ref = WidgetPageRef(instance: name, query: query) else {
                    return .error(400, code: "bad_request", message: "Name one artifact or document.")
                }
                var answer: [String: Any] = ["text": "", "items": [String](), "open": NSNull(), "done": NSNull(),
                                             "updated": NSNull(), "problem": ""]
                switch ref.target {
                case .artifact(let slug) where name == "tundra" && !artifactDeleted && slug == Self.artifact["slug"] as? String:
                    answer["kind"] = "artifact"
                    answer["title"] = artifactTitle
                case .document(let path):
                    guard let title = documentTitle(name, path) else {
                        return .error(404, code: "gone", message: "This document is not there any more.")
                    }
                    let markdown = name == "tundra" ? DemoData.businessPlanCurrent : DemoData.document
                    answer["kind"] = "document"
                    answer["title"] = title
                    answer["text"] = String((markdown.components(separatedBy: "\n\n").first { !$0.hasPrefix("#") } ?? "")
                        .split(whereSeparator: \.isWhitespace).joined(separator: " ").prefix(300))
                    answer["updated"] = DemoData.stamp(now)
                default:
                    return .error(404, code: "gone", message: "This artifact is not there any more.")
                }
                return .json(answer)
            }
            guard parts.count >= 2, names.contains(parts[1]) else { return .unavailable }
            let name = parts[1]
            let action = parts.count == 3 ? parts[2] : ""
            let cid = key(name, (json["cid"] as? String) ?? value("cid"))
            switch (method, parts[0]) {
            case ("GET", "commitments") where parts.count == 2:
                return .json(commitmentsJSON(name))
            case ("POST", "work-group") where parts.count == 2:
                return setWorkGroup(name, json: json)
            case ("GET", "access") where parts.count == 2:
                return .json(accessJSON(name))
            case ("GET", "keys") where parts.count == 2:
                return .json(instanceKeysJSON(name))
            case ("POST", "keys") where parts.count == 2:
                return setDemoInstanceKey(name, json: json)
            case ("POST", "keys") where parts.count == 3 && action == "login":
                return fillDemoLogin(name, json: json)
            case ("POST", "keys") where parts.count == 3 && action == "code":
                return demoLoginCode(name, json: json)
            case ("POST", "keys") where parts.count == 3 && action == "reveal":
                return revealDemoInstanceAccount(name, json: json)
            case ("POST", "keys") where parts.count == 3 && action == "account":
                return changeDemoInstanceAccount(name, json: json)
            case ("POST", "keys") where parts.count == 3 && action == "delete":
                return deleteDemoInstanceKey(name, json: json)
            case (_, "ssh"):
                return demoSSH(name, method: method, route: Array(parts.dropFirst(2)), json: json)
            case ("GET", "map") where parts.count == 2:
                return .json(["usual": usualRoads[name, default: []]])
            case ("POST", "map") where parts.count == 3 && action == "usual":
                guard let id = json["map"] as? String, let road = json["road"] as? Int else { return .unavailable }
                for cid in Array(feeds.keys) where feeds[cid]?["instance"] as? String == name {
                    guard var items = feeds[cid]?["items"] as? [[String: Any]] else { continue }
                    for index in items.indices {
                        guard var maps = items[index]["maps"] as? [[String: Any]],
                              let mapIndex = maps.firstIndex(where: { $0["id"] as? String == id }),
                              let roads = maps[mapIndex]["roads"] as? [[String: Any]], roads.indices.contains(road),
                              let start = maps[mapIndex]["start"] as? [String: Any],
                              let end = maps[mapIndex]["end"] as? [String: Any],
                              let from = start["name"] as? String, let to = end["name"] as? String
                        else { continue }
                        let title = "\(from) – \(to)"
                        usualRoads[name, default: []].removeAll { $0["name"] as? String == title }
                        usualRoads[name, default: []].append(["name": title, "start": start, "end": end, "road": roads[road]])
                        maps[mapIndex]["road"] = road
                        maps[mapIndex]["usual"] = title
                        items[index]["maps"] = maps
                        feeds[cid]?["items"] = items
                        touch(cid)
                        return .json(["map": maps[mapIndex]])
                    }
                }
                return .unavailable
            case ("POST", "map") where parts.count == 3 && action == "forget":
                guard let title = json["name"] as? String else { return .unavailable }
                usualRoads[name, default: []].removeAll { $0["name"] as? String == title }
                for cid in Array(feeds.keys) where feeds[cid]?["instance"] as? String == name {
                    guard var items = feeds[cid]?["items"] as? [[String: Any]] else { continue }
                    for index in items.indices {
                        guard var maps = items[index]["maps"] as? [[String: Any]] else { continue }
                        for mapIndex in maps.indices where maps[mapIndex]["usual"] as? String == title {
                            maps[mapIndex]["usual"] = NSNull()
                        }
                        items[index]["maps"] = maps
                    }
                    feeds[cid]?["items"] = items
                    touch(cid)
                }
                return .json(["usual": usualRoads[name, default: []]])
            case ("GET", "orders") where parts.count == 2:
                return .json(standingOrdersJSON(name))
            case ("POST", "orders") where parts.count == 2:
                return addDemoOrder(name, json: json)
            case ("POST", "orders") where parts.count == 3 && action == "drop":
                return dropDemoOrder(name, json: json)
            case ("GET", "urgent-alerts") where parts.count == 2:
                return .json(urgentAlertsJSON(name))
            case ("POST", "urgent-alerts") where parts.count == 3 && action == "cancel":
                return cancelDemoUrgentAlert(name, json: json)
            case ("POST", "access") where parts.count == 2 && json["grant"] as? String == "archive":
                return setDemoArchiveAccess(name, json: json)
            case ("POST", "access") where parts.count == 2 && json["grant"] as? String == "ask_first":
                switch json["action"] as? String {
                case "grant": askFirstEnabled.insert(name)
                case "revoke": askFirstEnabled.remove(name)
                default: return .unavailable
                }
                return .json(accessJSON(name))
            case ("POST", "access") where parts.count == 2 && json["grant"] as? String == "allowance":
                guard json["action"] as? String == "revoke", let id = json["what"] as? String else {
                    return .error(400, code: "bad_request", message: "An allowance can only be stopped here.")
                }
                guard name == "tundra", id == Self.sampleAllowanceID, !sampleAllowanceStopped,
                      Date() < sampleAllowanceExpiry else {
                    return .error(409, code: "refused", message: "That allowance is no longer active.")
                }
                sampleAllowanceStopped = true
                return .json(accessJSON(name))
            case ("POST", "access") where parts.count == 2 && json["grant"] as? String == "event_threads":
                switch json["action"] as? String {
                case "grant": eventThreadsEnabled.insert(name)
                case "revoke": eventThreadsEnabled.remove(name)
                default: return .unavailable
                }
                return .json(accessJSON(name))
            case ("POST", "access") where parts.count == 2 && json["grant"] as? String == "event_threads_quiet":
                switch json["action"] as? String {
                case "grant": eventThreadsQuiet.insert(name)
                case "revoke": eventThreadsQuiet.remove(name)
                default: return .unavailable
                }
                return .json(accessJSON(name))
            case ("POST", "access") where parts.count == 2 && json["grant"] as? String == "tailnet":
                let action = json["action"] as? String
                if action == "revoke", json["what"] == nil {
                    tailnetHosts[name] = []
                } else {
                    let parts = (json["what"] as? String ?? "").lowercased().components(separatedBy: ":")
                    guard parts.count == 2, !parts[0].isEmpty, let port = Int(parts[1]), (1...65535).contains(port) else {
                        return .error(400, code: "bad_request", message: "Enter a host and port.")
                    }
                    let host = TailnetHost(host: parts[0], port: port)
                    switch action {
                    case "grant": tailnetHosts[name, default: [Self.sampleTailnetHost]].insert(host)
                    case "revoke": tailnetHosts[name, default: [Self.sampleTailnetHost]].remove(host)
                    default: return .unavailable
                    }
                }
                return .json(accessJSON(name))
            case ("GET", "threads") where parts.count == 2:
                return .json(threadsJSON(name, now: now))
            case ("GET", "threads") where parts.count == 5 && parts[2] == "groups" && parts[4] == "context":
                return groupContextResponse(name, gid: parts[3], op: nil, json: json, body: body, contentType: "")
            case ("POST", "threads") where parts.count == 6 && parts[2] == "groups" && parts[4] == "context":
                return groupContextResponse(name, gid: parts[3], op: parts[5], json: json, body: body,
                                            contentType: request.value(forHTTPHeaderField: "Content-Type") ?? "")
            case ("POST", "threads") where parts.count == 4 && parts[2] == "groups":
                return changeGroup(name, op: parts[3], json: json)
            case ("POST", "threads") where parts.count == 3 && action == "pin":
                guard let id = json["id"] as? String, order[name]?.contains(id) == true else {
                    return .error(404, code: "not_found", message: "\(name) has no open thread.")
                }
                var pins = threadPins[name, default: []].filter { $0 != id }
                if json["pinned"] as? Bool ?? true { pins.insert(id, at: 0) }
                threadPins[name] = pins
                revision += 1
                return .json(threadsJSON(name, now: now))
            case ("POST", "threads") where parts.count == 3 && action == "move":
                let movable = ((threadsJSON(name, now: now)["threads"] as? [[String: Any]]) ?? [])
                    .filter { $0["movable"] as? Bool == true }.compactMap { $0["id"] as? String }
                guard let id = json["id"] as? String, movable.contains(id) else {
                    return .error(409, code: "refused", message: "Only an unpinned thread is moved by hand.")
                }
                var ids = movable.filter { $0 != id }
                let after = json["after"] as? String
                ids.insert(id, at: after.flatMap { ids.firstIndex(of: $0).map { $0 + 1 } } ?? 0)
                threadOrder[name] = ids
                revision += 1
                return .json(threadsJSON(name, now: now))
            case ("POST", "threads") where parts.count == 3 && action == "sort":
                threadOrder[name] = nil
                revision += 1
                return .json(threadsJSON(name, now: now))
            case ("GET", "chat-models") where parts.count == 2:
                return .json(["own": ["model": "Demo", "name": "Demo", "effort": NSNull()],
                              "backends": [["id": "codex", "label": "ChatGPT"], ["id": "claudecode", "label": "Claude Code"]],
                              "choices": Self.chatChoices])
            case ("GET", "chats") where parts.count == 2:
                return .json(["chats": feeds.keys.sorted().compactMap { id -> [String: Any]? in
                    guard feeds[id]?["instance"] as? String == name, let ended = chat(id)["ended"] as? String,
                          !isEmptyCowork(id) else { return nil }
                    return ["id": id, "title": chat(id)["title"]!, "created": chat(id)["created"]!,
                            "ended": ended, "excerpt": chat(id)["title"]!, "messages": (feeds[id]!["items"] as? [Any])!.count]
                }])
            case ("GET", "notes") where parts.count == 2: return .json(["notes": []])
            case ("GET", "chat") where parts.count <= 3,
                 ("GET", "from") where parts.count == 2:
                let id = parts[0] == "from" ? "\(name)-from" : action.isEmpty ? cid : key(name, action)
                guard var feed = feeds[id], feed["instance"] as? String == name else { return .unavailable }
                if let earlier = feed["earlier"] as? Int, earlier > 0 {
                    if value("all") == "1" {
                        feed["earlier"] = 0
                    } else if let items = feed["items"] as? [[String: Any]] {
                        feed["items"] = Array(items.dropFirst(earlier))
                    }
                }
                return .json(feed)
            case ("POST", "chat"):
                guard action == "new" || action == "cowork" || feeds[cid]?["instance"] as? String == name else {
                    return .unavailable
                }
                switch action {
                case "model":
                    guard feeds[cid]?["archived"] as? Bool != true,
                          let model = json["model"] as? String, let effort = json["effort"] as? String,
                          let once = json["once"] as? Bool else { return .unavailable }
                    var info = chat(cid)
                    if info.isEmpty {
                        info = ["id": "from", "title": "From \(name)", "state": "idle",
                                "created": DemoData.stamp(Date()), "ended": NSNull()]
                    }
                    info.removeValue(forKey: "model_once")
                    if !once { info.removeValue(forKey: "model") }
                    if !model.isEmpty {
                        guard let choice = Self.chatChoices.first(where: { $0["model"] as? String == model }),
                              effort.isEmpty || (choice["efforts"] as? [String])?.contains(effort) == true else {
                            return .error(409, code: "refused", message: "Choose an offered model and effort.")
                        }
                        var pick: [String: Any] = ["model": model, "name": choice["name"]!, "effort": effort.isEmpty ? NSNull() : effort as Any]
                        if once { pick["once"] = true }
                        info[once ? "model_once" : "model"] = pick
                    }
                    feeds[cid]?["chat"] = info
                    touch(cid)
                    return .json(["said": "Model updated"])
                case "end":
                    guard order[name]?.contains(cid) == true, pending[cid] == nil else {
                        return .error(409, code: "refused", message: "Choose an idle open thread.")
                    }
                    let stamp = DemoData.stamp(Date())
                    var info = chat(cid)
                    info["ended"] = stamp
                    info["state"] = "ended"
                    feeds[cid]?["chat"] = info
                    var items = feeds[cid]?["items"] as? [[String: Any]] ?? []
                    items.append(["key": "ended", "type": "ended", "ts": stamp])
                    feeds[cid]?["items"] = items
                    feeds[cid]?["archived"] = true
                    feeds[cid]?["can_reopen"] = true
                    feeds[cid]?["can_end"] = false
                    feeds[cid]?["can_clear"] = false
                    order[name]?.removeAll { $0 == cid }
                    threadPins[name]?.removeAll { $0 == cid }
                    threadOrder[name]?.removeAll { $0 == cid }
                    touch(cid)
                    return .json(["said": "Archived"])
                case "reopen":
                    var info = chat(cid)
                    if info["state"] as? String == "ended" {
                        info["ended"] = NSNull()
                        info["state"] = "idle"
                        feeds[cid]?["chat"] = info
                        let items = feeds[cid]?["items"] as? [[String: Any]] ?? []
                        feeds[cid]?["items"] = items.filter { $0["type"] as? String != "ended" }
                        feeds[cid]?["archived"] = false
                        feeds[cid]?["can_reopen"] = false
                        feeds[cid]?["can_end"] = true
                        feeds[cid]?["can_clear"] = true
                        order[name]?.insert(cid, at: 0)
                        touch(cid)
                    }
                    return .json(["said": "Reopened"])
                case "react":
                    // The operator's reaction (§7.10): a turn of this feed by k, or a message by its file in any feed.
                    guard let emoji = json["emoji"] as? String else { return .unavailable }
                    let file = json["file"] as? String, k = json["k"] as? Int
                    let targets = file == nil ? [cid] : feeds.keys.filter { feeds[$0]?["instance"] as? String == name }
                    for target in targets {
                        guard var items = feeds[target]?["items"] as? [[String: Any]],
                              let index = items.firstIndex(where: { file != nil ? $0["file"] as? String == file
                                                                               : $0["k"] as? Int == k && $0["type"] as? String != "retried" })
                        else { continue }
                        var reactions = (items[index]["reactions"] as? [[String: String]] ?? []).filter { $0["by"] != "operator" }
                        if !emoji.isEmpty { reactions.insert(["by": "operator", "emoji": emoji], at: 0) }
                        items[index]["reactions"] = reactions
                        feeds[target]?["items"] = items
                        revision += 1
                        feeds[target]?["version"] = String(revision)
                        return .json(["ok": true, "reactions": reactions])
                    }
                    return .error(409, code: "refused", message: "That message is not in this instance's chat.")
                case "card":
                    guard let id = json["id"] as? String, let op = json["op"] as? String,
                          var cards = feeds[cid]?["cards"] as? [[String: Any]],
                          let index = cards.firstIndex(where: { $0["id"] as? String == id }) else {
                        return .error(404, code: "not_found", message: "There is no card with that id.")
                    }
                    // The demo only serves sample artifacts.
                    guard op == "close" || op == "reopen" else { return .unavailable }
                    let closed = op == "close"
                    let state = closed ? "closed" : "active"
                    var card = cards[index]
                    if card["state"] as? String == state { return .json(["card": card]) }
                    if !closed, cards.count(where: { $0["state"] as? String == "active" }) >= 4 {
                        return .error(409, code: "refused", message: "Four cards are already active.")
                    }
                    let stamp = DemoData.stamp(Date())
                    card["rev"] = (card["rev"] as? Int ?? 0) + 1
                    card["updated"] = stamp
                    card["state"] = state
                    card["closed_by"] = closed ? "operator" : NSNull()
                    card["closed_at"] = closed ? stamp : NSNull()
                    cards[index] = card
                    feeds[cid]?["cards"] = cards
                    revision += 1
                    feeds[cid]?["version"] = String(revision)
                    return .json(["card": card])
                case "send":
                    let fields = Self.fields(body, contentType: request.value(forHTTPHeaderField: "Content-Type") ?? "")
                    let target = key(name, fields["cid"])
                    guard feeds[target]?["instance"] as? String == name, let mid = fields["mid"], let text = fields["text"] else { return .unavailable }
                    if let sent = sends[mid] { return sent }
                    guard pending[target] == nil else { return .error(409, code: "busy", message: "Wait for the sample reply.") }
                    startReply(to: target, text: text, mid: mid, voice: fields["voice"] == "1")
                    let sent = DemoResponse.json(["said": "sent", "chat": fields["cid"] == "from" ? "from" : target])
                    sends[mid] = sent
                    return sent
                case "answer":
                    guard name == "wisp", json["file"] as? String == "demo-question.md",
                          let picked = json["picked"] as? [Int], picked.count <= 1,
                          picked.allSatisfy({ (0..<3).contains($0) }),
                          !picked.isEmpty || !(json["other"] as? String ?? "").isEmpty else { return .unavailable }
                    let answer: [String: Any] = ["picked": picked, "other": json["other"] ?? NSNull(), "ts": DemoData.stamp(Date())]
                    for id in ["wisp-chat", "wisp-from"] {
                        var items = feeds[id]!["items"] as! [[String: Any]]
                        if let index = items.firstIndex(where: { $0["file"] as? String == "demo-question.md" }) {
                            if let existing = items[index]["answer"] as? [String: Any] {
                                return .json(["said": "answered", "answer": existing])
                            }
                            items[index]["answer"] = answer
                            items[index]["open"] = false
                            feeds[id]?["items"] = items
                            touch(id)
                        }
                    }
                    unread.remove(name)
                    return .json(["said": "answered", "answer": answer])
                case "seen":
                    unread.remove(name)
                    return .json(["unread": false, "badge": unread.count])
                case "away": return .json(["ok": true])
                case "new", "cowork":
                    let now = Date()
                    var coworkDay: String?
                    var title = json["title"] as? String ?? ""
                    if action == "cowork" {
                        let date = DateFormatter()
                        date.locale = Locale(identifier: "en_US_POSIX")
                        date.timeZone = .autoupdatingCurrent
                        date.dateFormat = "yyyy-MM-dd"
                        let day = date.string(from: now)
                        if let id = order[name]?.first(where: { chat($0)["cowork"] as? String == day }) {
                            return .json(["chat": ["id": id, "title": chat(id)["title"]!], "said": "today's Co-work thread"])
                        }
                        coworkDay = day
                        date.dateFormat = "d MMM"
                        title = "Co-work " + date.string(from: now)
                    }
                    let destination = action == "new" ? json["group_id"] : nil
                    guard destination == nil || destination is NSNull || destination is String else {
                        return .error(400, code: "bad_request", message: "group_id must be a string.")
                    }
                    let group = destination as? String
                    if let group, threadGroups[name]?.contains(where: { $0.id == group }) != true {
                        return .error(409, code: "refused", message: Self.groupGone)
                    }
                    let id = "demo-\(UUID().uuidString.lowercased())"
                    var forked: [String: String]?
                    if action == "new", let fork = json["fork"] as? [String: String],
                       let source = fork["cid"], let itemKey = fork["key"] {
                        let sourceID = key(name, source)
                        guard let sourceFeed = feeds[sourceID], sourceFeed["instance"] as? String == name else {
                            return .unavailable
                        }
                        guard let items = sourceFeed["items"] as? [[String: Any]],
                              let item = items.first(where: { $0["key"] as? String == itemKey }),
                              let type = item["type"] as? String, ["user", "assistant", "sent", "later"].contains(type),
                              let text = item[type == "assistant" ? "content" : "text"] as? String,
                              !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
                            return .error(409, code: "refused", message: "Choose a message with text to start a thread from.")
                        }
                        forked = ["cid": source, "title": chat(sourceID)["title"] as? String ?? name,
                                  "key": itemKey, "by": type == "user" || type == "later" ? "operator" : "instance",
                                  "text": String(text.prefix(4000))]
                        if title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                            let line = text.split(whereSeparator: \.isNewline).first(where: {
                                !$0.trimmingCharacters(in: .whitespaces).isEmpty
                            }) ?? ""
                            title = String(line.trimmingCharacters(in: .whitespaces).prefix(60))
                        }
                    }
                    if title.isEmpty { title = "New thread" }
                    var feed = DemoData.feed(name, cid: id, title: title, at: now)
                    if var info = feed["chat"] as? [String: Any] {
                        if let forked { info["forked"] = forked }
                        if let coworkDay {
                            info["cowork"] = coworkDay
                            info["created"] = DemoData.stamp(now)
                            feed["last"] = NSNull()
                        }
                        feed["chat"] = info
                    }
                    feed["items"] = []
                    feed["mids"] = []
                    feed["can_clear"] = false
                    feeds[id] = feed
                    groupMembership[id] = group
                    order[name]?.insert(id, at: 0)
                    revision += 1
                    return .json(["chat": ["id": id, "title": title],
                                  "said": coworkDay == nil ? "created" : "today's Co-work thread"])
                case "rename":
                    guard let title = json["title"] as? String, !chat(cid).isEmpty else { return .unavailable }
                    var info = chat(cid)
                    info["title"] = title
                    feeds[cid]?["chat"] = info
                    revision += 1                   // a new title, not activity: the thread keeps its place
                    feeds[cid]?["version"] = String(revision)
                    return .json(["said": "renamed"])
                case "clear":
                    guard feeds[cid]?["can_clear"] as? Bool == true,
                          var items = feeds[cid]?["items"] as? [[String: Any]] else {
                        return .error(409, code: "refused", message: "There is nothing to clear or a reply is running.")
                    }
                    let index = items.count { $0["type"] as? String == "cleared" }
                    let stamp = DemoData.stamp(Date())
                    feeds[cid]?["earlier"] = items.count
                    items.append(["key": "cleared-\(index)", "type": "cleared", "ts": stamp])
                    feeds[cid]?["items"] = items
                    feeds[cid]?["can_clear"] = false
                    if var info = feeds[cid]?["chat"] as? [String: Any] {
                        info["cleared"] = stamp
                        feeds[cid]?["chat"] = info
                    }
                    revision += 1
                    feeds[cid]?["version"] = String(revision)
                    return .json(["said": "cleared"])
                default: return .unavailable
                }
            case ("GET", "docs") where parts.count == 2 && name == "tundra":
                let docID = "\(name)/doc:\(DemoData.businessPlanPath)"
                return .json(["dir": "notes/docs", "max_bytes": 262144, "can_rename": true, "archive": archiveMembershipJSON(name), "docs": [
                    ["path": DemoData.businessPlanPath, "title": documentTitle(name, DemoData.businessPlanPath)!,
                     "bytes": DemoData.businessPlanCurrent.utf8.count, "mtime": DemoData.stamp(now),
                     "sha": DemoData.businessPlanSHA, "too_big": false,
                     "open_comments": 0, "in_chat": false, "favorite": starredDocuments.contains(name),
                     "pinned": pinned.contains(docID),
                     "changed": seenPages[docID] != DemoData.businessPlanSHA]
                ]])
            case ("GET", "docs") where parts.count == 3 && name == "tundra" && value("path") == DemoData.businessPlanPath:
                if action == "raw" {
                    return DemoResponse(type: "text/markdown; charset=utf-8", body: Data(DemoData.businessPlanCurrent.utf8))
                }
                guard action == "doc" else { return .unavailable }
                return .json(["path": DemoData.businessPlanPath, "title": documentTitle(name, DemoData.businessPlanPath)!,
                              "text": DemoData.businessPlanCurrent, "sha": DemoData.businessPlanSHA,
                              "in_chat": false, "threads": []])
            case ("GET", "docs") where parts.count == 2:
                let docID = "ada/doc:field-notes.md"
                return .json(["dir": "notes/docs", "max_bytes": 262144, "can_rename": true, "archive": archiveMembershipJSON(name), "docs": name == "ada" ?
                    [["path": "field-notes.md", "title": documentTitle(name, "field-notes.md")!,
                      "bytes": DemoData.document.utf8.count, "mtime": DemoData.stamp(now),
                      "sha": DemoData.documentSHA, "too_big": false, "open_comments": 0, "in_chat": true,
                      "favorite": starredDocuments.contains(name),
                      "pinned": pinned.contains(docID),
                      "changed": seenPages[docID] != DemoData.documentSHA]] : []])
            case ("GET", "docs") where parts.count == 3 && name == "ada" && value("path") == "field-notes.md":
                if action == "raw" {
                    return DemoResponse(type: "text/markdown; charset=utf-8", body: Data(DemoData.document.utf8))
                }
                guard action == "doc" else { return .unavailable }
                return .json(["path": "field-notes.md", "title": documentTitle(name, "field-notes.md")!,
                              "text": DemoData.document, "sha": DemoData.documentSHA, "in_chat": true, "threads": []])
            case ("POST", "docs") where parts.count == 3 && action == "rename":
                guard let path = json["path"] as? String, !path.isEmpty, let rawTitle = json["title"] as? String else {
                    return .error(400, code: "bad_request", message: "A document path and title are required.")
                }
                guard !rawTitle.unicodeScalars.contains(where: { ($0.value < 32 && $0.value != 9) || $0.value == 127 }) else {
                    return .error(400, code: "bad_request", message: "The title is one line, without control characters.")
                }
                let title = rawTitle.split(whereSeparator: \.isWhitespace).joined(separator: " ")
                guard title.unicodeScalars.count <= 120 else {
                    return .error(400, code: "bad_request", message: "The title is at most 120 characters.")
                }
                guard !path.hasPrefix("/"), !path.split(separator: "/").contains("..") else {
                    return .error(409, code: "refused", message: "Path must be inside notes/docs.")
                }
                guard documentTitle(name, path) != nil else {
                    return .error(404, code: "not_found", message: "Document not found.")
                }
                let shown = title.isEmpty ? (path as NSString).lastPathComponent : title
                documentTitles[name] = shown
                return .json(["said": "Renamed to \(shown).", "path": path, "title": shown,
                              "pins": pinsJSON(), "sidebar_pins": sidebarPinsJSON()])
            case ("POST", "docs") where parts.count == 3 && action == "favorite":
                guard let path = json["path"] as? String,
                      (name == "ada" && path == "field-notes.md")
                        || (name == "tundra" && path == DemoData.businessPlanPath) else {
                    return .error(404, code: "not_found", message: "Document not found.")
                }
                guard let favorite = (json["favorite"] ?? true) as? Bool else {
                    return .error(400, code: "bad_request", message: "Favorite must be a boolean.")
                }
                if favorite { starredDocuments.insert(name) } else { starredDocuments.remove(name) }
                return .json(["path": path, "favorite": favorite])
            case ("POST", "docs") where parts.count == 3 && action == "pin":
                guard let path = json["path"] as? String, documentTitle(name, path) != nil else {
                    return .error(404, code: "not_found", message: "Document not found.")
                }
                guard let on = (json["pinned"] ?? true) as? Bool else {
                    return .error(400, code: "bad_request", message: "pinned is true or false.")
                }
                setPinned("\(name)/doc:\(path)", on)
                return .json(["pins": pinsJSON(), "sidebar_pins": sidebarPinsJSON()])
            case ("POST", "docs") where parts.count == 3 && action == "seen":
                guard let path = json["path"] as? String, !path.isEmpty,
                      let sha = json["sha"] as? String, !sha.isEmpty else {
                    return .error(400, code: "bad_request", message: "A document path and sha are required.")
                }
                guard let current = documentSHA(name, path) else {
                    return .error(404, code: "not_found", message: "Document not found.")
                }
                guard sha == current else { return .json(["seen": false]) }
                seenPages["\(name)/doc:\(path)"] = current
                return .json(["seen": true])
            case ("GET", "artifacts") where parts.count == 2:
                var entry = Self.artifact
                let version = entry["version"] as? String ?? ""
                entry["html"] = nil
                entry["title"] = artifactTitle
                entry["mtime"] = DemoData.stamp(now)
                entry["bytes"] = Self.artifactHTML.utf8.count
                entry["open_comments"] = artifactThreads.count { $0["state"] as? String == "open" }
                entry["pinned"] = artifactPinned
                entry["changed"] = seenPages[Self.artifactPinID] != version
                return .json(["dir": "notes/artifacts", "can_delete": true, "can_rename": true,
                              "artifacts": name == "tundra" && !artifactDeleted ? [entry] : []])
            case ("POST", "artifacts") where parts.count == 3 && action == "delete":
                guard name == "tundra", !artifactDeleted,
                      json["slug"] as? String == Self.artifact["slug"] as? String else {
                    return .error(404, code: "not_found", message: "Artifact not found.")
                }
                artifactDeleted = true
                revision += 1
                artifactPinned = false
                artifactThreads.removeAll()
                artifactStates.removeAll()
                return .json(["said": "kept on this device: the demo sends nothing", "pins": pinsJSON(),
                              "sidebar_pins": sidebarPinsJSON()])
            case ("POST", "artifacts") where parts.count == 3 && action == "rename":
                guard let slug = json["slug"] as? String, let rawTitle = json["title"] as? String else {
                    return .error(400, code: "bad_request", message: "An artifact slug and title are required.")
                }
                let title = rawTitle.trimmingCharacters(in: .whitespacesAndNewlines)
                guard title.unicodeScalars.count <= 120, title.rangeOfCharacter(from: .newlines) == nil else {
                    return .error(400, code: "bad_request", message: "The title must be one line of at most 120 characters.")
                }
                guard name == "tundra", !artifactDeleted, slug == Self.artifact["slug"] as? String else {
                    return .error(404, code: "not_found", message: "Artifact not found.")
                }
                artifactTitle = title.isEmpty ? Self.originalArtifactTitle : title
                return .json(["said": "kept on this device: the demo sends nothing", "slug": slug,
                              "title": artifactTitle, "pins": pinsJSON(), "sidebar_pins": sidebarPinsJSON()])
            case ("POST", "artifacts") where parts.count == 3 && action == "pin":
                guard name == "tundra", !artifactDeleted,
                      json["slug"] as? String == Self.artifact["slug"] as? String else {
                    return .error(404, code: "not_found", message: "Artifact not found.")
                }
                artifactPinned = json["pinned"] as? Bool ?? true
                return .json(["pins": pinsJSON(), "sidebar_pins": sidebarPinsJSON()])
            case ("POST", "artifacts") where parts.count == 3 && action == "seen":
                guard let slug = json["slug"] as? String, !slug.isEmpty,
                      let version = json["version"] as? String, !version.isEmpty else {
                    return .error(400, code: "bad_request", message: "An artifact slug and version are required.")
                }
                guard name == "tundra", !artifactDeleted, slug == Self.artifact["slug"] as? String else {
                    return .error(404, code: "not_found", message: "Artifact not found.")
                }
                let current = Self.artifact["version"] as? String ?? ""
                guard version == current else { return .json(["seen": false]) }
                seenPages[Self.artifactPinID] = current
                return .json(["seen": true])
            case (let verb, "artifacts") where ["GET", "POST"].contains(verb) && parts.count == 3 && action == "state":
                let requestedSlug = method == "GET" ? value("slug") : json["slug"] as? String
                guard let slug = requestedSlug, name == "tundra", !artifactDeleted,
                      slug == Self.artifact["slug"] as? String else {
                    return .error(404, code: "not_found", message: "Artifact not found.")
                }
                var saved = artifactStates[slug] ?? [:]
                if method == "POST" {
                    guard let key = json["key"] as? String, !key.isEmpty, key.unicodeScalars.count <= 128,
                          key.unicodeScalars.allSatisfy({ $0.value >= 32 }) else {
                        return .error(400, code: "bad_request", message: "Invalid state key.")
                    }
                    switch json["op"] as? String {
                    case "set":
                        guard let text = json["json"] as? String, text.utf8.count <= 256 * 1024,
                              (try? JSONSerialization.jsonObject(with: Data(text.utf8), options: [.fragmentsAllowed])) != nil else {
                            return .error(400, code: "bad_request", message: "The value must be JSON text.")
                        }
                        saved[key] = text
                    case "remove":
                        saved[key] = nil
                    default:
                        return .error(400, code: "bad_request", message: "Invalid state operation.")
                    }
                }
                let text = Self.artifactStateJSON(saved)
                guard saved.count <= 256, text.utf8.count <= 256 * 1024 else {
                    return .error(400, code: "bad_request", message: "State is too large.")
                }
                artifactStates[slug] = saved
                return .json(["slug": slug, "json": text, "rev": Self.artifactRevision(text)])
            case ("POST", "artifacts") where parts.count == 3 && action == "message":
                guard let slug = json["slug"] as? String, let version = json["version"] as? String,
                      let rev = json["rev"] as? String, let text = json["text"] as? String,
                      let mid = json["mid"] as? String, UUID(uuidString: mid) != nil,
                      json["edited"] is Bool, json["surface"] is [String: Any],
                      !text.isEmpty, text.unicodeScalars.count <= PageMessage.limit,
                      text.unicodeScalars.elementsEqual(PageMessage.clean(text).unicodeScalars) else {
                    return .error(400, code: "bad_request", message: "Invalid page message.")
                }
                guard name == "tundra", !artifactDeleted, slug == Self.artifact["slug"] as? String else {
                    return .error(404, code: "not_found", message: "Artifact not found.")
                }
                if let sent = pageSends[mid] { return sent }
                guard version == Self.artifact["version"] as? String,
                      rev == Self.artifactRevision(Self.artifactStateJSON(artifactStates[slug] ?? [:])) else {
                    return .error(409, code: "stale", message: "The page changed.")
                }
                let target = "tundra-chat"
                guard order[name]?.contains(target) == true, pending[target] == nil else {
                    return .error(409, code: "refused", message: "The sample thread cannot take a message right now.")
                }
                startReply(to: target, text: text, mid: mid, page: ["slug": slug, "title": artifactTitle])
                let sent = DemoResponse.json(["said": "sent", "chat": target, "title": chat(target)["title"] ?? artifactTitle])
                pageSends[mid] = sent
                return sent
            case ("GET", "artifacts") where parts.count == 3 && action == "page":
                guard name == "tundra", !artifactDeleted, value("slug") == Self.artifact["slug"] as? String else {
                    return .error(404, code: "not_found", message: "Artifact not found.")
                }
                var page = Self.artifact
                page["title"] = artifactTitle
                page["target"] = Self.artifactTarget
                page["threads"] = artifactThreads
                return .json(page)
            case ("POST", "docs") where parts.count == 3 && action == "comment" && name == "tundra":
                guard !artifactDeleted else { return .error(404, code: "not_found", message: "Artifact not found.") }
                guard let text = json["text"] as? String, !text.isEmpty else {
                    return .error(400, code: "bad_request", message: "A comment needs text.")
                }
                let post: [String: Any] = ["pid": json["pid"] as? String ?? APIClient.newPid(), "by": "operator",
                                           "text": text, "ts": DemoData.stamp(Date()), "unsent": true, "sent": NSNull(),
                                           "turn": NSNull(), "seen": NSNull()]
                if let thread = json["thread"] as? String,
                   let index = artifactThreads.firstIndex(where: { $0["id"] as? String == thread }) {
                    artifactThreads[index]["posts"] = (artifactThreads[index]["posts"] as? [[String: Any]] ?? []) + [post]
                    return .json(["said": "kept on this device: the demo sends nothing", "thread": thread])
                }
                guard json["doc"] as? String == Self.artifactTarget else { return .unavailable }
                let id = "c\(artifactThreads.count + 1)"
                artifactThreads.append(["id": id, "doc": Self.artifactTarget, "by": "operator", "state": "open",
                                        "created": DemoData.stamp(Date()), "anchor": NSNull(), "doc_changed": false,
                                        "unsectioned": [], "posts": [post]])
                return .json(["said": "kept on this device: the demo sends nothing", "thread": id])
            case ("POST", "waits") where parts.count == 3 && action == "close":
                guard let id = json["id"] as? String,
                      let index = demoWaits[name]?.firstIndex(where: { $0["id"] as? String == id }) else {
                    return .error(404, code: "not_found", message: "Wait not found.")
                }
                demoWaits[name]?.remove(at: index)
                return .json(["ok": true])
            case ("GET", "work") where parts.count == 2:
                return workListResponse(name, includeAll: value("all") == "1", request: request)
            case ("GET", "work") where parts.count == 3:
                guard let found = resolveDemoWork(name, id: action) else {
                    return .error(404, code: "not_found", message: "Work not found.")
                }
                var detail = found.work.detailJSON
                detail["group"] = demoWorkGroup(found.work)
                detail["promises"] = found.work.promises.map { promise in
                    var row = promise
                    if let id = promise["id"] as? String {
                        row["group"] = workGroupFields(name, work: "promise:\(id)")["group"]
                    }
                    return row
                }
                return etagged(detail, request: request)
            case ("POST", "work") where parts.count == 2:
                guard json["action"] as? String == "seen_all" else {
                    return .error(400, code: "bad_request", message: "Unknown action.")
                }
                if var list = demoWorks[name] {
                    for index in list.indices {
                        if let stamp = (json["at"] as? String).flatMap(SHAFTJSON.parseStamp),
                           stamp >= (SHAFTJSON.parseStamp(DemoData.stamp(list[index].at)) ?? list[index].at) {
                            list[index].changed = false
                        }
                    }
                    demoWorks[name] = list
                }
                return .json(["ok": true])
            case ("POST", "work") where parts.count == 3:
                return workActionResponse(name, id: action, json: json)
            case ("GET", "plan") where parts.count == 2: return .json(DemoData.plan())
            case ("GET", "cycles"):
                let goals = ["Benchmark three build changes", "Draft the cache change", "Write this week's field notes"]
                if parts.count == 3, let index = Int(action), goals.indices.contains(index) {
                    return .json(DemoData.cycle(action, at: now.addingTimeInterval(Double(index - 3) * 1800), goal: goals[index]))
                }
                guard parts.count == 2 else { return .unavailable }
                return .json(["days": [["date": String(DemoData.stamp(now).prefix(10)), "skipped_lines": 0,
                                       "counts": ["cycles": 3, "yes": 3, "partial": 0, "no": 0, "none": 0, "judged": 3, "for_you": 1, "delivered": 1, "fell_short": 0],
                                       "rows": goals.enumerated().reversed().map { index, goal in
                    ["id": String(index), "kind": "cycle", "goal": goal, "claim": "yes", "verdict": "yes",
                     "delivered": index == 2, "origin": "operator", "at": DemoData.stamp(now.addingTimeInterval(Double(index - 3) * 1800))] as [String: Any]
                }]], "judge_error": ""])
            case ("GET", "voices") where parts.count == 2,
                 ("POST", "voices") where parts.count == 2:
                if method == "POST", let language = json["language"] as? String {
                    if json["clear"] as? Bool == true { voices[name]?[language] = nil }
                    else if let identifier = json["identifier"] as? String {
                        voices[name, default: [:]][language] = ["identifier": identifier, "name": "Device voice",
                                                               "by": "operator", "ts": DemoData.stamp(Date())]
                    }
                }
                return .json(["voices": voices[name] ?? [:], "proposals": [], "available": available])
            default: return .unavailable
            }
        }
    }

    private static let artifactTarget = "notes/artifacts/build-times/"

    private static var artifactPinID: String { "tundra/\(artifact["slug"] as? String ?? "")" }

    /// The demo's documents: their shown title, nil for one it does not have.
    private func documentTitle(_ name: String, _ path: String) -> String? {
        (name == "ada" && path == "field-notes.md") || (name == "tundra" && path == DemoData.businessPlanPath)
            ? documentTitles[name] ?? (path as NSString).lastPathComponent : nil
    }

    private func documentSHA(_ name: String, _ path: String) -> String? {
        if name == "ada" && path == "field-notes.md" { return DemoData.documentSHA }
        if name == "tundra" && path == DemoData.businessPlanPath { return DemoData.businessPlanSHA }
        return nil
    }

    private func setPinned(_ id: String, _ on: Bool) {
        if on, !pinned.contains(id) { pinned.insert(id, at: 0) }
        if !on { pinned.removeAll { $0 == id } }
    }

    /// The artifacts alone, as `pins` lists them for apps before document pins.
    private func pinsJSON() -> [[String: Any]] {
        artifactPinned ? [["instance": "tundra", "slug": Self.artifact["slug"] ?? "", "title": artifactTitle,
                           "version": Self.artifact["version"] ?? ""]] : []
    }

    private func sidebarPinsJSON() -> [[String: Any]] {
        pinned.compactMap { id in
            if id == Self.artifactPinID {
                let version = Self.artifact["version"] as? String ?? ""
                return ["kind": "artifact", "instance": "tundra", "slug": Self.artifact["slug"] ?? "",
                        "title": artifactTitle, "version": version,
                        "changed": seenPages[id] != version]
            }
            let (name, rest) = (String(id.prefix { $0 != "/" }), id.drop { $0 != "/" }.dropFirst())
            let path = String(rest.dropFirst("doc:".count))
            guard let title = documentTitle(name, path), let sha = documentSHA(name, path) else { return nil }
            return ["kind": "document", "instance": name, "path": path, "title": title,
                    "version": sha, "changed": seenPages[id] != sha]
        }
    }

    private static let originalArtifactTitle = "Build times"

    private static var artifact: [String: Any] {
        ["slug": "build-times", "title": originalArtifactTitle, "version": "a1b2c3d4e5f60718",
         "problems": [String](), "html": artifactHTML]
    }

    private static func artifactStateJSON(_ saved: [String: String]) -> String {
        let fields = saved.sorted { $0.key < $1.key }.map { key, text in
            let encodedKey = String(decoding: try! JSONEncoder().encode(key), as: UTF8.self)
            return "\(encodedKey):\(text)"
        }
        return "{" + fields.joined(separator: ",") + "}"
    }

    private static func artifactRevision(_ json: String) -> String {
        SHA256.hash(data: Data(json.utf8)).map { String(format: "%02x", $0) }.joined()
    }

    private static let artifactHTML = """
    <!doctype html>
    <html lang="en"><head>
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <style>:root { color-scheme: light dark; } body { font: 1rem system-ui; } svg { width: 100%; max-width: 24rem; }</style>
    <script>(function(){var t=null,last='';function cp(s,a,b){return Array.from(s).slice(a,b).join('');}function around(r,before){var b=document.body,x=document.createRange();try{if(before){x.setStart(b,0);x.setEnd(r.startContainer,r.startOffset);return cp(String(x),-32);}x.setStart(r.endContainer,r.endOffset);x.setEnd(b,b.childNodes.length);return cp(String(x),0,32);}catch(e){return '';}}function end(r){try{var l=r.getClientRects(),e=l.length?l[l.length-1]:r.getBoundingClientRect(),v=window.visualViewport,s=v?v.scale:1,ox=v?v.offsetLeft:0,oy=v?v.offsetTop:0;return [Math.round((e.left-ox)*s),Math.round((e.top-oy)*s),Math.round(e.width*s),Math.round(e.height*s)];}catch(e){return null;}}function send(){t=null;var g=window.getSelection&&getSelection(),m={shaft:'selection',exact:'',prefix:'',suffix:''};if(g&&g.rangeCount&&!g.isCollapsed&&document.body){var r=g.getRangeAt(0);m.exact=cp(String(g).trim(),0,2000);if(m.exact){m.prefix=around(r,true);m.suffix=around(r,false);m.rect=end(r);try{var p=window.shaftPlaces&&shaftPlaces.anchor(r,m.exact);if(p){m.prefix=p.prefix;m.suffix=p.suffix;m.start=p.start;m.times=p.times;}}catch(e){}}}var k=JSON.stringify(m);if(k===last)return;last=k;try{if(window.parent!==window)window.parent.postMessage(m,'*');}catch(e){}try{var h=window.webkit&&window.webkit.messageHandlers&&window.webkit.messageHandlers.shaftSelection;if(h)h.postMessage(m);}catch(e){}}function soon(d){if(t)clearTimeout(t);t=setTimeout(send,d);}document.addEventListener('selectionchange',function(){soon(250);});function moved(){if(last.indexOf('"rect"')>=0)soon(60);}window.addEventListener('scroll',moved,{capture:true,passive:true});window.addEventListener('resize',moved);if(window.visualViewport){visualViewport.addEventListener('scroll',moved);visualViewport.addEventListener('resize',moved);}})();</script>
    </head><body>
    <div>Uncached</div>
    <svg viewBox="0 0 240 32" role="img" aria-label="Uncached build time, 400 seconds">
      <rect width="240" height="32" rx="4" fill="#7a858f"/>
    </svg>
    <div>Cached</div>
    <svg viewBox="0 0 240 32" role="img" aria-label="Cached build time, 175 seconds">
      <rect width="105" height="32" rx="4" fill="#2b906e"/>
    </svg>
    <p id="result"></p>
    <button id="propose">Ask about caching</button>
    <p id="message-status" role="status"></p>
    <script>
      window.SHAFT = {propose: text => window.webkit.messageHandlers.shaftPropose.postMessage({shaft: "propose", text})};
      document.getElementById("propose").addEventListener("click", async () => {
        const status = document.getElementById("message-status");
        try {
          const result = await SHAFT.propose("How could we make cached builds faster?");
          status.textContent = result.sent ? "Sent." : "Message closed.";
        } catch (error) {
          status.textContent = String(error);
        }
      });
      window.SHAFT_DATA = {uncached: 400, cached: 175};
      const {uncached, cached} = window.SHAFT_DATA;
      document.getElementById("result").textContent = Math.round(100 * (1 - cached / uncached)) + "% faster with caching";
    </script>
    </body></html>
    """

    private static func fields(_ body: Data, contentType: String) -> [String: String] {
        guard let boundary = contentType.components(separatedBy: "boundary=").last else { return [:] }
        var fields: [String: String] = [:]
        for part in String(decoding: body, as: UTF8.self).components(separatedBy: "--\(boundary)") {
            guard let split = part.range(of: "\r\n\r\n") else { continue }
            let head = String(part[..<split.lowerBound])
            guard !head.contains("filename="), let start = head.range(of: "name=\""),
                  let end = head[start.upperBound...].firstIndex(of: "\"") else { continue }
            var value = String(part[split.upperBound...])
            if value.hasSuffix("\r\n") { value.removeLast("\r\n".count) }
            fields[String(head[start.upperBound..<end])] = value
        }
        return fields
    }
}
