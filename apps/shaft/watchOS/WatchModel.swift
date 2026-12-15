import Foundation
import Observation
import WatchConnectivity
import WatchKit
import UserNotifications

/// The watch records locally and sends messages through the iPhone or the iCloud mailbox.
@MainActor
@Observable
final class WatchModel: NSObject {
    /// Where a conversation with one instance stands.
    enum Phase: Equatable {
        case idle
        /// The dictated text is on its way to the iPhone and the server.
        case sending(String)
        /// The server took it (`said`); the reply is being written.
        case waiting(String)
        case reply(WatchReplyPayload)
        /// It could not be sent or followed: why, and whether Retry sends the same message again.
        case failed(String, retry: Bool)

        var isWaiting: Bool {
            if case .waiting = self { return true }
            return false
        }
    }

    private(set) var instances: [String] = []
    /// Why the instance list could not be read (iPhone out of reach, not paired…), nil while fine.
    private(set) var listProblem: String?
    private(set) var loadingList = false
    private(set) var phase: [String: Phase] = [:]
    private(set) var mailboxStatus: String?
    private var mailboxKey = WatchMailboxKeychain.read()
    private let mailbox = CloudMailbox()
    private var mailboxActive = false
    private var mailboxPoll: Task<Void, Never>?
    private var mailboxToken: Data?
    private var mailboxSubscribed = false
    private var mailboxSubscriptionAttempted = false
    private var mailboxProblem: String?
    private var takenAnswers: Set<UUID> = []
    private var uploads: Set<UUID> = []
    private var mailboxSignIn = WatchMailboxSignIn()
    private var pending = WatchModel.restorePending()
    private var answers: [UUID: @MainActor (WatchAnswer) -> Void] = [:]
    private static let pendingKey = "watchMailboxPending"

    let speaker = WatchSpeaker()
    let meetings = WatchMeetings()

    /// The last message sent to each instance, kept for Retry: the same `mid`, so a retry never sends twice.
    private var lastSent: [String: (text: String, mid: String)] = [:]

    func activate() {
        meetings.scan()
        guard WCSession.isSupported() else {
            listProblem = "This watch can't talk to an iPhone."
            return
        }
        WCSession.default.delegate = self
        WCSession.default.activate()
    }

    /// watchOS woke the app for something the iPhone queued (a receipt, a reply): stay until it is taken.
    func receiveInBackground() async {
        activate()
        for _ in 0..<40 where WCSession.default.activationState != .activated || WCSession.default.hasContentPending {
            do { try await Task.sleep(for: .milliseconds(250)) } catch { return }
        }
        await Task.yield()
    }

    func phase(of instance: String) -> Phase { phase[instance] ?? .idle }

    func refreshInstances(retryMailbox: Bool = false) {
        if retryMailbox, !WCSession.default.isReachable,
           let entry = pending.values.first(where: { $0.target == .instances }) {
            forgetPending(entry.id)
        }
        loadingList = true
        ask(.instances) { [weak self] answer in
            guard let self else { return }
            self.loadingList = false
            if let error = answer.error {
                self.listProblem = error
            } else {
                self.listProblem = answer.instances.isEmpty ? "No instances on this server yet." : nil
                self.instances = answer.instances
                #if DEBUG
                self.runDevTurnIfAsked()
                #endif
            }
        }
    }

    #if DEBUG
    /// The instance a Debug run opened by itself (`SHAFT_WATCH_SAY`), for the list to show.
    private(set) var devOpen: String?

    private(set) var devMeetingOpen = false

    /// `SHAFT_WATCH_RECORD=<seconds>` opens Meetings and uses the Record button's path. Zero leaves it running.
    func runDevRecordingIfAsked() async {
        guard !devMeetingOpen, let raw = ProcessInfo.processInfo.environment["SHAFT_WATCH_RECORD"],
              let seconds = Int(raw), seconds >= 0 else { return }
        devMeetingOpen = true
        await meetings.start(stopping: speaker)
        guard seconds > 0, let started = meetings.started else { return }
        do { try await Task.sleep(for: .seconds(seconds)) } catch { return }
        if meetings.started == started { meetings.stop() }
    }

