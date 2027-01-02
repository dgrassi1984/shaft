import CryptoKit
import Foundation

/// What the Home Screen and Lock Screen widgets draw: everything waiting for the operator, and the instances' rows.
/// One snapshot serves every widget, kept on the device so a widget still shows it when the Mac cannot be reached.
public struct WidgetSnapshot: Codable, Sendable, Equatable {
    public var fetchedAt: Date
    public var waiting: [WaitingItem]
    public var instances: [InstanceRow]
    /// The next reminder to fall due, read only while nothing waits.
    public var nextReminder: Date?

    public init(fetchedAt: Date, waiting: [WaitingItem], instances: [InstanceRow], nextReminder: Date? = nil) {
        self.fetchedAt = fetchedAt
        self.waiting = waiting
        self.instances = instances
        self.nextReminder = nextReminder
    }

    /// The instance a widget is set to: by name, or the first one when none was chosen. A chosen one that is gone
    /// (deleted, paused) is nil, not another instance under its place.
    public func instance(_ name: String?) -> InstanceRow? {
        guard let name else { return instances.first }
        return instances.first { $0.name == name }
    }

    static func nextReminder(in reminders: [Reminder], after now: Date) -> Date? {
        reminders.filter { $0.active && !$0.due }.compactMap(\.fireAt).filter { $0 > now }.min()
    }

    /// The items a widget with room for a few shows: the oldest of each kind before a second of any, a due reminder
    /// first, as it can be completed right there. In the list's own order two approvals would hide everything else.
    public func highlights(_ limit: Int) -> [WaitingItem] {
        let order: [WaitingItem.Kind?] = [.reminder, .approval, .question, .ask, .draft, .contact, .login, .ssh, .meeting, nil]
        var queues = order.map { kind in waiting.filter { $0.knownKind == kind } }
        var out: [WaitingItem] = []
        while out.count < limit, queues.contains(where: { !$0.isEmpty }) {
            for index in queues.indices where !queues[index].isEmpty && out.count < limit {
                out.append(queues[index].removeFirst())
            }
        }
        return out
    }

    /// How many items of each kind wait, in the list's order; kinds of a newer server count as "Other".
    public var waitingByKind: [(kind: WaitingItem.Kind?, count: Int)] {
        let known = WaitingItem.Kind.allCases.map { kind in (Optional(kind), waiting.count { $0.knownKind == kind }) }
        let other = (WaitingItem.Kind?.none, waiting.count { $0.knownKind == nil })
        return (known + [other]).filter { $0.1 > 0 }.map { (kind: $0.0, count: $0.1) }
    }
}

public enum WidgetContent: Sendable, Equatable {
    /// `unreachable`: the server did not answer, and the snapshot is the last one it gave.
    case snapshot(WidgetSnapshot, unreachable: Bool)
    case notPaired
    /// The server did not answer and nothing was kept from before.
    case unavailable
}

/// Reads the server for the widget extension and keeps the last answer in the extension's own files.
public struct WidgetLoader: Sendable {
    private struct Kept: Codable {
        /// The pairing the snapshot came through: another one's is never shown.
        var pairing: String
        var snapshot: WidgetSnapshot?
        /// When the snapshot was asked for, or a reminder on it completed: an answer asked for earlier is older.
        var asOf: Date?
        /// The widget push token the server has, and when it was told.
        var token: String?
        var registeredAt: Date?
        var pages: [String: KeptPage]?
    }

    private struct KeptPage: Codable {
        // Keep the time of a deletion so a late answer cannot put the page back.
        var page: WidgetPage?
        var fetchedAt: Date
        var tickFailedAt: Date?
        var tickFailedText: String?

        /// A failed tick is told by the loads right after it, unless the item is no longer open: a slow one was kept.
        func content(at now: Date, failure: WidgetPageFailure? = nil) -> WidgetPageContent {
            guard var page else { return .gone }
            if let tickFailedAt, let tickFailedText {
                page.tickFailed = abs(now.timeIntervalSince(tickFailedAt)) < 60 && page.items.contains(tickFailedText)
            }
            return .page(page, fetchedAt: fetchedAt, failure: failure)
        }
    }

