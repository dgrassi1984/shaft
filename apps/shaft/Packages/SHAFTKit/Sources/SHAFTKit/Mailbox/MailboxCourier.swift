import Foundation

/// Processes the mailbox for one paired Mac session.
@MainActor
public final class MailboxCourier {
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

    public init(transport: any MailboxTransport, client: APIClient, language: @escaping (String) -> VoiceLanguage) {
        self.transport = transport
        self.client = client
        self.language = language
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
                return 15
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
            if !changes.items.isEmpty { lastItem = now() }
            if changes.items.contains(where: { $0.keyID != current.id }) {
                // A Watch may have picked up a rotated key while this poll was reading iCloud.
                let latest = try await client.mailboxKey()
                try Task.checkCancellation()
                if latest != current {
                    stop()
                    return 3
                }
            }
            for item in changes.items {
                try Task.checkCancellation()
                let date = now()
                if item.keyID != current.id || date.timeIntervalSince(item.created) > 7 * 24 * 3600 {
                    try await transport.delete(item.id)
                } else if item.kind == .request && !alreadyQueued.contains(item.id) {
                    requests[item.id] = item
                }
            }
            try Task.checkCancellation()
            token = changes.token
            if fullScan { nextFullScan = start.addingTimeInterval(3600) }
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
        guard case .request(let request) = try? MailboxCrypto.open(envelope, with: key) else {
            // A damaged record must not prevent later requests from being picked up.
            try await transport.delete(envelope.id)
            return
        }
        // Confirm the key after fetching CloudKit changes, before acting on a queued message.
        let current = try await client.mailboxKey()
        try Task.checkCancellation()
        guard current == key else { return }
        let age = now().timeIntervalSince(envelope.created)
        if age > 7 * 24 * 3600 {
            try await transport.delete(envelope.id)
            return
        }
        var immediate = WatchAnswer()
        let reply: WatchReplyPayload?
        if age > 3600 {
            immediate = .failed("This Watch request is more than an hour old. Send it again if you still need it.")
            reply = nil
        } else {
            reply = await WatchDesk.handle(request, client: client, language: language, answer: { immediate = $0 })
        }
        let latest = try await client.mailboxKey()
        try Task.checkCancellation()
        guard latest == key else { return }
        let answer = reply.map(MailboxItem.Answer.pushed) ?? .immediate(immediate)
        let item = MailboxItem.answer(requestID: envelope.id, answer)
        // The same request always names the same answer, even if the app quit before deleting the request.
        var id = envelope.id.uuid
        id.6 ^= 0x80  // leave the v4 UUID space used by requests
        try await transport.put(MailboxCrypto.seal(item, with: key, id: UUID(uuid: id)))
        try Task.checkCancellation()
        try await transport.delete(envelope.id)
    }
}