    /// `SHAFT_WATCH_SAY=<text>` (Debug builds, `SIMCTL_CHILD_SHAFT_WATCH_SAY` through simctl): open the first instance
    /// and send that text as if dictated, once. A simulator's dictation sheet can't be driven from a script; the rest
    /// of the turn (the iPhone's send, the reply pushed back, the speech) is the real path.
    /// `SHAFT_WATCH_OPEN=1` opens the first instance without sending anything: its latest reply shows, as for the App
    /// Store screenshot (AppStore/take-screenshots.sh).
    private func runDevTurnIfAsked() {
        let environment = ProcessInfo.processInfo.environment
        guard !devMeetingOpen, devOpen == nil, let first = instances.first else { return }
        if let say = environment["SHAFT_WATCH_SAY"], !say.isEmpty {
            devOpen = first
            send(say, to: first)
        } else if environment["SHAFT_WATCH_OPEN"] == "1" {
            devOpen = first
        }
    }
    #endif

    func send(_ text: String, to instance: String) {
        let text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }
        let mid = "watch-" + UUID().uuidString.lowercased()
        lastSent[instance] = (text, mid)
        transmit(text, mid: mid, to: instance)
    }

    func retry(_ instance: String) {
        guard let last = lastSent[instance] else { return }
        transmit(last.text, mid: last.mid, to: instance)
    }

    /// The reply still running, or the last message the instance wrote: when the screen opens with nothing to show,
    /// or still waiting for a reply the iPhone may never have been able to push (it ran out of background time, the
    /// watch app was not running).
    func loadLatest(_ instance: String) {
        let before = phase(of: instance)
        switch before {
        case .idle, .waiting: break
        default: return
        }
        if !WCSession.default.isReachable, pending.values.contains(where: {
            if case .send(let target, _) = $0.target { return target == instance }
            return false
        }) { return }
        let mid = before.isWaiting ? lastSent[instance]?.mid : nil
        let request = mid.map { WatchRequest.latestTurn(instance: instance, mid: $0) } ?? .latest(instance: instance)
        ask(request) { [weak self] answer in
            guard let self, self.phase(of: instance) == before, let reply = answer.reply,
                  mid == nil || reply.mid == mid else { return }
            self.phase[instance] = .reply(reply)
        }
    }

    private func transmit(_ text: String, mid: String, to instance: String) {
        speaker.stop()
        for entry in pending.values {
            if case .send(let target, let previousMid) = entry.target, target == instance, previousMid != mid {
                forgetPending(entry.id)
            }
        }
        updateMailboxStatus()
        phase[instance] = .sending(text)
        ask(.send(instance: instance, text: text, mid: mid)) { [weak self] answer in
            guard let self, self.lastSent[instance]?.mid == mid else { return }
            // The reply may have been pushed before this answer (or its error) arrived: keep it then.
            switch self.phase(of: instance) {
            case .sending, .failed: break
            default: return
            }
            if let error = answer.error {
                self.phase[instance] = .failed(error, retry: true)
            } else {
                self.phase[instance] = .waiting(answer.said ?? "Sent.")
            }
        }
    }

    /// A reply the iPhone pushed: shown and spoken unless a newer turn with that instance is known. After a restart
    /// nothing is known, and a reply queued for the watch (`transferUserInfo`) is still shown.
    private func received(_ reply: WatchReplyPayload) {
        if let mid = reply.mid, let last = lastSent[reply.instance]?.mid, last != mid { return }   // an older turn
        if reply.text.isEmpty, let failure = reply.failure {
            phase[reply.instance] = .failed(failure, retry: false)
            return
        }
        phase[reply.instance] = .reply(reply)
        if !meetings.recordingAudio { speaker.speak(reply) }
    }

    private func ask(_ request: WatchRequest, then: @escaping @MainActor (WatchAnswer) -> Void) {
        let session = WCSession.default
        guard session.activationState == .activated && session.isReachable else {
            if let key = mailboxKey {
                askMailbox(request, key: key, then: then)
            } else if session.activationState != .activated {
                then(.failed("Still connecting to your iPhone. You can set up Apple Watch without iPhone in SHAFT’s settings on the Mac."))
            } else {
                then(.failed("Your iPhone is out of reach. Keep it nearby, with SHAFT installed, or set up Apple Watch without iPhone in SHAFT’s settings on the Mac."))
            }
            return
        }
        // WatchConnectivity calls both handlers on its own queue: they must not be main-actor closures (Swift 6 traps
        // when one runs off the main actor), so they are @Sendable and hop to the main actor themselves.
        session.sendMessage(request.dictionary, replyHandler: { @Sendable reply in
            let answer = WatchAnswer(reply)
            Task { @MainActor in then(answer) }
        }, errorHandler: { @Sendable error in
            let message = error.localizedDescription
            Task { @MainActor in then(.failed("Your iPhone didn't answer: \(message)")) }
        })
    }

    func mailboxScene(active: Bool) {
        mailboxActive = active
        if active {
            mailboxSignIn.becameActive()
            mailboxSubscriptionAttempted = false
            prunePending()
            queueUnconfirmedUploads()
            startMailboxPoll()
        } else {
            mailboxPoll?.cancel()
            mailboxPoll = nil
        }
    }

    private func receiveMailboxKey(_ data: Data?) {
        guard let data else { return }  // a companion that has never sent a key
        let key = try? JSONDecoder().decode(MailboxKey.self, from: data)
        guard mailboxKey != key else { return }
        mailboxPoll?.cancel()
        mailboxPoll = nil
        mailboxKey = key
        mailboxToken = nil
        mailboxProblem = nil
        takenAnswers.removeAll()
        uploads.removeAll()
        do { try WatchMailboxKeychain.write(key) }
        catch { mailboxProblem = error.localizedDescription }
        prunePending()
        queueUnconfirmedUploads()
        startMailboxPoll()
    }

    private func askMailbox(_ request: WatchRequest, key: MailboxKey,
                            then: @escaping @MainActor (WatchAnswer) -> Void) {
        guard mailbox != nil else {
            then(.failed("The Watch mailbox is missing its iCloud configuration."))
            return
        }
        let envelope: MailboxEnvelope
        do {
            envelope = try MailboxCrypto.seal(.request(request), with: key)
        } catch {
            then(.failed("SHAFT could not encrypt this Watch request."))
            return
        }
        let entry = WatchMailboxPending(envelope: envelope, request: request)
        // A retry can reuse a saved request, even if its first CloudKit put had an uncertain result.
        let waiting = pending.values.first { $0.target == entry.target }
        let existing = waiting?.id ?? entry.id
        if waiting == nil { pending[entry.id] = entry }
        answers[existing] = then
        if pending[existing]?.envelope != nil {
            if waiting != nil { pending[existing]?.pollStarted = Date() }
            uploads.insert(existing)
        }
        savePending()
        if mailboxSignIn.canPoll {
            mailboxProblem = nil
        } else if let mailboxProblem {
            then(.failed(mailboxProblem))
        }
        updateMailboxStatus()
        startMailboxPoll()
    }

    private func queueUnconfirmedUploads() {
        let now = Date()
        for entry in pending.values where entry.envelope != nil {
            pending[entry.id]?.pollStarted = now
            uploads.insert(entry.id)
        }
        savePending()
    }

    private func uploadPending(_ mailbox: CloudMailbox, key: MailboxKey) async throws {
        for id in uploads {
            guard var entry = pending[id], entry.envelope != nil, entry.keyID == key.id else {
                uploads.remove(id)
                continue
            }
            do {
                try await entry.upload(using: mailbox)
                pending[id]?.envelope = entry.envelope
                savePending()
            } catch {
                try Task.checkCancellation()
                // A failed save can still have reached iCloud. Keep the sealed request and accept a late answer.
                take(.immediate(.failed(error.localizedDescription)), for: entry, callback: answers[id])
                if (error as? MailboxUnavailable)?.requiresSignIn == true { throw error }
                mailboxProblem = error.localizedDescription
            }
            uploads.remove(id)
        }
    }

    private func subscribe(_ mailbox: CloudMailbox) async {
        let center = UNUserNotificationCenter.current()
        var authorization = await center.notificationSettings().authorizationStatus
        if authorization == .notDetermined {
            _ = try? await center.requestAuthorization(options: [.alert])
            authorization = await center.notificationSettings().authorizationStatus
        }
        guard authorization == .authorized || authorization == .provisional else { return }
        WKApplication.shared().registerForRemoteNotifications()
        do {
            try await mailbox.subscribeToAnswers()
            mailboxSubscribed = true
        } catch {
            // Requests still work when notifications cannot be installed.
        }
    }

    private func startMailboxPoll() {
        guard mailboxActive, mailboxSignIn.canPoll, mailboxPoll == nil, let mailbox, let key = mailboxKey else { return }
        mailboxPoll = Task {
            defer { if !Task.isCancelled { mailboxPoll = nil } }
            repeat {
                var delay: TimeInterval = 2
                do {
                    mailboxProblem = nil
                    try await uploadPending(mailbox, key: key)
                    try await fetchAnswers(mailbox, key: key)
                    if !pending.isEmpty, !mailboxSubscribed, !mailboxSubscriptionAttempted {
                        mailboxSubscriptionAttempted = true
                        Task { await subscribe(mailbox) }
                    }
                } catch {
                    if Task.isCancelled { return }
                    mailboxProblem = error.localizedDescription
                    mailboxSignIn.record(error)
                    delay = max(delay, (error as? MailboxUnavailable)?.retryAfter ?? 0)
                }
                updateMailboxStatus()
                guard mailboxSignIn.canPoll else { return }
                if !uploads.isEmpty { continue }
                guard let deadline = WatchMailboxPending.pollDeadline(pending.values, after: Date()) else { return }
                do { try await Task.sleep(for: .seconds(min(delay, max(0, deadline.timeIntervalSinceNow)))) }
                catch { return }
                if uploads.isEmpty, WatchMailboxPending.pollDeadline(pending.values, after: Date()) == nil {
                    updateMailboxStatus()
                    return
                }
            } while !Task.isCancelled
        }
    }

    private func fetchAnswers(_ mailbox: CloudMailbox, key: MailboxKey) async throws {
        // Retry deletions independently of the change token, including after a fetch succeeded.
        for id in takenAnswers {
            try await mailbox.delete(id)
            try Task.checkCancellation()
            takenAnswers.remove(id)
        }
        let changes = try await mailbox.changes(since: mailboxToken)
        try Task.checkCancellation()
        for envelope in changes.items where envelope.keyID == key.id
            && (envelope.kind == .answer || envelope.kind == .reply) {
            guard let item = try? MailboxCrypto.open(envelope, with: key),
                  case .answer(let requestID, let answer) = item,
                  let entry = pending[requestID], entry.matches(item) else { continue }
            let callback = answers[requestID]
            forgetPending(requestID)
            take(answer, for: entry, callback: callback)
            takenAnswers.insert(envelope.id)
            try await mailbox.delete(envelope.id)
            try Task.checkCancellation()
            takenAnswers.remove(envelope.id)
        }
        mailboxToken = changes.token
    }

    private func take(_ answer: MailboxItem.Answer, for entry: WatchMailboxPending,
                      callback: (@MainActor (WatchAnswer) -> Void)?) {
        switch answer {
        case .pushed(let reply):
            received(reply)
        case .immediate(let value):
            if case .latest(let instance) = entry.target, let error = value.error,
               phase(of: instance) == .idle {
                phase[instance] = .failed(error, retry: false)
            }
            if let callback { callback(value); return }
            switch entry.target {
            case .instances:
                if let error = value.error { listProblem = error }
                else { instances = value.instances; listProblem = nil }
            case .latest(let instance):
                if case .idle = phase(of: instance), let reply = value.reply { phase[instance] = .reply(reply) }
            case .latestTurn(let instance, let mid):
                if lastSent[instance]?.mid == mid, phase(of: instance).isWaiting, let reply = value.reply {
                    phase[instance] = .reply(reply)
                }
            case .send(let instance, let mid):
                if lastSent[instance] == nil || lastSent[instance]?.mid == mid, let error = value.error {
                    phase[instance] = .failed(error, retry: lastSent[instance] != nil)
                }
            }
        }
    }

    private func updateMailboxStatus() {
        if pending.isEmpty {
            mailboxStatus = nil
        } else if let mailboxProblem {
            mailboxStatus = mailboxProblem
        } else if pending.values.contains(where: { $0.pollUntil.timeIntervalSinceNow > 0 }) {
            mailboxStatus = "Through iCloud…"
        } else {
            mailboxStatus = "The reply will show when you open SHAFT again."
        }
    }

    private func prunePending() {
        for entry in pending.values where entry.keyID != mailboxKey?.id || -entry.created.timeIntervalSinceNow > 7 * 24 * 3600 {
            let callback = answers[entry.id]
            forgetPending(entry.id)
            take(.immediate(.failed("This Watch mailbox request is no longer available.")), for: entry,
                 callback: callback)
        }
        updateMailboxStatus()
    }

    private func forgetPending(_ id: UUID) {
        pending[id] = nil
        answers[id] = nil
        uploads.remove(id)
        savePending()
    }

    private func savePending() {
        UserDefaults.standard.set(try? JSONEncoder().encode(pending), forKey: Self.pendingKey)
    }

    private static func restorePending() -> [UUID: WatchMailboxPending] {
        guard let data = UserDefaults.standard.data(forKey: pendingKey) else { return [:] }
        return (try? JSONDecoder().decode([UUID: WatchMailboxPending].self, from: data)) ?? [:]
    }

}