    private enum PageAnswer {
        case received(WidgetPage?)
        case unpaired
        case failed(WidgetPageFailure)
    }

    let store: any CredentialStore
    let file: URL
    let session: URLSession

    public init(store: any CredentialStore, file: URL, session: URLSession = WidgetLoader.session) {
        self.store = store
        self.file = file
        self.session = session
    }

    /// The extension's loader; nil when the build lacks the shared Keychain group.
    public static func forExtension() throws -> WidgetLoader {
        let directory = try FileManager.default.url(for: .applicationSupportDirectory, in: .userDomainMask,
                                                    appropriateFor: nil, create: true)
        return WidgetLoader(store: try KeychainStore.forMainBundle(), file: directory.appending(path: "widget.json"))
    }

    /// The system ends an extension that waits long: a Mac that is off must cost seconds, not a minute.
    public static let session: URLSession = {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.timeoutIntervalForRequest = 10
        configuration.timeoutIntervalForResource = 15
        configuration.waitsForConnectivity = false
        return URLSession(configuration: configuration)
    }()

    public func load(now: Date = .now) async -> WidgetContent {
        let credential: ServerCredential
        do {
            guard let stored = try store.load() else {
                forget()
                return .notPaired
            }
            credential = stored
        } catch {
            return .unavailable         // before the first unlock after a restart the Keychain cannot be read
        }
        let client = APIClient(credential: credential, session: session)
        do {
            async let waitingAnswer = client.waiting()
            async let instancesAnswer = client.instances()
            guard case .value(let waiting, _) = try await waitingAnswer,
                  case .value(let instances, _) = try await instancesAnswer else { throw URLError(.badServerResponse) }
            var next: Date?
            if waiting.items.isEmpty, case .value(let list, _)? = try? await client.reminders() {
                next = WidgetSnapshot.nextReminder(in: list.reminders + list.undated, after: now)
            }
            let snapshot = WidgetSnapshot(fetchedAt: now, waiting: waiting.items, instances: instances.instances,
                                          nextReminder: next)
            // Paired anew while this pairing's answer was on its way: the other server's data is asked for.
            guard try store.load() == credential else { return await load() }
            var shown = snapshot
            update(credential, now: now) { kept in
                // Widgets load side by side: an answer overtaken by a newer one, or by a completed reminder, gives way.
                if let newer = kept.snapshot, let asOf = kept.asOf, asOf > now {
                    shown = newer
                } else {
                    kept.snapshot = snapshot
                    kept.asOf = now
                }
            }
            return .snapshot(shown, unreachable: false)
        } catch {
            guard (try? store.load()) == credential else { return await load() }
            if let error = APIError.from(error), error.isUnpaired {
                forget()
                return .notPaired
            }
            guard let snapshot = read(credential)?.snapshot else { return .unavailable }
            return .snapshot(snapshot, unreachable: true)
        }
    }

    /// The last snapshot, without asking the server (the widget gallery, a placeholder).
    public func keptSnapshot() -> WidgetSnapshot? {
        guard let credential = try? store.load() else { return nil }
        return read(credential)?.snapshot
    }

