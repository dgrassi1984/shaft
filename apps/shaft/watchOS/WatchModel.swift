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
    private(set) var phase: [String: Phase] = [:] {
        didSet {
            if let instance = voice.instance, case .failed = phase[instance], phase[instance] != oldValue[instance] {
                voice.replyFailed()
            }
        }
    }
    private(set) var checkProblem: [String: String] = [:]
    private(set) var mailboxStatus: String?
    private var mailboxKey = WatchMailboxKeychain.read()
    private let mailbox = CloudMailbox()
    private var mailboxActive = false
    private var mailboxForeground = false
    private var mailboxPoll: Task<Void, Never>?
    private var mailboxSleep: Task<Bool, Never>?
    private var mailboxPollNow = false
    private var voiceWaiting: Bool { voice.isOpen && voice.instance.map { waiting[$0] != nil } == true }
    private var mailboxPollingAllowed: Bool { mailboxForeground || voiceWaiting || !uploads.isEmpty }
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

    @ObservationIgnored private let receipts = ReceiptQueue(
        file: URL.applicationSupportDirectory.appending(path: "watch-receipts.json"), limit: 100)
    @ObservationIgnored private var sendingReceipt: ReceiptEvent?
    @ObservationIgnored private var shownReplies: [String: Set<ReceiptTarget>] = [:]
    private var readReplies: [String: Set<ReceiptTarget>] = [:]

    let speaker: WatchSpeaker
    let voice: WatchVoiceSession
    let meetings = WatchMeetings()

    /// The last message sent to each instance, kept for Retry: the same `mid`, so a retry never sends twice.
    private var lastSent: [String: (text: String, mid: String, sent: Date)] = [:]
    private var waiting: [String: WatchWaitingTurn] = [:]
    private var checks: [String: WatchTurnRecovery] = [:]
    private var delivered = UserDefaults.standard.stringArray(forKey: "watchDeliveredMids") ?? []
    private var checkLoop: Task<Void, Never>?
    private var checkSleep: Task<Void, Never>?
    private var foreground = false
    /// An open conversation keeps the app running with the wrist down, and its reply is looked for as on screen.
    private var awake: Bool { foreground || voice.isOpen }
    private var sceneActive = false
    private var openTalk: String?
    private var deferredSpeech: [String: (reply: WatchReplyPayload, sent: Date)] = [:]
    /// The turn said last in the open conversation, when the last one closed, and the turns whose reply is only written.
    private var spokenMid: [String: String] = [:]
    private var onlyWritten = UserDefaults.standard.stringArray(forKey: WatchModel.onlyWrittenKey) ?? []
    private static let onlyWrittenKey = "watchOnlyWritten"
    private static let waitingKey = "watchWaitingTurns"
    private static let deferredSpeechKey = "watchDeferredSpeech"

    override init() {
        speaker = WatchSpeaker()
        voice = WatchVoiceSession(speaker: speaker)
        super.init()
        voice.onSend = { [weak self] text, instance in
            guard let self else { return }
            self.send(text, to: instance)
            self.spokenMid[instance] = self.lastSent[instance]?.mid
        }
        voice.onLastSend = { [weak self] in self?.sendLastWords($0, to: $1, closed: $2) }
        voice.onClosed = { [weak self] in self?.conversationClosed($0) }
        voice.onResumed = { [weak self] in self?.speakDeferred($0) }
        voice.onOpenChanged = { [weak self] in
            self?.startChecks()
            self?.startMailboxPoll()
        }
        if let data = UserDefaults.standard.data(forKey: Self.waitingKey),
           let saved = try? JSONDecoder().decode([String: WatchWaitingTurn].self, from: data) {
            for turn in saved.values where turn.isCurrent(at: Date()) {
                waiting[turn.instance] = turn
                lastSent[turn.instance] = (turn.text, turn.mid, turn.sent)
                phase[turn.instance] = turn.said.map(Phase.waiting) ?? .sending(turn.text)
            }
        }
        saveWaiting()
        // A background delivery may finish the watch's background task before the screen becomes active.
        if let saved = UserDefaults.standard.dictionary(forKey: Self.deferredSpeechKey) {
            for (instance, raw) in saved {
                guard waiting[instance] == nil, let value = raw as? [String: Any],
                      let sent = value["sent"] as? Date, WatchTurnRecovery.canSpeak(sent: sent, now: Date()),
                      let dictionary = value["reply"] as? [String: Any], let reply = WatchReplyPayload(dictionary)
                else { continue }
                deferredSpeech[instance] = (reply, sent)
                phase[instance] = .reply(reply)
            }
        }
        saveDeferredSpeech()
    }

    private func saveDeferredSpeech() {
        let saved = deferredSpeech.mapValues { ["reply": $0.reply.dictionary, "sent": $0.sent] as [String: Any] }
        UserDefaults.standard.set(saved, forKey: Self.deferredSpeechKey)
    }

    private func saveWaiting() {
        UserDefaults.standard.set(try? JSONEncoder().encode(waiting), forKey: Self.waitingKey)
    }

    private func clearWaiting(_ instance: String) {
        if let turn = waiting.removeValue(forKey: instance) {
            for entry in pending.values where entry.target == .latestTurn(instance: instance, mid: turn.mid) {
                forgetPending(entry.id)
            }
            saveWaiting()
            updateMailboxStatus()
        }
        checks[instance] = nil
        checkProblem[instance] = nil
        checkSleep?.cancel()
        mailboxSleep?.cancel()
    }

    func talkScene(active: Bool, foreground: Bool) {
        let becameActive = active && !sceneActive
        let becameForeground = foreground && !self.foreground
        sceneActive = active
        self.foreground = foreground
        if !awake {
            checkSleep?.cancel()
            return                                  // a reply being read goes on (the audio background mode)
        }
        if becameActive || becameForeground {
            checkWaiting(immediately: true)
            retryReceipts()
        }
        if becameActive { voice.becameActive() }
        if let openTalk { speakDeferred(openTalk) }
        startChecks()
    }

    func talkOpened(_ instance: String) {
        openTalk = instance
        loadLatest(instance)
        speakDeferred(instance)
    }

    func talkClosed(_ instance: String) {
        if openTalk == instance { openTalk = nil }
        voice.end()
        speaker.stop()
    }

    func reportShown(_ reply: WatchReplyPayload) {
        guard openTalk == reply.instance, let target = reply.receiptTarget,
              shownReplies[reply.instance, default: []].insert(target).inserted else { return }
        receipts.enqueue(ReceiptEvent(instance: reply.instance, target: target, state: .shown, source: .watch))
        retryReceipts()
    }

    func isRead(_ reply: WatchReplyPayload) -> Bool {
        if reply.isRead { return true }
        guard let target = reply.receiptTarget else { return false }
        return readReplies[reply.instance]?.contains(target) == true || receipts.events.contains {
            $0.instance == reply.instance && $0.target == target && $0.state == .read
        }
    }

    func markRead(_ reply: WatchReplyPayload) {
        guard sceneActive, openTalk == reply.instance, let target = reply.receiptTarget, !isRead(reply) else { return }
        readReplies[reply.instance, default: []].insert(target)
        receipts.enqueue(ReceiptEvent(instance: reply.instance, target: target, state: .read, source: .watch))
        retryReceipts()
    }

    private func retryReceipts(preferMailbox: Bool = false) {
        guard sceneActive, sendingReceipt == nil, let event = receipts.events.first else { return }
        let request = WatchRequest.receipt(event)
        let session = WCSession.default
        if !preferMailbox, session.activationState == .activated, session.isReachable {
            sendingReceipt = event
            askPhone(request) { [weak self] answer in
                guard let self, self.sendingReceipt == event else { return }
                self.sendingReceipt = nil
                // An iPhone app without receipts would refuse this one for ever, and hold up those behind it.
                guard answer.error == nil || answer.error == WatchAnswer.olderPhone else {
                    self.retryReceipts(preferMailbox: true)
                    return
                }
                self.receipts.acknowledge(event)
                if let entry = self.pending.values.first(where: { $0.target == .receipt(event) }) {
                    self.forgetPending(entry.id)
                }
                self.retryReceipts()
            }
        } else if let key = mailboxKey, mailboxActive {
            if let entry = pending.values.first(where: { $0.target == .receipt(event) }) {
                if entry.pollUntil > Date() { return }
                forgetPending(entry.id)
            }
            askMailbox(request, key: key) { _ in }
        }
    }

    private func clearReceipts() {
        receipts.clear()
        sendingReceipt = nil
        shownReplies.removeAll()
        readReplies.removeAll()
        for entry in pending.values {
            if case .receipt = entry.target { forgetPending(entry.id) }
        }
        for (instance, value) in phase {
            if case .reply(var reply) = value {
                reply.cid = nil
                reply.k = nil
                reply.isRead = false
                self.phase[instance] = .reply(reply)
            }
        }
    }

    private func receiveReceiptPairing(_ device: String?) {
        guard let device else { return }
        let key = "watchReceiptPairing"
        let previous = UserDefaults.standard.string(forKey: key)
        if previous != device, previous != nil || device.isEmpty { clearReceipts() }
        UserDefaults.standard.set(device, forKey: key)
    }

    func speakDeferred(_ instance: String) {
        if voice.instance == instance, voice.state == .waiting, !voice.paused,
           let deferred = deferredSpeech.removeValue(forKey: instance) {
            // It came while a call had the sound.
            saveDeferredSpeech()
            if WatchTurnRecovery.canSpeak(sent: deferred.sent, now: Date()) {
                voice.speak(deferred.reply)
            } else {
                voice.replyFailed()
            }
            return
        }
        guard foreground, openTalk == instance, !meetings.recordingAudio, !voice.isOpen,
              let deferred = deferredSpeech.removeValue(forKey: instance) else { return }
        saveDeferredSpeech()
        guard WatchTurnRecovery.canSpeak(sent: deferred.sent, now: Date()) else { return }
        speaker.speak(deferred.reply)
    }

    private func startChecks() {
        checkSleep?.cancel()
        guard awake, checkLoop == nil, !waiting.isEmpty else { return }
        checkLoop = Task {
            defer { checkLoop = nil }
            while awake, !waiting.isEmpty {
                checkWaiting()
                let now = Date()
                guard let next = waiting.values.map({ turn in
                    (checks[turn.instance] ?? WatchTurnRecovery()).nextCheck(for: turn, after: now)
                }).min() else { return }
                let sleep = Task { do { try await Task.sleep(for: .seconds(max(0, next.timeIntervalSinceNow))) } catch {} }
                checkSleep = sleep
                await sleep.value
                checkSleep = nil
            }
        }
    }

    private func checkWaiting(immediately: Bool = false) {
        for instance in waiting.keys { checkTurn(instance, immediately: immediately) }
    }

    private func checkTurn(_ instance: String, immediately: Bool = false) {
        guard awake, let turn = waiting[instance] else { return }
        let now = Date()
        guard turn.isCurrent(at: now) else {
            clearWaiting(instance)
            phase[instance] = .idle
            if voice.instance == instance { voice.replyFailed() }
            return
        }
        guard turn.isDue(at: now) else { return }
        var recovery = checks[instance] ?? WatchTurnRecovery()
        let expired = recovery.expire(at: now)
        if expired { checkProblem[instance] = "Your iPhone didn't answer. Checking again…" }
        checks[instance] = recovery
        let session = WCSession.default
        let request = WatchRequest.latestTurn(instance: instance, mid: turn.mid, chat: turn.chat)
        guard session.activationState == .activated, session.isReachable else {
            // With the mailbox set up the reply comes through iCloud, and `mailboxStatus` says so.
            checkProblem[instance] = mailboxKey == nil
                ? "Your iPhone is out of reach. The reply will show when it is back." : nil
            if let key = mailboxKey, !pending.values.contains(where: {
                $0.target == .latestTurn(instance: instance, mid: turn.mid)
                    || $0.target == .send(instance: instance, mid: turn.mid)
            }), let id = recovery.begin(sent: turn.sent, now: now, immediately: immediately || expired) {
                // A mailbox request can take minutes. Its saved entry prevents duplicate uploads.
                _ = recovery.finish(id)
                checks[instance] = recovery
                askMailbox(request, key: key) { [weak self] answer in
                    self?.checked(answer, instance: instance, mid: turn.mid)
                }
            } else if immediately {
                startMailboxPoll()
            }
            return
        }
        guard let id = recovery.begin(sent: turn.sent, now: now, immediately: immediately || expired) else { return }
        checks[instance] = recovery
        askPhone(request) { [weak self] answer in
            guard let self, self.waiting[instance]?.mid == turn.mid,
                  self.checks[instance]?.finish(id) == true else { return }
            self.checked(answer, instance: instance, mid: turn.mid)
            self.startChecks()
        }
    }

    private func checked(_ answer: WatchAnswer, instance: String, mid: String) {
        guard let turn = waiting[instance], turn.mid == mid else { return }
        if let reply = answer.reply, reply.instance == instance, reply.mid == mid {
            received(reply)
            return
        }
        checkProblem[instance] = answer.error
        if answer.running, turn.said == nil {
            // The message arrived; only its confirmation was lost.
            accepted(WatchWaitingTurn(instance: instance, mid: mid, chat: turn.chat, text: turn.text, sent: turn.sent,
                                      said: "Sent."))
        }
        let sendPending = pending.values.contains { $0.target == .send(instance: instance, mid: mid) }
        if checks[instance, default: WatchTurnRecovery()].missing(answer), turn.canEnd(at: Date()), !sendPending {
            clearWaiting(instance)
            phase[instance] = turn.said == nil
                ? .failed("Your iPhone didn't confirm the message was sent.", retry: true)
                : .failed("\(instance) wrote no reply.", retry: false)
        }
    }

    private func accepted(_ turn: WatchWaitingTurn) {
        waiting[turn.instance] = turn
        saveWaiting()
        phase[turn.instance] = .waiting(turn.said ?? "Sent.")
    }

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
        retryReceipts()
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

    /// The conversation closed: the reply still to come, or kept while a call had the sound, is written and not read.
    private func conversationClosed(_ instance: String) {
        guard let mid = spokenMid.removeValue(forKey: instance) else { return }
        onlyWrite(mid)
        if deferredSpeech[instance]?.reply.mid == mid {
            deferredSpeech[instance] = nil
            saveDeferredSpeech()
        }
    }

    private func onlyWrite(_ mid: String) {
        onlyWritten = onlyWritten.suffix(19) + [mid]
        UserDefaults.standard.set(onlyWritten, forKey: Self.onlyWrittenKey)
    }

    /// What you said as the conversation closed. Something you sent since stays the turn this screen follows: these words
    /// then only go to the chat.
    private func sendLastWords(_ text: String, to instance: String, closed: Date) {
        let plan = WatchSendPlan.lastWords(closed: closed, lastSent: lastSent[instance]?.sent)
        guard plan.followed else {
            ask(.send(instance: instance, text: text, mid: "watch-" + UUID().uuidString.lowercased())) { [weak self] in
                if let error = $0.error { self?.voice.lastWordsFailed(error, instance) }
            }
            return
        }
        send(text, to: instance, plan)
        if let mid = lastSent[instance]?.mid { onlyWrite(mid) }
    }

    func send(_ text: String, to instance: String, _ plan: WatchSendPlan = .now) {
        let text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }
        let mid = "watch-" + UUID().uuidString.lowercased()
        lastSent[instance] = (text, mid, Date())
        spokenMid[instance] = nil
        if plan.stopsSpeech { speaker.stop() }
        transmit(text, mid: mid, to: instance)
    }

    func retry(_ instance: String) {
        guard let last = lastSent[instance] else { return }
        lastSent[instance] = (last.text, last.mid, Date())
        speaker.stop()
        transmit(last.text, mid: last.mid, to: instance)
    }

    /// On opening an idle screen, show the latest reply. Waiting turns have their own checks.
    func loadLatest(_ instance: String) {
        retryReceipts()
        if phase(of: instance).isWaiting {
            checkTurn(instance, immediately: true)
            return
        }
        guard phase(of: instance) == .idle else { return }
        if !WCSession.default.isReachable, pending.values.contains(where: {
            if case .send(let target, _) = $0.target { return target == instance }
            return false
        }) { return }
        ask(.latest(instance: instance)) { [weak self] answer in
            guard let self, self.phase(of: instance) == .idle, let reply = answer.reply else { return }
            self.phase[instance] = .reply(reply)
        }
    }

    private func transmit(_ text: String, mid: String, to instance: String) {
        clearWaiting(instance)
        deferredSpeech[instance] = nil
        saveDeferredSpeech()
        for entry in pending.values {
            if case .send(let target, let previousMid) = entry.target, target == instance, previousMid != mid {
                forgetPending(entry.id)
            }
        }
        updateMailboxStatus()
        phase[instance] = .sending(text)
        let sent = lastSent[instance]?.sent ?? Date()
        waiting[instance] = WatchWaitingTurn(instance: instance, mid: mid, chat: nil, text: text, sent: sent)
        saveWaiting()
        startChecks()
        startMailboxPoll()
        ask(.send(instance: instance, text: text, mid: mid)) { [weak self] answer in
            // The reply may have come before this answer (or its error): keep it then.
            guard let self, self.lastSent[instance]?.mid == mid, !self.delivered.contains(mid) else { return }
            if let error = answer.error {
                if self.phase(of: instance).isWaiting { return }        // a check found it was sent
                self.clearWaiting(instance)
                self.phase[instance] = .failed(error, retry: true)
            } else {
                self.accepted(WatchWaitingTurn(instance: instance, mid: mid, chat: answer.chat, text: text, sent: sent,
                                               said: answer.said ?? "Sent."))
                self.checkTurn(instance, immediately: true)
                self.startChecks()
            }
        }
    }

    /// Both pushed and checked replies settle the same turn, once.
    private func received(_ reply: WatchReplyPayload) {
        let instance = reply.instance
        if let mid = reply.mid, let last = lastSent[instance]?.mid, last != mid { return }
        guard WatchTurnRecovery.firstDelivery(reply.mid, seen: &delivered) else { return }
        clearWaiting(instance)
        UserDefaults.standard.set(delivered, forKey: "watchDeliveredMids")
        if reply.text.isEmpty, reply.map == nil, let failure = reply.failure {
            phase[instance] = .failed(failure, retry: false)
            return
        }
        phase[instance] = .reply(reply)
        guard let sent = lastSent[instance]?.sent, reply.mid == lastSent[instance]?.mid,
              WatchTurnRecovery.canSpeak(sent: sent, now: Date()) else {
            if voice.instance == instance { voice.replyFailed() }
            return
        }
        if let mid = reply.mid, onlyWritten.contains(mid) { return }
        if voice.instance == instance, !voice.paused {
            voice.speak(reply)
        } else if foreground, openTalk == instance, !meetings.recordingAudio, !voice.isOpen {
            speaker.speak(reply)
        } else {
            deferredSpeech[instance] = (reply, sent)
            saveDeferredSpeech()
        }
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
        askPhone(request, then: then)
    }

    private func askPhone(_ request: WatchRequest, then: @escaping @MainActor (WatchAnswer) -> Void) {
        // WatchConnectivity calls both handlers on its own queue: they must not be main-actor closures (Swift 6 traps
        // when one runs off the main actor), so they are @Sendable and hop to the main actor themselves.
        WCSession.default.sendMessage(request.dictionary, replyHandler: { @Sendable reply in
            let answer = WatchAnswer(reply)
            Task { @MainActor in then(answer) }
        }, errorHandler: { @Sendable error in
            let message = error.localizedDescription
            Task { @MainActor in then(.failed("Your iPhone didn't answer: \(message)")) }
        })
    }

    func mailboxScene(active: Bool, foreground: Bool) {
        let becameActive = active && !mailboxActive
        mailboxActive = active
        mailboxForeground = foreground
        if becameActive {
            mailboxSignIn.becameActive()
            mailboxSubscriptionAttempted = false
            prunePending()
            queueUnconfirmedUploads()
        }
        startMailboxPoll(immediately: becameActive)
    }

    private func receiveMailboxKey(_ data: Data?) {
        guard let data else { return }  // a companion that has never sent a key
        let key = try? JSONDecoder().decode(MailboxKey.self, from: data)
        guard mailboxKey != key else { return }
        if mailboxKey != nil { clearReceipts() }
        mailboxPoll?.cancel()
        mailboxPoll = nil
        mailboxSleep?.cancel()
        mailboxSleep = nil
        mailboxPollNow = false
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

    private func startMailboxPoll(immediately: Bool = false) {
        if let mailboxSleep {
            mailboxPollNow = mailboxPollNow || immediately
            mailboxSleep.cancel()
        }
        guard mailboxPollingAllowed, mailboxSignIn.canPoll, mailboxPoll == nil, let mailbox, let key = mailboxKey else { return }
        mailboxPoll = Task {
            defer { if !Task.isCancelled { mailboxPoll = nil } }
            while !Task.isCancelled, mailboxPollingAllowed {
                var backoff: TimeInterval = 0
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
                    backoff = (error as? MailboxUnavailable)?.retryAfter ?? 0
                }
                updateMailboxStatus()
                guard mailboxSignIn.canPoll else { return }
                await waitForMailboxPoll(after: Date(), backoff: backoff)
                guard !Task.isCancelled else { return }
                if uploads.isEmpty, WatchMailboxPending.pollDeadline(pending.values, after: Date()) == nil {
                    updateMailboxStatus()
                    return
                }
            }
        }
    }

    /// Scene and upload events can change the next poll without interrupting any CloudKit operation.
    private func waitForMailboxPoll(after completed: Date, backoff: TimeInterval) async {
        while !Task.isCancelled, mailboxPollingAllowed, uploads.isEmpty, !mailboxPollNow {
            let now = Date()
            guard let deadline = WatchMailboxPending.pollDeadline(pending.values, after: now) else { break }
            let interval = WatchMailboxPending.pollInterval(pending.values, after: now, fast: mailboxActive || voiceWaiting)
            let next = min(deadline, completed.addingTimeInterval(max(backoff, interval)))
            guard next > now else { break }
            let sleep = Task {
                do {
                    try await Task.sleep(for: .seconds(next.timeIntervalSince(now)))
                    return true
                } catch {
                    return false
                }
            }
            mailboxSleep = sleep
            let elapsed = await sleep.value
            guard !Task.isCancelled else { return }
            mailboxSleep = nil
            if elapsed { break }
        }
        mailboxPollNow = false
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
        if case .receipt(let event) = entry.target {
            if case .immediate(let value) = answer, value.error == nil {
                receipts.acknowledge(event)
                retryReceipts()
            }
            return
        }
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
            case .receipt: break
            case .instances:
                if let error = value.error { listProblem = error }
                else { instances = value.instances; listProblem = nil }
            case .latest(let instance):
                if case .idle = phase(of: instance), let reply = value.reply { phase[instance] = .reply(reply) }
            case .latestTurn(let instance, let mid):
                checked(value, instance: instance, mid: mid)
            case .send(let instance, let mid):
                if lastSent[instance] == nil || lastSent[instance]?.mid == mid, let error = value.error {
                    phase[instance] = .failed(error, retry: lastSent[instance] != nil)
                }
            }
        }
    }

    private func updateMailboxStatus() {
        let visible = pending.values.filter {
            if case .receipt = $0.target { return false }
            return true
        }
        if visible.isEmpty {
            mailboxStatus = nil
        } else if let mailboxProblem {
            mailboxStatus = mailboxProblem
        } else if visible.contains(where: { $0.pollUntil.timeIntervalSinceNow > 0 }) {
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
        let paired = session.receivedApplicationContext["receiptPairing"] as? String
        Task { @MainActor in
            if activationState == .activated {
                self.receiveReceiptPairing(paired)
                self.receiveMailboxKey(data)
                self.meetings.scan()
                self.refreshInstances()
                self.checkWaiting(immediately: true)
            }
        }
    }

    nonisolated func session(_ session: WCSession, didReceiveApplicationContext applicationContext: [String: Any]) {
        let data = applicationContext["mailboxKey"] as? Data
        let paired = applicationContext["receiptPairing"] as? String
        Task { @MainActor in
            self.receiveReceiptPairing(paired)
            self.receiveMailboxKey(data)
            self.retryReceipts()
        }
    }

    nonisolated func sessionReachabilityDidChange(_ session: WCSession) {
        let reachable = session.isReachable
        Task { @MainActor in
            if reachable, self.instances.isEmpty { self.refreshInstances() }
            self.retryReceipts()
            self.checkWaiting(immediately: true)
            if reachable { self.voice.askAgain() }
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