extension WatchModel: WCSessionDelegate {
    nonisolated func session(_ session: WCSession, activationDidCompleteWith activationState: WCSessionActivationState,
                             error: (any Error)?) {
        let data = session.receivedApplicationContext["mailboxKey"] as? Data
        Task { @MainActor in
            if activationState == .activated {
                self.receiveMailboxKey(data)
                self.meetings.scan()
                self.refreshInstances()
            }
        }
    }

    nonisolated func session(_ session: WCSession, didReceiveApplicationContext applicationContext: [String: Any]) {
        let data = applicationContext["mailboxKey"] as? Data
        Task { @MainActor in self.receiveMailboxKey(data) }
    }

    nonisolated func sessionReachabilityDidChange(_ session: WCSession) {
        let reachable = session.isReachable
        Task { @MainActor in
            if reachable, self.instances.isEmpty { self.refreshInstances() }
        }
    }

    nonisolated func sessionCompanionAppInstalledDidChange(_ session: WCSession) {
        Task { @MainActor in self.meetings.scan() }
    }

    /// A sentence in the server voice too big for a message (`WatchSpeechClip.messageLimit`). WatchConnectivity removes
    /// the file as soon as this returns, so it is read here.
    nonisolated func session(_ session: WCSession, didReceive file: WCSessionFile) {
        guard let metadata = file.metadata, let audio = try? Data(contentsOf: file.fileURL),
              let clip = WatchSpeechClip(metadata: metadata, audio: audio) else { return }
        Task { @MainActor in self.speaker.received(clip) }
    }

    nonisolated func session(_ session: WCSession, didFinish fileTransfer: WCSessionFileTransfer, error: (any Error)?) {
        guard let metadata = fileTransfer.file.metadata, let transfer = WatchMeetingTransfer(metadata) else { return }
        let message = error?.localizedDescription
        Task { @MainActor in self.meetings.transferFinished(name: transfer.name, error: message) }
    }

    nonisolated func session(_ session: WCSession, didReceiveMessage message: [String: Any]) {
        receive(message)
    }

    nonisolated func session(_ session: WCSession, didReceiveUserInfo userInfo: [String: Any] = [:]) {
        receive(userInfo)
    }

    private nonisolated func receive(_ dictionary: [String: Any]) {
        if let receipt = WatchMeetingReceipt(dictionary) {
            Task { @MainActor in self.meetings.received(receipt) }
        } else if let clip = WatchSpeechClip(dictionary) {
            Task { @MainActor in self.speaker.received(clip) }
        } else if let reply = WatchReplyPayload(dictionary) {
            Task { @MainActor in self.received(reply) }
        }
    }
}