    public func loadPage(_ ref: WidgetPageRef, now: Date = .now) async -> WidgetPageContent {
        var requestedAt = now
        do {
            while true {
                let credential = try Self.lock.withLock {
                    let stored = try store.load()
                    if stored == nil { try? FileManager.default.removeItem(at: file) }
                    return stored
                }
                guard let credential else { return .notPaired }

                let answer: PageAnswer
                do {
                    answer = .received(try await APIClient(credential: credential, session: session).widgetPage(ref))
                } catch {
                    let error = APIError.from(error)
                    if error?.isUnpaired == true {
                        answer = .unpaired
                    } else if error?.status == 404 {
                        answer = error?.code == "gone" ? .received(nil) : .failed(.outdatedServer)
                    } else {
                        switch error {
                        case nil, .transport, .badLink, .notPaired: answer = .failed(.notReachable)
                        case .server, .http, .decoding: answer = .failed(.couldNotRead)
                        }
                    }
                }

                // Recheck the pairing under the file lock before showing or changing what it kept.
                let content = try Self.lock.withLock { () -> WidgetPageContent? in
                    guard try store.load() == credential else { return nil }
                    var kept = read(credential) ?? Kept(pairing: Self.pairing(credential))
                    var changed = prunePages(&kept, now: requestedAt)
                    let previous = kept.pages?[ref.id]
                    let content: WidgetPageContent
                    switch answer {
                    case .unpaired:
                        try? FileManager.default.removeItem(at: file)
                        return .notPaired
                    case .failed(let reason):
                        content = previous?.content(at: requestedAt, failure: reason) ?? .unavailable(reason)
                    case .received(let received):
                        if let previous, previous.fetchedAt > requestedAt {
                            content = previous.content(at: requestedAt)
                        } else {
                            let page = KeptPage(page: received, fetchedAt: requestedAt, tickFailedAt: previous?.tickFailedAt,
                                                tickFailedText: previous?.tickFailedText)
                            var pages = kept.pages ?? [:]
                            pages[ref.id] = page
                            kept.pages = pages
                            changed = true
                            content = page.content(at: requestedAt)
                        }
                    }
                    if changed { write(kept) }
                    return content
                }
                if let content { return content }
                requestedAt = .now
            }
        } catch {
            return .unavailable(.notReachable)
        }
    }

    /// Tick an open item as the widget showed it. When it fails, the next load says so.
    public func tickItem(_ ref: WidgetPageRef, text: String, rev: String, now: Date = .now) async throws {
        guard let credential = try store.load() else { throw APIError.notPaired }
        let client = APIClient(credential: credential, session: session)
        // A missing reply can still mean the server applied the tick. Send it once.
        let page: WidgetPage
        do {
            page = try await client.tickWidgetItem(ref, text: text, rev: rev)
        } catch {
            let failedAt = Date.now
            update(credential, now: failedAt) {
                $0.pages?[ref.id]?.tickFailedAt = failedAt
                $0.pages?[ref.id]?.tickFailedText = text
            }
            throw error
        }
        // Dated when it was asked for: a page asked for later is newer, even if this answer comes after it.
        update(credential, now: now) { kept in
            var pages = kept.pages ?? [:]
            if let previous = pages[ref.id], previous.fetchedAt > now { return }
            pages[ref.id] = KeptPage(page: page, fetchedAt: now)
            kept.pages = pages
        }
    }

    /// The last page, without asking the server.
    public func keptPage(_ ref: WidgetPageRef) -> WidgetPage? {
        try? Self.lock.withLock { () -> WidgetPage? in
            guard let stored = try store.load() else {
                try? FileManager.default.removeItem(at: file)
                return nil
            }
            guard var kept = read(stored) else { return nil }
            if prunePages(&kept, now: .now) { write(kept) }
            return kept.pages?[ref.id]?.page
        }
    }

    @discardableResult
    private func prunePages(_ kept: inout Kept, now: Date) -> Bool {
        guard let pages = kept.pages else { return false }
        let recent = pages.filter { now.timeIntervalSince($0.value.fetchedAt) < 30 * 24 * 60 * 60 }
        guard recent.count != pages.count else { return false }
        kept.pages = recent.isEmpty ? nil : recent
        return true
    }

