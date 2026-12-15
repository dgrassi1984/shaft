import Foundation

/// Processes the mailbox for one paired Mac session.
@MainActor
public final class MailboxCourier {
    /// The most a sealed answer may hold: a CloudKit record carries 1 MB, with room left for its other fields.
    static let recordLimit = 900 * 1024
    public enum State: Equatable {
        case off
        case waiting
        case pickedUp(Date)
        case problem(String)
    }

    public private(set) var state: State = .off

    private let transport: any MailboxTransport
    private let client: APIClient
    private let language: (String) -> VoiceLanguage
    private let answerDirectory: URL
    private var unsavedAnswers: [UUID: MailboxEnvelope] = [:]
    private var key: MailboxKey?
    private var token: Data?
    private var nextFullScan = Date.distantPast
    private var lastItem: Date?
    private var lastPickup: Date?
    private var backoff: TimeInterval = 0
    private var requests: [UUID: MailboxEnvelope] = [:]
    private var worker: Task<Void, Never>?
    private var workBackoff: TimeInterval = 0
    private var retryWorkAt = Date.distantPast

    public convenience init(transport: any MailboxTransport, client: APIClient,
                            language: @escaping (String) -> VoiceLanguage) {
        self.init(transport: transport, client: client, language: language, answerDirectory:
                  URL.applicationSupportDirectory.appending(path: "SHAFT/WatchMailboxAnswers", directoryHint: .isDirectory))
    }

    init(transport: any MailboxTransport, client: APIClient, language: @escaping (String) -> VoiceLanguage,
         answerDirectory: URL) {
        self.transport = transport
        self.client = client
        self.language = language
        self.answerDirectory = answerDirectory
    }

    /// One poll. The caller waits the returned interval before polling again.
    public func poll(now: @escaping @MainActor () -> Date = { Date() },
                     onEnabled: @MainActor (Bool) -> Void = { _ in }) async -> TimeInterval {
        do {
            let current: MailboxKey
            do {
                current = try await client.mailboxKey()
                try Task.checkCancellation()
            } catch let error as APIError where error.code == "off" || error.isUnpaired {
                try Task.checkCancellation()
                onEnabled(false)
                key = nil
                stop()
                lastItem = nil
                lastPickup = nil
                state = .off
                backoff = 0
                return 300
            }
            onEnabled(true)
            if key != current {
                stop()
                key = current
                lastItem = nil
                lastPickup = nil
            }
            // Revisit surviving records so they are pruned even if no record has changed.
            let start = now()
            let fullScan = token == nil || start >= nextFullScan
            let alreadyQueued = Set(requests.keys)
            let changes = try await transport.changes(since: fullScan ? nil : token)
            if changes.items.contains(where: { $0.keyID == current.id }) { lastItem = now() }
            for item in changes.items {
                try Task.checkCancellation()
                let date = now()
                if date.timeIntervalSince(item.created) > 7 * 24 * 3600 {
                    try await deleteRequest(item.id)
                } else if item.keyID == current.id && item.kind == .request && !alreadyQueued.contains(item.id) {
                    requests[item.id] = item
                }
            }
            try Task.checkCancellation()
            token = changes.token
            if fullScan {
                pruneAnswers(now: Date())
                nextFullScan = start.addingTimeInterval(3600)
            }
            backoff = 0
            let remaining = retryWorkAt.timeIntervalSince(now())
            if remaining > 0 { return remaining }
            if worker == nil {
                state = lastPickup.map(State.pickedUp) ?? .waiting
                if !requests.isEmpty { startWorker(key: current, now: now) }
            }
            return lastItem.map { now().timeIntervalSince($0) < 120 } == true ? 3 : 15
        } catch {
            if Task.isCancelled { return 0 }
            state = .problem(WatchTurn.describe(error))
            backoff = backoff == 0 ? 15 : min(backoff * 2, 300)
            return max(backoff, (error as? MailboxUnavailable)?.retryAfter ?? 0)
        }
    }

    public func stop() {
        worker?.cancel()
        worker = nil
        requests.removeAll()
        workBackoff = 0
        retryWorkAt = .distantPast
        token = nil
    }

    /// Wait for the current queue to finish or hit an error.
    func waitForRequests() async {
        await worker?.value
    }

    // Follow one turn at a time while the poller continues to pick up new requests.
    private func startWorker(key: MailboxKey, now: @escaping @MainActor () -> Date) {
        worker = Task {
            defer { if !Task.isCancelled { worker = nil } }
            while !Task.isCancelled, let item = requests.values.min(by: { $0.created < $1.created }) {
                do {
                    try await handle(item, key: key, now: now)
                    try Task.checkCancellation()
                    requests[item.id] = nil
                    let pickedUp = now()
                    lastPickup = pickedUp
                    state = .pickedUp(pickedUp)
                    workBackoff = 0
                } catch {
                    guard !Task.isCancelled else { return }
                    state = .problem(WatchTurn.describe(error))
                    workBackoff = workBackoff == 0 ? 15 : min(workBackoff * 2, 300)
                    let delay = max(workBackoff, (error as? MailboxUnavailable)?.retryAfter ?? 0)
                    retryWorkAt = now().addingTimeInterval(delay)
                    return
                }
            }
        }
    }