    /// Tell the server the widgets' push token when it is new, the pairing changed or a day has passed (the server
    /// may have dropped it). A failure is tried again at the next load.
    public func register(token: Data, environment: PushEnvironment, topic: String, now: Date = .now) async {
        guard let credential = try? store.load() else { return }
        let token = PushRegistrar.hex(token)
        if let kept = read(credential), kept.token == token, let at = kept.registeredAt,
           now.timeIntervalSince(at) < 24 * 60 * 60 { return }
        do {
            try await APIClient(credential: credential, session: session)
                .registerWidgetPush(WidgetPushRequest(token: token, env: environment.rawValue, topic: topic))
            update(credential, now: now) {
                $0.token = token
                $0.registeredAt = now
            }
        } catch {}                      // an older server, push off, or no answer: the widgets still refresh by time
    }

    /// Complete a reminder as the widget showed it. One moved, edited or finished since is left alone: the next load
    /// shows what it is now. `rev` is nil from an older server.
    public func completeReminder(_ id: String, firedAt: Date?, rev: Int?, now: Date = .now) async throws {
        guard let credential = try store.load() else { throw APIError.notPaired }
        let client = APIClient(credential: credential, session: session)
        guard case .value(let list, _) = try await client.reminders(),
              let reminder = (list.reminders + list.undated).first(where: { $0.id == id }),
              reminder.active, reminder.due, reminder.fireAt == firedAt,
              rev == nil || reminder.rev == rev else { return }
        _ = try await client.reminder(id, .complete, ReminderAction(expectRev: reminder.rev))
        update(credential, now: now) {
            $0.snapshot?.waiting.removeAll { $0.knownKind == .reminder && $0.itemID == id }
            $0.asOf = now
        }
    }

    // MARK: The kept file

    private static func pairing(_ credential: ServerCredential) -> String {
        "\(credential.baseURL.absoluteString) \(credential.device)"
    }

    private func read(_ credential: ServerCredential) -> Kept? {
        guard let data = try? Data(contentsOf: file), let kept = try? JSONDecoder().decode(Kept.self, from: data),
              kept.pairing == Self.pairing(credential) else { return nil }
        return kept
    }

    private func update(_ credential: ServerCredential, now: Date, _ change: (inout Kept) -> Void) {
        Self.lock.withLock {
            guard (try? store.load()) == credential else { return }
            var kept = read(credential) ?? Kept(pairing: Self.pairing(credential))
            prunePages(&kept, now: now)
            change(&kept)
            write(kept)
        }
    }

    private func write(_ kept: Kept) {
        guard let data = try? JSONEncoder().encode(kept) else { return }
        // Readable while the phone is locked, as the pairing is: the Lock Screen draws then.
        #if os(iOS)
        try? data.write(to: file, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
        #else
        try? data.write(to: file, options: .atomic)
        #endif
    }

    private func forget() {
        Self.lock.withLock { try? FileManager.default.removeItem(at: file) }
    }

    private static let lock = NSLock()      // several widgets load at once in one process
}

/// `POST /app/v1/push/widgets`: the WidgetKit push token of this device (§11).
public struct WidgetPushRequest: Codable, Sendable, Equatable {
    public var token: String
    public var env: String
    /// The app's bundle id, not the extension's.
    public var topic: String
}

extension APIClient {
    func registerWidgetPush(_ body: WidgetPushRequest) async throws {
        struct Answer: Decodable { var on: Bool }
        let _: Answer = try await post("/app/v1/push/widgets", json: body)
    }
}

/// What a widget's or a control's button starts in an instance's chat.
public enum ChatStart: String, Sendable, Codable, CaseIterable {
    case write, dictate, talk
}

public struct ChatStartRequest: Sendable, Equatable {
    public let id: UUID
    /// Nil: the chat last open, until the shell names it (`aimed`).
    public let instance: String?
    /// The conversation it is for; nil for the instance's default one.
    public let chat: ChatRef?
    public let start: ChatStart
    private let asked: Date

    public init(instance: String?, start: ChatStart, asked: Date = .now) {
        self.init(id: UUID(), instance: instance, chat: nil, start: start, asked: asked)
    }