    private func handle(_ envelope: MailboxEnvelope, key: MailboxKey, now: () -> Date) async throws {
        let age = now().timeIntervalSince(envelope.created)
        if age > 7 * 24 * 3600 {
            try await deleteRequest(envelope.id)
            return
        }
        let cached = try readAnswer(envelope.id)
        let answer: MailboxEnvelope
        if let cached {
            guard cached.keyID == key.id else { return }
            answer = cached
        } else {
            guard case .request(let request) = try? MailboxCrypto.open(envelope, with: key) else {
                // A damaged record must not prevent later requests from being picked up.
                try await deleteRequest(envelope.id)
                return
            }
            let current = try await client.mailboxKey()
            try Task.checkCancellation()
            guard current == key else { return }
            var immediate = WatchAnswer()
            var reply: WatchReplyPayload?
            if age > 3600 {
                immediate = .failed("This Watch request is more than an hour old. Send it again if you still need it.")
                reply = nil
            } else {
                reply = await WatchDesk.handle(request, client: client, language: language, mailboxKeyID: key.id,
                                               answer: { immediate = $0 })
                // A cancelled follow can return a failure. Keep a completed reply even if the poller just stopped.
                if reply?.text.isEmpty != false { try Task.checkCancellation() }
                // The watch speaks in the instance's voice of the server's only from clips made here: it cannot ask.
                if let made = reply, made.hasServerVoice { reply = await WatchSpeech.embedding(made, client: client) }
            }
            // The same request always names the same answer, even if the app quit before deleting the request.
            var id = envelope.id.uuid
            id.6 ^= 0x80  // leave the v4 UUID space used by requests
            func seal(_ reply: WatchReplyPayload?) throws -> MailboxEnvelope {
                try MailboxCrypto.seal(.answer(requestID: envelope.id, reply.map(MailboxItem.Answer.pushed)
                                               ?? .immediate(immediate)),
                                       with: key, id: UUID(uuid: id), created: now())
            }
            var sealed = try seal(reply)
            if sealed.sealed.count > Self.recordLimit, var plain = reply, plain.speech != nil {
                // A long reply with its clips would not fit the record: it goes without them, in the watch's voice.
                plain.speech = nil
                sealed = try seal(plain)
            }
            answer = sealed
            unsavedAnswers[envelope.id] = answer
        }
        if unsavedAnswers[envelope.id] != nil {
            try FileManager.default.createDirectory(at: answerDirectory, withIntermediateDirectories: true)
            try JSONEncoder().encode(answer).write(to: answerFile(envelope.id), options: .atomic)
            unsavedAnswers[envelope.id] = nil
        }
        let latest = try await client.mailboxKey()
        try Task.checkCancellation()
        guard latest == key else { return }
        try await transport.put(answer)
        try Task.checkCancellation()
        try await deleteRequest(envelope.id)
    }

    private func answerFile(_ id: UUID) -> URL {
        answerDirectory.appending(path: id.uuidString + ".json")
    }

    private func readAnswer(_ id: UUID) throws -> MailboxEnvelope? {
        if let answer = unsavedAnswers[id] { return answer }
        do {
            return try JSONDecoder().decode(MailboxEnvelope.self, from: Data(contentsOf: answerFile(id)))
        } catch let error as CocoaError where error.code == .fileReadNoSuchFile {
            return nil
        }
    }

    private func deleteRequest(_ id: UUID) async throws {
        try await transport.delete(id)
        unsavedAnswers[id] = nil
        do {
            try FileManager.default.removeItem(at: answerFile(id))
        } catch let error as CocoaError where error.code == .fileNoSuchFile {
            // The request had no cached answer.
        }
    }

    private func pruneAnswers(now: Date) {
        // A crash between deleting the CloudKit request and removing its local answer can leave an orphan.
        let keys: [URLResourceKey] = [.contentModificationDateKey]
        let files = try? FileManager.default.contentsOfDirectory(at: answerDirectory, includingPropertiesForKeys: keys)
        for file in files ?? [] where file.pathExtension == "json" {
            if let date = try? file.resourceValues(forKeys: Set(keys)).contentModificationDate,
               now.timeIntervalSince(date) > 7 * 24 * 3600 {
                try? FileManager.default.removeItem(at: file)
            }
        }
    }
}