    private init(id: UUID, instance: String?, chat: ChatRef?, start: ChatStart, asked: Date) {
        self.id = id
        self.instance = instance
        self.chat = chat
        self.start = start
        self.asked = asked
    }

    /// The same request, for the chat it turned out to be for.
    public func aimed(at instance: String, _ chat: ChatRef) -> ChatStartRequest {
        ChatStartRequest(id: id, instance: instance, chat: chat, start: start, asked: asked)
    }

    /// The tap still stands. One whose chat never came (an instance deleted since) must not open the microphone when
    /// a chat is opened much later.
    public func stands(now: Date = .now) -> Bool { now.timeIntervalSince(asked) < 15 }
}

/// The Lock Screen's Talk as a link: there the system opens a widget's link and does not run its button. Any app or web
/// page can open a `shaft://` link and none may start the microphone, so this one carries a key only this app and its
/// widgets can make, from the pairing they share.
public enum ChatStartLink {
    public static func url(_ start: ChatStart, instance: String?, credential: ServerCredential) -> URL? {
        var parts = URLComponents()
        parts.scheme = "shaft"
        parts.host = "start"
        parts.path = "/\(start.rawValue)"
        parts.queryItems = [URLQueryItem(name: "key", value: key(credential))]
            + (instance.map { [URLQueryItem(name: "instance", value: $0)] } ?? [])
        return parts.url
    }

    public static func matches(_ url: URL) -> Bool {
        url.scheme?.lowercased() == "shaft" && url.host()?.lowercased() == "start"
    }

    /// Nil for a link without this pairing's key.
    public static func request(from url: URL, credential: ServerCredential) -> ChatStartRequest? {
        guard matches(url), let items = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems,
              items.first(where: { $0.name == "key" })?.value == key(credential),
              let start = ChatStart(rawValue: url.lastPathComponent) else { return nil }
        let instance = items.first { $0.name == "instance" }?.value
        guard instance.map(AppLinks.isName) ?? true else { return nil }
        return ChatStartRequest(instance: instance, start: start)
    }

    /// One way: the link names no part of the pairing's secret.
    private static func key(_ credential: ServerCredential) -> String {
        let code = HMAC<SHA256>.authenticationCode(for: Data("widget start".utf8),
                                                   using: SymmetricKey(data: Data(credential.secret.utf8)))
        return code.map { String(format: "%02x", $0) }.joined()
    }
}

/// Where a `shaft://` link other than a chat leads: the widgets' rows.
public enum AppDestination: Sendable, Equatable {
    case waiting
    case reminder(String)
    case approval(String)
    case meeting(String)
    case page(SidebarPin)
}

extension AppLinks {
    public static let waiting = URL(string: "shaft://waiting")!
    public static let contacts = URL(string: "shaft://contacts?contacts=1")!

    /// Where a row of the waiting list leads, as the app's own list opens it.
    public static func link(to item: WaitingItem) -> URL {
        let url: URL? = switch item.knownKind {
        case .reminder: URL(string: "shaft://reminder/\(item.itemID)")
        case .approval: URL(string: "shaft://approval/\(item.itemID)")
        case .question, .ask: item.chat.flatMap { chat($0.instance, cid: $0.cid) }
        case .draft, .login, .ssh: waiting
        case .contact: contacts
        case .meeting: URL(string: "shaft://meeting/\(item.itemID)")
        case nil: nil
        }
        return url ?? waiting
    }

    public static func destination(in url: URL) -> AppDestination? {
        guard url.scheme?.lowercased() == "shaft", let host = url.host()?.lowercased() else { return nil }
        if host == "waiting" { return .waiting }
        if host == "page" { return pageDestination(in: url) }
        let parts = Array(url.pathComponents.dropFirst())
        guard parts.count == 1, isName(parts[0]) else { return nil }
        return switch host {
        case "reminder": .reminder(parts[0])
        case "approval": .approval(parts[0])
        case "meeting": .meeting(parts[0])
        default: nil
        }
    }
}
