import AVFoundation
import Foundation
import Observation
import SHAFTKit

@MainActor
protocol CoworkSystem: AnyObject {
    /// The other app using the microphone, as last read in the background; `onMicrophoneUser` tells of a change.
    var microphoneUser: String? { get }
    /// The same, read now: before the microphone opens or a reply is said, a call that has just begun counts.
    func microphoneUserNow() -> String?
    var onMicrophoneUser: (@MainActor () -> Void)? { get set }
    var screenLocked: Bool { get }
    var recordingMeeting: Bool { get }
    func prepareDictation(language: VoiceLanguage) async throws
    func refuse(_ message: String)
    func makeDictation(language: VoiceLanguage, mayPrompt: Bool,
                       onAudio: (@Sendable (AVAudioPCMBuffer) -> Void)?) async throws -> (any TranscriptSource, VoiceAudioGraph)
    func playWaitingTick(at now: TimeInterval) -> Bool
    func stopWaitingTick()
    func playDone(onFinish: @escaping @MainActor () -> Void)
    /// A short confirmation the operator hears and sees at once: his name was heard, or his request was taken.
    func acknowledge(_ cue: CoworkCue, instance: String, text: String)
    /// Listening for this request is over without a send (it was dropped, let go empty, or paused): the
    /// "listening" confirmation goes at once (Daniele, 2026-12-14: "it must disappear as soon as it stops listening").
    func endListening()
    func speak(id: String, body: String, voice: String?, speed: Double, language: VoiceLanguage, client: APIClient,
               waitToPlay: @escaping @MainActor () async -> Bool, onFinish: @escaping @MainActor (Bool) -> Void)
    func speakSentence(id: String, body: String, voice: String?, speed: Double, language: VoiceLanguage,
                       client: APIClient, waitToPlay: @escaping @MainActor () async -> Bool,
                       onFinish: @escaping @MainActor (Bool, Bool) -> Void)
    var onUtterance: (@MainActor (CoworkPlaybackEvent) -> Void)? { get set }
    var sentenceWasHeard: Bool { get }
    func followReply(client: APIClient, target: ChatTarget) -> AsyncThrowingStream<ChatStreamEvent, Error>
    func stopOutput()
    func notify(id: String, target: ChatTarget, line: String)
    func notifyUnsent()
}

/// What Co-work confirms right away (Daniele, 2026-12-14: "otherwise I stay there not knowing whether it heard me").
enum CoworkCue: Equatable {
    case heard   // the instance's name (or the hold key) began a request
    case sent    // the request was taken and is on its way
    case waiting // only the dev log records it
    case ended   // listening stopped without a send (only the dev log records it)
}

@MainActor @Observable
final class CoworkSession {
    enum Mode: String, CaseIterable {
        case auto, manual, hold
        var title: String {
            switch self {
            case .auto: "Auto"
            case .manual: "Manual"
            case .hold: "Only while I hold the key"
            }
        }
    }

    enum Pause: Equatable {
        case otherApp(String), meeting, locked, shaftAudio, error(String), until(Date)

        var message: String {
            switch self {
            case .otherApp(let app): "\(app) is using the microphone."
            case .meeting: "A meeting is being recorded."
            case .locked: "The screen is locked."
            case .shaftAudio: "SHAFT audio is in use."
            case .error(let message): message
            case .until(let date): "until \(date.formatted(date: .abbreviated, time: .shortened))."
            }
        }

        /// The reason on its own, where nothing before it says "Paused:".
        var refusal: String {
            if case .until = self { return "Co-work is paused \(message)" }
            return message
        }
    }

    enum State: Equatable {
        case off, listening, hearing(String), sending, paused(Pause), speaking

        var showsBadge: Bool {
            switch self {
            case .listening, .hearing, .sending, .speaking: true
            default: false
            }
        }
    }

    struct Answer: Identifiable {
        let id: String
        let target: ChatTarget
        let line: String
        let route: CoworkDelivery.Delivery
    }

    private struct Outgoing {
        var message: OutgoingMessage
        let instance: String
        let language: VoiceLanguage
    }

    private struct Delivery {
        let id: String
        let target: ChatTarget
        let body: String
        let line: String
        let language: VoiceLanguage
        let arrived: TimeInterval
        var kind: CoworkDelivery.Delivery
    }

    private struct DailyThreads: Codable {
        let date: Date
        let device: String
        var ids: [String: String] = [:]
    }

    private(set) var enabled: Bool
    var instance: String {
        didSet {
            guard oldValue != instance else { return }
            if !devOverride { defaults.set(instance, forKey: "cowork.instance") }
            restartCapture()
        }
    }
    var language: VoiceLanguage {
        didSet {
            guard oldValue != language else { return }
            defaults.set(language.rawValue, forKey: "cowork.language")
            restartCapture()
            if enabled { prepareDictation() }
        }
    }
    var mode: Mode {
        didSet {
            guard oldValue != mode else { return }
            defaults.set(mode.rawValue, forKey: "cowork.mode")
            talkKey.reset()
            holding = false
            talkPending = false
            releasing?.cancel()     // a Hold release must not send what the next mode hears
            releasing = nil
            clear()
            tick()   // into hold mode the microphone closes; out of it, it opens
        }
    }
    var voiceReplies: Bool {
        didSet {
            defaults.set(voiceReplies, forKey: "cowork.voiceReplies")
            if !voiceReplies {
                system.stopWaitingTick()
                if playing { interruptDelivery() }
            }
        }
    }
    var waitingSound: Bool {
        didSet {
            defaults.set(waitingSound, forKey: "cowork.waitingSound")
            if !waitingSound { system.stopWaitingTick() }
        }
    }
    let shortcuts: CoworkShortcuts

    private(set) var queue = CoworkQueue()
    private(set) var answers: [Answer] = []
    /// The confirmation the menu bar shows for a moment (then nil again): no timer view in the label.
    private(set) var flash: CoworkCue?
    private var flashEnd: Task<Void, Never>?
    /// The request being spoken has been acknowledged as heard: one cue per request, not one per word.
    private var heardCued = false
    private(set) var pauseUntil: Date? {
        didSet {
            if oldValue != pauseUntil, !devOverride { defaults.set(pauseUntil, forKey: "cowork.pauseUntil") }
        }
    }

    var state: State {
        guard enabled else { return .off }
        if let blockage { return .paused(blockage) }
        if let startError { return .paused(.error(startError.message)) }
        if speechInterruption != nil { return .speaking }
        let draft = visibleDraft
        if !draft.isEmpty {
            return .hearing(draft.split(whereSeparator: \.isWhitespace).suffix(6).joined(separator: " "))
        }
        if sending != nil || submitting != nil { return .sending }
        return .listening
    }

    var status: String {
        switch state {
        case .off: "Off"
        case .listening where talkKey.latched && holding:
            "Listening — press \(shortcuts.holdDisplay) again to send"
        case .listening where preparing != nil: "Checking microphone permissions and speech model…"
        case .listening:
            mode == .hold && !holding ? (talkPending ? "Starting microphone…"
                                         : "Hold \(shortcuts.holdDisplay) to talk to \(spokenName)")
            : ready ? "Listening for \(spokenName)" : "Starting microphone…"
        case .hearing(let words): "Hearing: \(words)"
        case .sending: "Sending…"
        case .paused(let reason): "Paused: \(reason.message)"
        case .speaking: "Speaking"
        }
    }

    // Keep live words out of the developer log.
    var debugStatus: String {
        switch state {
        case .off: "Off"
        case .listening: "Listening"
        case .hearing: "Hearing"
        case .sending: "Sending"
        case .paused(let reason): "Paused: \(reason.message)"   // reasons name apps and settings, never speech
        case .speaking: "Speaking"
        }
    }

    var showsBadge: Bool { ready && state.showsBadge }

    func canPresentNotification(id: String) -> Bool {
        guard let answer = answers.first(where: { $0.id == id }), client === pairedStore()?.client else { return false }
        if enabled { updateBlockage(at: VoiceClock.now()) }
        if enabled, blockage == nil { return true }
        // The microphone can be claimed between submitting a local notification and its foreground callback.
        if !deferredNotes.contains(where: { $0.id == id }) { deferredNotes.append(answer) }
        return false
    }

    var canClearManually: Bool { enabled && mode == .manual && !holding && !visibleDraft.isEmpty }

    var canCancelTalk: Bool { holding || talkPending || releasing != nil }

    private let defaults: UserDefaults
    private let system: any CoworkSystem
    private let pairedStore: () -> InstancesStore?
    private var spokenName: String { VoiceSetup.spokenName(instance) }
    private var client: APIClient?
    private var refreshingInstances: Task<Void, Never>?
    private var lastRefresh = -Double.infinity
    private var devStartPending = false
    private var devOverride = false
    private var monitoring = false
    @ObservationIgnored private var defaultsObserver: NSObjectProtocol?
    private var monitor: Task<Void, Never>?
    private var pause = CoworkInputPause()
    private var blockage: Pause?
    private(set) var startError: VoiceStartProblem?
    private var preparing: Task<Void, Never>?
    private var retryAt: TimeInterval = 0
    private var retryDelay: TimeInterval = 1

    private var unsent: CoworkUnsent
    private var liveID: String?
    private var inFlight: Set<String> = []
    private var manualPausedAt: TimeInterval?
    private var notifiedUnsent = false

    var notSent: [CoworkUnsent.Item] {
        unsent.items.filter { $0.id != liveID && !inFlight.contains($0.id) }
    }

    var unsentStorageError: Bool { unsent.storageError }

    func canRetry(_ item: CoworkUnsent.Item) -> Bool {
        guard let client = pairedStore()?.client, self.client === client else { return false }
        return item.matches(client.credential)
    }

    func retry(_ item: CoworkUnsent.Item) {
        guard notSent.contains(item), canRetry(item), let client else { return }
        enqueueRequest(item, lastWord: VoiceClock.now(), client: client)
    }

    func discard(_ item: CoworkUnsent.Item) {
        guard notSent.contains(item) else { return }
        unsent.remove(item.id)
        queue.removeFailed(id: item.id)
    }

    private struct PendingSubmission {
        let saved: CoworkUnsent.Item
        let interrupted: Bool
        let prefix: String?
        let fallback: String?
        let kind: CoworkRefinement.Kind
        let instance: String
        let spokenName: String
        let language: VoiceLanguage
        let lastWord: TimeInterval
        let client: APIClient
        let transcription: Task<String?, Never>
        let manner: SpokenManner?
    }

    private static let refinementTimeoutFloor: Duration = .milliseconds(2500)
    /// Small lead-in before `capture.startedAt` so the leading consonant of the instance name is not clipped.
    private static let preRollLeadSeconds: TimeInterval = 0.3

    private var capture = CoworkCapture()
    private let segmentAudio = CoworkSegmentAudio()
    private var segmentChangedAt: TimeInterval?
    private var manualDraft = CoworkManualDraft()
    private var lastHeard: TimeInterval = 0
    /// What the replies say aloud and when: the microphone has no echo cancellation, so it hears them.
    private var ownVoice = CoworkOwnVoice()
    /// Its own speech ended then: results for audio before it are its voice, misheard ones too.
    private var ownVoiceUntil: TimeInterval = 0
    /// When each request's last word was said and when it was sent, until its answer is heard.
    private var waits: [String: (lastWord: TimeInterval, sent: TimeInterval, audible: Bool, offline: Bool)] = [:]
    private var lastWaitingTick: TimeInterval?
    private var tickAudio: ClosedRange<TimeInterval>?
    private var readied = -TimeInterval.infinity
    private var spokenDelivery: (instance: String, at: TimeInterval)?
    private var talkKey = CoworkTalkKey()
    private var talkKeyDown = false
    private var holding = false
    /// A request is waiting for the microphone to start.
    private var talkPending = false
    /// Hold mode: the key was let go; the last words are still coming before the request is taken.
    private var releasing: Task<Void, Never>?
    private var readySince: TimeInterval?
    private var ready: Bool { readySince != nil }
    private var captureID = 0
    private var source: (any TranscriptSource, VoiceAudioGraph)?
    private var starting: Task<Void, Never>?
    private var stopping: Task<Void, Never>?
    private var endTurn: Task<Void, Never>?

    private var threads: DailyThreads?
    private var pendingSubmissions: [PendingSubmission] = []
    private var submitting: Task<Void, Never>?
    private var outgoing: [Outgoing] = []
    private var sending: Task<Void, Never>?
    private var following: [String: Task<Void, Never>] = [:]
    private var deliveries: [Delivery] = []
    private var deferredNotes: [Answer] = []
    private struct LiveReply {
        let target: ChatTarget
        let language: VoiceLanguage
        var speech: CoworkSpeech
        var completion: CoworkSpeech.Completion?
    }

    private struct LivePlayback {
        let id: String
        let token = UUID()
        let sentence: CoworkSpeech.Sentence
        var admitted = false
    }

    private var liveReplies: [String: LiveReply] = [:]
    private var streaming: [String: Task<Void, Never>] = [:]
    private var preparingVoices: [String: Task<Void, Never>] = [:]
    private var livePlayback: LivePlayback?
    private var quietWake: Task<Void, Never>?
    private var playing = false
    private var playingCue = false
    private var speechInterruption: CoworkSpeechInterruption?

    init(defaults: UserDefaults = .standard, system: any CoworkSystem, unsentFile: URL? = nil, pairedStore: @escaping () -> InstancesStore?) {
        self.defaults = defaults
        self.system = system
        self.pairedStore = pairedStore
        #if DEBUG
        let dev = ProcessInfo.processInfo.environment["SHAFT_DEV_COWORK"] == "1"
        #else
        let dev = false
        #endif
        let file: URL?
        if dev {
            file = nil
        } else if let unsentFile {
            file = unsentFile
        } else if let directory = MacDevSession.directory {
            file = directory.appending(path: "cowork-unsent.json")
        } else {
            file = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first?
                .appending(path: "SHAFT").appending(path: "cowork-unsent.json")
        }
        unsent = CoworkUnsent(file: file)
        enabled = defaults.bool(forKey: "cowork.enabled")
        instance = defaults.string(forKey: "cowork.instance") ?? ""
        language = defaults.string(forKey: "cowork.language").flatMap(VoiceLanguage.init(rawValue:)) ?? .en
        mode = defaults.string(forKey: "cowork.mode").flatMap(Mode.init(rawValue:)) ?? .auto
        voiceReplies = defaults.object(forKey: "cowork.voiceReplies") == nil || defaults.bool(forKey: "cowork.voiceReplies")
        waitingSound = defaults.object(forKey: "cowork.waitingSound") == nil
            || defaults.bool(forKey: "cowork.waitingSound")
        shortcuts = CoworkShortcuts(defaults: defaults)
        pauseUntil = defaults.object(forKey: "cowork.pauseUntil") as? Date
        devOverride = dev
        system.onMicrophoneUser = { [weak self] in
            guard let self, enabled else { return }
            updateBlockage(at: VoiceClock.now())
        }
        system.onUtterance = { [weak self] event in
            guard let self, self.speechInterruption != nil else { return }
            switch event {
            case .started(let id, let text, let at):
                UXLog.shared.record(.voice, "speak", ["mode": .word("cowork")])
                self.ownVoice.started(id, text: text, at: at)
            case .finished(let id, let at): self.ownVoice.finished(id, at: at)
            }
        }
    }

    private func notifyUnsentIfNeeded() {
        guard !notifiedUnsent, !notSent.isEmpty else { return }
        notifiedUnsent = true
        system.notifyUnsent()
    }

    func startMonitoring() {
        guard !monitoring else { return }
        monitoring = true
        #if DEBUG
        devStartPending = ProcessInfo.processInfo.environment["SHAFT_DEV_COWORK"] == "1"
        if devStartPending {
            devOverride = true
            enabled = true
        }
        #endif
        defaultsObserver = NotificationCenter.default.addObserver(forName: UserDefaults.didChangeNotification,
                                                                  object: defaults, queue: .main) { [weak self] _ in
            Task { @MainActor in self?.defaultsChanged() }
        }
        defaultsChanged()
        observeMonitorInputs()
        notifyUnsentIfNeeded()
    }

    private func defaultsChanged() {
        guard monitoring else { return }
        segmentAudio.setEnabled(VoicePreferences.refineDictation(defaults: defaults))
        guard !devOverride else { return }
        let wanted = defaults.bool(forKey: "cowork.enabled")
        if wanted != enabled { setEnabled(wanted) }
    }

    private func observeMonitorInputs() {
        guard monitoring else { return }
        let (store, isEmpty) = withObservationTracking {
            let store = pairedStore()
            _ = unsent.needsFlushRetry
            return (store, notSent.isEmpty)
        } onChange: { [weak self] in
            Task { @MainActor in self?.observeMonitorInputs() }
        }
        if isEmpty { notifiedUnsent = false }
        updateConnection(to: store)
        updateMonitor()
    }

    private var needsMonitor: Bool { monitoring && (enabled || devStartPending || unsent.needsFlushRetry) }

    private func updateMonitor() {
        guard needsMonitor else {
            monitor?.cancel()
            monitor = nil
            return
        }
        guard monitor == nil else { return }
        monitor = Task { [weak self] in
            defer { if !Task.isCancelled { self?.monitor = nil } }
            while !Task.isCancelled, self?.needsMonitor == true {
                self?.tick()
                guard self?.needsMonitor == true else { return }
                do { try await Task.sleep(for: .seconds(1)) } catch { return }
            }
        }
    }

    func shutdown() {
        monitoring = false
        if let defaultsObserver { NotificationCenter.default.removeObserver(defaultsObserver) }
        defaultsObserver = nil
        updateMonitor()
        cancelPreparation()
        resetConnection()
    }

    func toggle() { setEnabled(!enabled) }

    func setEnabled(_ on: Bool) {
        let wasEnabled = enabled
        enabled = on
        if !devOverride { defaults.set(on, forKey: "cowork.enabled") }
        if on {
            pauseUntil = nil
        } else {
            for id in Array(waits.keys) { waits[id]?.audible = false }
            system.stopWaitingTick()
            cancelPreparation()
            stopCapture()
            interruptDelivery()
            quietWake?.cancel()
            quietWake = nil
        }
        resetRetry()
        updateConnection(to: pairedStore())
        if on, !wasEnabled { prepareDictation() }
        tick()
        updateMonitor()
    }

    #if DEBUG
    func setDevEnabled(_ on: Bool) {
        if !devOverride {
            resetConnection()
            unsent = CoworkUnsent(file: nil)
        }
        devOverride = true
        devStartPending = on && instance.isEmpty
        setEnabled(on)
    }
    #endif

    func pauseListening(until date: Date?) {
        if date.map({ $0 > Date() }) == true { clear() }
        pauseUntil = date
        tick()
    }

    func sendNow() {
        guard canCapture, mode == .manual, !holding, speechInterruption == nil else { return }
        expireManualDraft(at: VoiceClock.now())
        let prefix = manualDraft.text.isEmpty ? nil : manualDraft.text
        let segment = addressedSegment
        let began = capture.startedAt ?? VoiceClock.now()
        let delivered = spokenDelivery.flatMap { $0.instance == instance ? $0.at : nil }
        finishRequest(segment, kind: .addressed(at: began, deliveredAt: delivered), prefix: prefix)
    }

    func hold(_ down: Bool) {
        talkKeyDown = down
        if down { system.stopWaitingTick() }
        let now = VoiceClock.now()
        guard let action = down ? talkKey.press(at: now) : talkKey.release(at: now) else { return }
        applyTalkAction(action)
    }

    private func applyTalkAction(_ action: CoworkTalkKey.Action) {
        guard action != .latch else { return }
        if action == .begin {
            if enabled { updateBlockage(at: VoiceClock.now()) }
            let refusal: String?
            if !enabled { refusal = "Co-work is off." }
            else if let blockage { refusal = blockage.refusal }
            else if holding || talkPending || releasing != nil { refusal = "A request is already in progress." }
            else { refusal = nil }
            if let refusal {
                talkKey.reset()
                system.refuse(refusal)
                return
            }
            if speechInterruption != nil { interruptDelivery() }
            if startError != nil { resetRetry() }
            talkPending = true
            tick()
            beginTalkIfReady()
            return
        }
        if mode == .hold { lastHeard = VoiceClock.now() }
        if talkPending {
            refusePending("The microphone was not ready yet. Wait for the sound, then speak.")
            tick()
        } else if holding {
            if mode == .manual { expireManualDraft(at: VoiceClock.now()) }
            holding = false
            if mode != .hold {
                finishRequest(capture.text, kind: .direct)
                return
            }
            endTurn?.cancel()
            endTurn = nil
            releasing = Task { [weak self] in
                do { try await Task.sleep(for: .milliseconds(700)) } catch { return }   // the transcriber's last words
                guard !Task.isCancelled else { return }
                guard let self else { return }
                self.releasing = nil
                self.lastHeard = VoiceClock.now()   // the key was let go: a reply is said two seconds on
                self.finishRequest(self.capture.text, kind: .direct)
                self.tick()
            }
        }
    }

    private func refusePending(_ message: String) {
        guard talkPending else { return }
        talkPending = false
        talkKey.reset()
        system.refuse(message)
    }

    private func beginTalkIfReady() {
        guard talkPending, canCapture else { return }
        talkPending = false
        let now = VoiceClock.now()
        clear()
        capture.discard(before: now)
        segmentAudio.setEnabled(VoicePreferences.refineDictation(defaults: defaults))
        segmentAudio.beginImmediate(at: now)
        holding = true
        heardCued = true
        cue(.heard, text: "")
    }

    func clear() {
        manualDraft = CoworkManualDraft()
        manualPausedAt = nil
        clearSegment()
        endListeningCue()
    }

    func cancelTalk() {
        guard canCancelTalk else { return }
        system.stopWaitingTick()
        let now = VoiceClock.now()
        let started = holding || releasing != nil
        talkKey.reset()
        holding = false
        talkPending = false
        releasing?.cancel()
        releasing = nil
        if started { clear() } else { clearSegment() }   // a press that never listened leaves Manual's draft alone
        capture.discard(before: now)
        segmentAudio.discard(before: now)
        lastHeard = now
        tick()
    }

    private func clearSegment() {
        // Manual keeps listening for the rest of the request: its draft goes on until it is sent or cleared.
        if heardCued, mode != .manual || manualDraft.text.isEmpty { endListeningCue() }
        heardCued = false
        _ = capture.take()
        segmentAudio.cancelSegment(at: VoiceClock.now())
        segmentChangedAt = nil
        endTurn?.cancel()
        endTurn = nil
        syncLive()
    }

    private func expireManualDraft(at now: TimeInterval) {
        guard blockage == nil, startError == nil else { return }
        manualDraft.expire(at: now)
        syncLive()
        if !holding, releasing == nil, let segmentChangedAt, now - segmentChangedAt >= 60 { clearSegment() }   // a held or latched request waits for its key
    }

    private var addressedSegment: String? {
        guard let began = capture.startedAt else { return nil }
        let address = CoworkAddressing(names: [instance, spokenName])
        let last = spokenDelivery.flatMap { $0.instance == instance ? $0.at : nil }
        return address.request(in: capture.text, at: began, deliveredAt: last)
    }

    private var visibleDraft: String {
        if holding { return capture.text }
        let segment = addressedSegment ?? ""
        if mode == .auto || manualDraft.text.isEmpty { return segment }
        return segment.isEmpty ? manualDraft.text : manualDraft.text + " " + segment
    }

    private var canCapture: Bool {
        enabled && blockage == nil && startError == nil && ready
    }

    private func updateConnection(to store: InstancesStore?) {
        guard client !== store?.client else { return }
        resetConnection()
        client = store?.client
        notifyUnsentIfNeeded()
        if !devOverride, let data = defaults.data(forKey: "cowork.thread") {
            threads = try? JSONDecoder().decode(DailyThreads.self, from: data)
        }
    }

    private func tick() {
        if unsent.needsFlushRetry { unsent.flush() }
        let now = VoiceClock.now()
        if let store = pairedStore(), enabled || devStartPending {
            if let first = store.instances.first, devStartPending || instance.isEmpty {
                devStartPending = false
                instance = first.name
            } else if store.instances.isEmpty, refreshingInstances == nil, now - lastRefresh >= 5 {
                lastRefresh = now
                refreshingInstances = Task {
                    await store.refresh()
                    if !Task.isCancelled { refreshingInstances = nil }
                }
            }
        }

        guard enabled else { return }
        segmentAudio.setEnabled(VoicePreferences.refineDictation(defaults: defaults))
        if let pauseUntil, pauseUntil <= Date() { self.pauseUntil = nil }
        updateBlockage(at: now)
        if mode == .manual, ready { expireManualDraft(at: now) }
        let wanted = mode != .hold || talkPending || holding || releasing != nil
        if blockage == nil, preparing == nil, now >= retryAt, wanted { startCapture() }
        if !wanted, ready || starting != nil { stopCapture() }   // hold mode: the microphone is off between holds
        routeDelivery(at: now)
        updateWaitingSound(at: VoiceClock.now())
    }

    func updateWaitingSound(at now: TimeInterval) {
        guard enabled, waitingSound, voiceReplies, !waits.isEmpty else { return }
        // The level meter can hear speech before the transcriber returns its first words.
        let heardVoice = source?.0.voicedUntil.map { now - $0 < 2 } ?? false
        // Its voice may still be on its way from the server: until its first sound the operator is waiting.
        let preparing = playing ? (livePlayback?.id ?? deliveries.first?.id).flatMap { waits[$0] == nil ? nil : $0 } : nil
        let blocked = blockage != nil || startError != nil || (playing && preparing == nil) || playingCue || talkKeyDown || talkKey.latched
            || !manualDraft.text.isEmpty
            || quietForSpeech(at: now) < 2 || heardVoice
        var waiting = Set(queue.active.filter { $0.state != .sending }.map(\.id))
        if let preparing { waiting.insert(preparing) }
        let lastWords = waiting.compactMap { id -> TimeInterval? in
            guard let wait = waits[id], wait.audible, !wait.offline else { return nil }
            return wait.lastWord
        }
        // The monitor polls all enabled modes once a second. Event-driven ticks can also find a sound due.
        let decision = CoworkWaitingSound.decide(at: now, lastWords: lastWords,
                                                 lastTick: lastWaitingTick, blocked: blocked)
        if decision.tick, system.playWaitingTick(at: now) {
            lastWaitingTick = now
            tickAudio = GeneratedVoiceSounds.waitingTickPickup(at: now)
        }
    }

    private func updateBlockage(at now: TimeInterval, lookingNow: Bool = false) {
        let external = pause.update(otherApp: lookingNow ? system.microphoneUserNow() : system.microphoneUser, at: now)
        let owner = IOSAudioUse.shared.owner
        let meeting = owner == .meeting || system.recordingMeeting
        let next: Pause?
        if meeting {
            next = .meeting
        } else if let external {
            next = .otherApp(external)
        } else if system.screenLocked {
            next = .locked
        } else if let owner, owner != .cowork {
            next = .shaftAudio
        } else if IOSAudioUse.shared.isReadingAloud {
            next = .shaftAudio
        } else if let pauseUntil, pauseUntil > Date() {
            next = .until(pauseUntil)
        } else if let store = pairedStore(), client === store.client,
                  store.instances.contains(where: { $0.name == instance }), !devStartPending {
            next = nil
        } else {
            next = .error("Choose a paired instance in Co-work settings.")
        }
        if let next { block(next, asNote: meeting || external != nil) }
        else { blockage = nil }
    }

    private func block(_ reason: Pause, asNote: Bool) {
        blockage = reason
        system.stopWaitingTick()
        refusePending(reason.refusal)
        if ready || starting != nil {
            if case .until = reason {
                stopCapture()
            } else {
                preserveInterruptedRequest()
                stopCapture(preserveDraft: mode == .manual)
            }
        }
        if asNote {
            for index in deliveries.indices {
                if case .otherApp = reason, deliveries[index].kind == .voice { continue }
                deliveries[index].kind = CoworkDeliveryRoute.deferAsNote(deliveries[index].kind, microphoneBusy: true)
            }
        }
        if case .otherApp = reason, speechInterruption == nil, !playingCue { return }
        interruptDelivery()
    }

    private func restartCapture() {
        stopCapture()
        resetRetry()
    }

    private func resetRetry() {
        retryAt = 0
        retryDelay = 1
        startError = nil
    }

    private func cancelPreparation() {
        preparing?.cancel()
        preparing = nil
    }

    func prepareDictation() {
        guard enabled else { return }
        cancelPreparation()
        if starting != nil || ready { stopCapture(preserveDraft: mode == .manual) }
        resetRetry()
        let language = language
        preparing = Task {
            do {
                try await system.prepareDictation(language: language)
                guard !Task.isCancelled else { return }
            } catch {
                guard !Task.isCancelled else { return }
                let problem = error as? VoiceStartProblem ?? VoiceStartProblem(message: error.localizedDescription, fix: nil)
                refusePending(problem.message)
                recordStartFailure(problem)
            }
            preparing = nil
            tick()
        }
    }

    private func startCapture() {
        guard !ready, starting == nil, stopping == nil else { return }
        let audio = IOSAudioUse.shared
        guard audio.claimCowork(yield: { [weak self] next in
            self?.block(next == .meeting ? .meeting : .shaftAudio, asNote: next == .meeting)
        }) else { return }
        let id = captureID
        let language = language
        segmentAudio.reset()
        segmentAudio.setEnabled(VoicePreferences.refineDictation(defaults: defaults))
        let audioTap = segmentAudio.audioTap
        // Automatic listening restored at launch must not ask for permissions.
        let mayPrompt = talkPending
        starting = Task { [self] in
            defer { if id == captureID { starting = nil } }
            do {
                let (transcriber, graph) = try await system.makeDictation(language: language, mayPrompt: mayPrompt, onAudio: audioTap)
                guard id == captureID, !Task.isCancelled else { graph.retireMicrophone(); return }
                // A permission or model check may have taken longer than the poll interval.
                updateBlockage(at: VoiceClock.now(), lookingNow: true)
                guard id == captureID else { graph.retireMicrophone(); return }
                source = (transcriber, graph)
                measureManner(for: instance)
                let onResult: @Sendable (TranscriptEvent) -> Void = { [weak self] event in
                    Task { @MainActor in self?.heard(event, captureID: id) }
                }
                if let recoverable = transcriber as? any RecoverableTranscriptSource {
                    try await recoverable.start(language: language, onFailure: { [weak self] problem in
                        Task { @MainActor in self?.captureFailed(VoiceStartProblem(message: problem, fix: nil), id: id) }
                    }, onResult: onResult)
                } else {
                    try await transcriber.start(language: language, onResult: onResult)
                }
                guard id == captureID else { return }
                updateBlockage(at: VoiceClock.now(), lookingNow: true)   // a call or the lock may have come while it started
                guard id == captureID else { return }
                let now = VoiceClock.now()
                readySince = now
                UXLog.shared.record(.voice, "open", ["mode": .word("cowork")])
                lastHeard = now
                if let paused = manualPausedAt {
                    manualDraft.resume(after: now - paused)
                    manualPausedAt = nil
                }
                startError = nil
                retryAt = 0
                beginTalkIfReady()
            } catch {
                captureFailed(error as? VoiceStartProblem ?? VoiceStartProblem(message: error.localizedDescription, fix: nil), id: id)
            }
        }
    }

    /// The operator's switch for this instance, asked for when it is not known yet: the microphone never waits for it.
    private func measureManner(for instance: String) {
        guard let client else { return }
        source?.0.measureManner(client.hearsManner(instance))
        guard client.knownVoices(instance) == nil else { return }
        Task { [weak self] in
            _ = await client.voices(instance, within: .seconds(5))
            self?.source?.0.measureManner(client.hearsManner(instance))
        }
    }

    private func captureFailed(_ problem: VoiceStartProblem, id: Int) {
        guard id == captureID else { return }
        if let readySince, VoiceClock.now() - readySince >= 10 { retryDelay = 1 }
        refusePending(problem.message)
        preserveInterruptedRequest()
        stopCapture(preserveDraft: mode == .manual)
        interruptDelivery()
        recordStartFailure(problem)
    }

    private func recordStartFailure(_ problem: VoiceStartProblem) {
        system.stopWaitingTick()
        startError = problem
        retryAt = VoiceClock.now() + retryDelay
        retryDelay = min(retryDelay * 2, 30)
    }

    private func stopCapture(preserveDraft: Bool = false) {
        captureID += 1
        spokenDelivery = nil
        if let readySince {
            let ms = Int((VoiceClock.now() - readySince) * 1000)
            UXLog.shared.record(.voice, "end", ms: ms, ["mode": .word("cowork")])
        }
        readySince = nil
        talkKey.reset()
        holding = false
        talkPending = false
        releasing?.cancel()
        releasing = nil
        if preserveDraft {
            clearSegment()
            unsent.flush()
            endListeningCue()
        } else {
            clear()
        }
        capture = CoworkCapture()
        segmentAudio.reset()
        let start = starting
        starting = nil
        start?.cancel()
        let old = source
        source = nil
        old?.1.retireMicrophone()
        IOSAudioUse.shared.release(.cowork)
        guard start != nil || old != nil else { return }
        let previous = stopping
        stopping = Task {
            await previous?.value
            await start?.value
            await old?.0.stop()
            stopping = nil
            if talkPending { tick() }
        }
    }

    private func heard(_ event: TranscriptEvent, captureID id: Int) {
        guard id == captureID, canCapture else { return }
        if mode == .hold, !holding, releasing == nil { return }   // between holds nothing is heard
        let now = VoiceClock.now()
        let hasWords = event.text.contains { $0.isLetter || $0.isNumber }
        // A punctuation result for the tick alone can otherwise open a draft or reschedule the turn's end.
        if !hasWords, let audio = event.audio, let tickAudio,
           tickAudio.contains(audio.lowerBound), tickAudio.contains(audio.upperBound) { return }
        if hasWords { system.stopWaitingTick() }
        if speechInterruption != nil {
            let name = livePlayback.flatMap { liveReplies[$0.id]?.target.instance } ?? deliveries.first?.target.instance ?? instance
            if speechInterruption?.shouldStop(for: event, name: name, ownVoice: ownVoice,
                                                 sounds: source?.0.sounds(after: now - HeardSound.keptS) ?? []) == true {
                lastHeard = now
                interruptDelivery()
                routeDelivery(at: now)
            }
            return
        }
        // A late echo must not start a follow-up or delay the next sentence.
        if capture.text.isEmpty, !holding, releasing == nil, ownVoice.isOwn(event) { return }
        // Counted, its own voice held back every next sentence of an answer by two seconds.
        let own = event.audio.map { $0.upperBound <= ownVoiceUntil } == true
        if !own, hasWords { lastHeard = now }
        if mode == .manual { expireManualDraft(at: now) }
        if capture.apply(event) {
            segmentChangedAt = now
            if mode == .manual, !holding, addressedSegment != nil { manualDraft.noteAddressedWords(at: now) }
        }
        if !holding, let began = capture.startedAt, VoicePreferences.refineDictation(defaults: defaults) {
            segmentAudio.beginSegment(from: began - Self.preRollLeadSeconds)
        }
        if !heardCued, holding || addressedSegment != nil {   // heard the name: say so now, not after the pause
            heardCued = true
            cue(.heard, text: holding ? "" : (addressedSegment ?? ""))
        }
        syncLive()
        if holding || addressedSegment != nil { getReady(for: capture.text, at: now) }
        // While the Talk key holds (or latches) listening, silence before the first word keeps the request, its
        // "heard" cue and its audio for the refined transcript: clearing would pop the cue again at every pause.
        guard !capture.text.isEmpty else {
            if !holding, releasing == nil { clearSegment() }
            return
        }
        guard !holding, releasing == nil else { return }
        if mode == .manual, event.isFinal {
            finishSegment()
            return
        }
        endTurn?.cancel()
        let pause = SmartPause.endDelay(for: capture.text, language: language)
        let latest = lastHeard + pause
        // The words come up to a second after they were said; the microphone knows when the operator stopped. Once no
        // word came for a moment, the pause counts from there (VoiceTurn.quiet). Still speaking, with words to come,
        // he gets up to a second more.
        let covered = event.audio?.upperBound ?? 0
        endTurn = Task { [weak self] in
            while true {
                guard let self, !Task.isCancelled else { return }
                let now = VoiceClock.now()
                var due = latest
                if let voiced = source?.0.voicedUntil, voiced > lastHeard - 1.3 {
                    due = covered >= voiced - VoiceTurn.settleS
                        ? min(latest, max(voiced + pause, lastHeard + VoiceTurn.settleS))
                        : max(latest, min(voiced + pause, latest + 1))
                }
                if now >= due { return finishSegment() }
                do { try await Task.sleep(for: .seconds(min(due - now, 0.1))) } catch { return }
            }
        }
    }

    /// The operator is speaking to the instance: its server gets the reply ready for the words so far, at the first
    /// ones and every few seconds of a long request, so that none of it waits for the last one.
    private func getReady(for text: String, at now: TimeInterval) {
        guard let client, now - readied >= 5, text.split(separator: " ").count >= 3 else { return }
        readied = now
        let instance = instance
        Task {
            let day = Calendar.current.startOfDay(for: Date()), device = client.credential.device
            let cache = threads.flatMap { $0.date == day && $0.device == device ? $0 : nil } ?? DailyThreads(date: day, device: device)
            do {
                var cid = cache.ids[instance]
                if cid == nil { cid = try await fetchThread(for: instance, cache: cache, client: client) }
                try await client.warmVoice(instance, cid: cid, text: text)
            } catch { }                          // it only saves time
        }
    }

    private func endListeningCue() {
        guard flash == .heard else { return }   // a "sent" confirmation stays its moment
        flash = nil
        flashEnd?.cancel()
        system.endListening()
    }

    private func cue(_ kind: CoworkCue, text: String) {
        flash = kind
        flashEnd?.cancel()
        if kind == .heard {
            if let client, VoicePreferences.refineDictation(defaults: defaults) {
                Task { await client.warmTranscription() }
            }
            system.acknowledge(kind, instance: spokenName, text: text)
            return
        }   // shown while heard
        flashEnd = Task { [weak self] in
            do { try await Task.sleep(for: .seconds(kind == .sent ? 2 : 4)) } catch { return }
            self?.flash = nil
        }
        system.acknowledge(kind, instance: spokenName, text: text)
    }

    private func finishSegment() {
        if mode == .auto {
            let began = capture.startedAt ?? VoiceClock.now()
            let delivered = spokenDelivery.flatMap { $0.instance == instance ? $0.at : nil }
            finishRequest(addressedSegment, kind: .addressed(at: began, deliveredAt: delivered))
            return
        }
        if let (command, remaining) = CoworkCapture.command(in: capture.text, addressedTo: instance) {
            if command == .clear {
                clear()
            } else {
                let prefix = manualDraft.text.isEmpty ? nil : manualDraft.text
                finishRequest(remaining, kind: .manualCommand(instance: instance), prefix: prefix)
            }
        } else {
            manualDraft.append(addressedSegment, at: segmentChangedAt ?? VoiceClock.now())
            clearSegment()
        }
    }

    private func syncLive() {
        let segment = holding || releasing != nil ? capture.text : addressedSegment
        let prefix = mode == .manual && !holding && releasing == nil ? manualDraft.text : nil
        guard let text = CoworkRefinement.combine(prefix: prefix, segment: segment), let client else {
            if let liveID { unsent.remove(liveID); self.liveID = nil }
            return
        }
        var item = unsent.items.first { $0.id == liveID } ??
            CoworkUnsent.Item(text: text, instance: instance, language: language, credential: client.credential)
        item.text = text
        liveID = item.id
        unsent.put(item)
    }

    private func preserveInterruptedRequest() {
        let now = VoiceClock.now()
        if holding || releasing != nil {
            finishRequest(capture.text, kind: .direct, interrupted: true)
        } else if mode == .manual {
            if CoworkCapture.command(in: capture.text, addressedTo: instance)?.0 == .clear {
                clear()
            } else {
                if let segment = addressedSegment {
                    manualDraft.append(segment, at: now)
                }
                manualPausedAt = manualPausedAt ?? now
            }
        } else if mode == .auto, addressedSegment != nil {
            let delivered = spokenDelivery.flatMap { $0.instance == instance ? $0.at : nil }
            finishRequest(addressedSegment, kind: .addressed(at: capture.startedAt ?? now, deliveredAt: delivered),
                          interrupted: true)
        }
        unsent.flush()
    }

    private func finishRequest(_ resolved: String?, kind: CoworkRefinement.Kind, prefix: String? = nil, interrupted: Bool = false) {
        let now = VoiceClock.now()
        let refineEnabled = VoicePreferences.refineDictation(defaults: defaults)
        let audioCapture: DictationAudioCapture? = refineEnabled ? segmentAudio.takeCapture(at: now) : nil
        let targetInstance = instance
        let targetSpokenName = spokenName
        let targetLanguage = language
        let lastWord = min(now, source?.0.voicedUntil.flatMap { $0 > lastHeard - 2 ? $0 : nil } ?? lastHeard)
        let savedLive = unsent.items.first { $0.id == liveID }
        // Before the capture is cleared; with the name he called it by, which `fitted` takes out with the words not sent.
        let manner = capture.startedAt.flatMap { began in
            source?.0.manner(of: SaidTurn(pieces: [.init(text: capture.text, audio: min(began, lastWord)...lastWord)],
                                          endedAt: lastWord, playing: ownVoice.played(until: now)))
        }
        liveID = nil
        clear()
        if !interrupted { updateBlockage(at: now) }
        let cutOff = interrupted || !canCapture
        if !interrupted, pauseUntil.map({ $0 > Date() }) == true {
            if let savedLive { unsent.remove(savedLive.id) }
            return
        }
        guard let client else { return }

        let addressing = CoworkAddressing(names: [targetInstance, targetSpokenName])
        let segment = CoworkRefinement.resolve(whisper: nil, fallback: resolved, kind: kind, addressing: addressing)
        let fallback = CoworkRefinement.combine(prefix: prefix, segment: segment)
        if cutOff, mode == .manual, kind != .direct {
            manualDraft.append(fallback, at: now)
            manualPausedAt = now
            liveID = savedLive?.id
            syncLive()
            unsent.flush()
            return
        }
        let shouldTranscribe: Bool
        switch kind {
        case .direct: shouldTranscribe = audioCapture != nil
        case .addressed, .manualCommand: shouldTranscribe = audioCapture != nil && segment != nil
        }
        guard shouldTranscribe || fallback != nil else {
            if let savedLive { unsent.remove(savedLive.id) }
            return
        }

        var saved = savedLive ?? CoworkUnsent.Item(text: "", instance: targetInstance,
                                                  language: targetLanguage, credential: client.credential)
        saved.text = fallback.map { cutOff ? $0 + "\n\n" + CoworkUnsent.cutOffLine : $0 } ?? ""
        if !saved.text.isEmpty { unsent.put(saved, immediately: true) }
        inFlight.insert(saved.id)

        if !shouldTranscribe, pendingSubmissions.isEmpty {
            enqueueRequest(saved, lastWord: lastWord, client: client, manner: manner)
            return
        }
        let task = Task<String?, Never> {
            guard shouldTranscribe, let audioCapture else { return nil }
            return await Self.transcribeWithTimeout(
                client: client, capture: audioCapture, language: targetLanguage,
                instance: targetInstance, timeoutFloor: Self.refinementTimeoutFloor
            )
        }
        pendingSubmissions.append(PendingSubmission(
            saved: saved, interrupted: cutOff, prefix: prefix, fallback: resolved, kind: kind,
            instance: targetInstance, spokenName: targetSpokenName,
            language: targetLanguage, lastWord: lastWord, client: client, transcription: task,
            manner: manner
        ))
        drainSubmissions()
    }

    private func drainSubmissions() {
        guard submitting == nil else { return }
        submitting = Task { [weak self] in
            // Keep the refining item pending until it can be enqueued, so reset can release its id too.
            while !Task.isCancelled, let self, let item = self.pendingSubmissions.first {
                let transcription = item.transcription
                let whisper = await withTaskCancellationHandler {
                    await transcription.value
                } onCancel: {
                    transcription.cancel()
                }
                guard !Task.isCancelled else { return }
                self.pendingSubmissions.removeFirst()
                guard self.client === item.client else {
                    self.inFlight.remove(item.saved.id)
                    continue
                }
                let addressing = CoworkAddressing(names: [item.instance, item.spokenName])
                let segment = CoworkRefinement.resolve(whisper: whisper, fallback: item.fallback,
                                                       kind: item.kind, addressing: addressing)
                guard let request = CoworkRefinement.combine(prefix: item.prefix, segment: segment) else {
                    self.unsent.remove(item.saved.id)
                    self.inFlight.remove(item.saved.id)
                    continue
                }
                var saved = item.saved
                saved.text = item.interrupted ? request + "\n\n" + CoworkUnsent.cutOffLine : request
                self.enqueueRequest(saved, lastWord: item.lastWord, client: item.client, manner: item.manner)
            }
            if !Task.isCancelled, let self { self.submitting = nil }
        }
    }

    private func enqueueRequest(_ item: CoworkUnsent.Item, lastWord: TimeInterval, client: APIClient,
                                manner: SpokenManner? = nil) {
        guard item.matches(client.credential) else {
            inFlight.remove(item.id)
            return
        }
        unsent.put(item, immediately: true)
        inFlight.insert(item.id)
        var message = OutgoingMessage(mid: item.id, text: item.text, mode: .queue, voice: true)
        message.manner = manner?.fitted(to: item.text)
        queue.removeFailed(id: item.id)
        waits[message.mid] = (lastWord, VoiceClock.now(), enabled, false)
        cue(.sent, text: item.text)
        queue.enqueue(message, created: VoiceClock.now())
        outgoing.append(Outgoing(message: message, instance: item.instance, language: item.language))
        if sending == nil {
            sending = Task {
                while !Task.isCancelled, !outgoing.isEmpty {
                    await send(outgoing.removeFirst(), client: client)
                }
                if !Task.isCancelled { sending = nil }
            }
        }
    }

    private nonisolated static func transcribeWithTimeout(
        client: APIClient, capture: DictationAudioCapture, language: VoiceLanguage,
        instance: String, timeoutFloor: Duration
    ) async -> String? {
        guard !Task.isCancelled, let wav = capture.finish(), !Task.isCancelled else { return nil }
        let timeout = DictationRefinementBudget.timeout(
            floor: timeoutFloor, audioSeconds: DictationRefinementBudget.audioSeconds(in: wav)
        )
        return await withTaskGroup(of: String?.self) { group in
            group.addTask {
                guard !Task.isCancelled else { return nil }
                return try? await client.transcribe(clip: wav, language: language, instance: instance)
            }
            group.addTask {
                try? await Task.sleep(for: timeout)
                return nil
            }
            let result = await group.next() ?? nil
            group.cancelAll()
            return result
        }
    }

    private func send(_ work: Outgoing, client: APIClient) async {
        let id = work.message.mid
        let storage = unsent
        preparingVoices[id] = Task {
            _ = await client.voices(work.instance, within: .seconds(2))
            source?.0.measureManner(client.hearsManner(work.instance))     // switched meanwhile
            if !Task.isCancelled { preparingVoices[id] = nil }
        }
        do {
            let day = Calendar.current.startOfDay(for: Date())
            let device = client.credential.device
            var cache = threads ?? DailyThreads(date: day, device: device)
            if cache.date != day || cache.device != device { cache = DailyThreads(date: day, device: device) }
            var message = work.message
            let response: SendResponse
            do {
                if let cached = cache.ids[work.instance] {
                    message.cid = cached
                } else {
                    message.cid = try await fetchThread(for: work.instance, cache: cache, client: client)
                }
                response = try await client.send(work.instance, message)
            } catch let error as APIError where cache.ids[work.instance] != nil && error.coworkThreadUnavailable {
                try Task.checkCancellation()
                cache.ids[work.instance] = nil
                saveThreads(cache)
                message.cid = try await fetchThread(for: work.instance, cache: cache, client: client)
                response = try await client.send(work.instance, message)
            }
            storage.remove(id)
            inFlight.remove(id)
            try Task.checkCancellation()
            queue.transition(id: id, to: .queued)
            let target = ChatTarget(instance: work.instance, cid: response.chat ?? message.cid)
            following[id] = Task {
                await follow(id: id, language: work.language, target: target, client: client)
                if !Task.isCancelled { following[id] = nil }
            }
        } catch {
            inFlight.remove(id)
            if !Task.isCancelled {
                waits[id] = nil
                notifyUnsentIfNeeded()
                preparingVoices.removeValue(forKey: id)?.cancel()
                queue.transition(id: id, to: .failed(reason: error.localizedDescription))
            }
        }
    }

    private func fetchThread(for instance: String, cache: DailyThreads, client: APIClient) async throws -> String {
        let id = try await client.coworkThread(instance: instance).id
        try Task.checkCancellation()
        var cache = cache
        cache.ids[instance] = id
        saveThreads(cache)
        return id
    }

    private func saveThreads(_ cache: DailyThreads) {
        threads = cache
        if !devOverride { defaults.set(try? JSONEncoder().encode(cache), forKey: "cowork.thread") }
    }

    private func follow(id: String, language: VoiceLanguage, target: ChatTarget, client: APIClient) async {
        defer { streaming.removeValue(forKey: id)?.cancel() }
        do {
            for try await event in FeedPoll(client: client, instance: target.instance, cid: target.cid) {
                guard !Task.isCancelled, pairedStore()?.client === client else { return }
                guard case .feed(let feed) = event else {
                    waits[id]?.offline = true   // a tick would say it is being worked on
                    continue
                }
                waits[id]?.offline = false
                if let reply = feed.coworkReply(to: id) {
                    streaming.removeValue(forKey: id)?.cancel()
                    if let failure = reply.failure {
                        if waits.removeValue(forKey: id)?.audible == true { system.stopWaitingTick() }
                        discardLive(id)
                        queue.transition(id: id, to: .failed(reason: failure.detail))
                        return
                    }
                    let parsed = CoworkDelivery.parse(reply.content)
                    let body = reply.aloud ?? parsed.body
                    let kind = reply.delivery.flatMap(CoworkDelivery.Delivery.init(rawValue:)) ?? parsed.0 ?? .note
                    let now = VoiceClock.now()
                    if enabled { updateBlockage(at: now) }
                    let deferAsNote = switch blockage {
                    case .otherApp: kind != .voice
                    case .meeting: true
                    default: !enabled
                    }
                    if let live = liveReplies[id] {
                        var updated = live
                        updated.completion = updated.speech.complete(body: body, kind: kind, at: now)
                        liveReplies[id] = updated
                    }
                    deliveries.append(Delivery(id: id, target: target, body: body, line: Self.line(parsed.body),
                                               language: language,
                                               arrived: now, kind: CoworkDeliveryRoute.deferAsNote(
                                                   kind, microphoneBusy: deferAsNote)))
                    routeDelivery(at: now)
                    return
                }
                if feed.coworkIsWorking(on: id) {
                    queue.transition(id: id, to: .working)
                    if liveReplies[id] == nil {
                        beginStream(id: id, language: language, target: target, client: client)
                    }
                }
            }
            if !Task.isCancelled { silenceWait(for: id) }
        } catch {
            if !Task.isCancelled {
                streaming.removeValue(forKey: id)?.cancel()
                if waits.removeValue(forKey: id)?.audible == true { system.stopWaitingTick() }
                discardLive(id)
                queue.transition(id: id, to: .failed(reason: error.localizedDescription))
            }
        }
    }

    /// The stream open now is this request's reply: the feed just said so, and the first event names it.
    private func beginStream(id: String, language: VoiceLanguage, target: ChatTarget, client: APIClient) {
        liveReplies[id] = LiveReply(target: target, language: language, speech: CoworkSpeech(language: language))
        streaming[id] = Task {
            var ended = false, named: String?, resting: Task<Void, Never>?
            defer { resting?.cancel() }
            do {
                for try await event in system.followReply(client: client, target: target) {
                    guard !Task.isCancelled, liveReplies[id] != nil else { return }
                    if named == nil { named = event.reply }
                    guard event.reply == named else { break }
                    let pending = liveReplies[id]?.speech.pending.first
                    liveReplies[id]?.speech.receive(event, at: VoiceClock.now())
                    if event.type == .end { ended = event.failure == nil }
                    resting?.cancel()
                    if event.type == .draft {
                        resting = Task {
                            do { try await Task.sleep(for: .milliseconds(400)) } catch { return }
                            liveReplies[id]?.speech.rest(at: VoiceClock.now())
                            tick()
                        }
                    }
                    if pending != liveReplies[id]?.speech.pending.first || event.type == .stepEnd || event.type == .answer {
                        tick()
                    }
                }
            } catch { }
            guard !Task.isCancelled else { return }
            if !ended { liveReplies[id]?.speech.streamFailed() }
            tick()
        }
    }

    private func discardLive(_ id: String) {
        if livePlayback?.id == id { interruptDelivery() }
        liveReplies[id] = nil
        preparingVoices.removeValue(forKey: id)?.cancel()
    }

    private func scheduleQuiet(at now: TimeInterval) {
        quietWake?.cancel()
        let delay = lastHeard + 2 - now
        guard delay > 0 else { return }
        quietWake = Task { [weak self] in
            do { try await Task.sleep(for: .seconds(delay)) } catch { return }
            self?.tick()
        }
    }

    private func routeLive(_ id: String, at now: TimeInterval, client: APIClient) {
        guard let live = liveReplies[id], let sentence = live.speech.pending.first,
              live.speech.canStart(sentence, at: now),
              enabled, voiceReplies, blockage == nil else { return }
        guard quietForSpeech(at: now) >= 2 else { scheduleQuiet(at: now); return }
        let playback = LivePlayback(id: id, sentence: sentence)
        livePlayback = playback
        playing = true
        system.speakSentence(id: id, body: sentence.text,
                             voice: client.cachedVoice(live.target.instance, language: live.language)?.identifier,
                             speed: client.cachedSpeed(live.target.instance), language: live.language, client: client,
                             waitToPlay: { [weak self] in
            guard let self else { return false }
            return await self.waitToSpeakLive(playback)
        }) { [weak self] heard, finished in
            guard let self, livePlayback?.token == playback.token else { return }
            let admitted = livePlayback?.admitted == true
            livePlayback = nil
            playing = false
            speechInterruption = nil
            if admitted {                        // what it said itself is not the start of a request
                let now = VoiceClock.now()
                ownVoiceUntil = now
                ownVoice.cut(at: now)
                capture.discard(before: now)
                segmentAudio.discard(before: now)
            }
            if !finished, admitted {
                if !heard { liveReplies[id]?.speech.didNotSpeak(sentence) }
                interruptLive(id)
            } else if !finished, liveReplies[id]?.speech.canStart(sentence, at: VoiceClock.now()) == true {
                interruptLive(id)
            }
            tick()
        }
    }

    private func interruptLive(_ id: String) {
        // Changed on a copy: `liveReplies[id]?.x = ` holds the dictionary while its right side runs, and a read of it
        // there aborts the app (1.12.0, the Talk key pressed during the end of an answer).
        guard var live = liveReplies[id] else { return }
        live.speech.interrupt()
        if live.completion == .spoken { live.completion = live.speech.hasSpoken ? .note : .regular }
        liveReplies[id] = live
    }

    private func waitToSpeakLive(_ playback: LivePlayback) async -> Bool {
        while !Task.isCancelled, livePlayback?.token == playback.token {
            let now = VoiceClock.now()
            updateBlockage(at: now)
            guard livePlayback?.token == playback.token, enabled, voiceReplies,
                  liveReplies[playback.id]?.speech.canStart(playback.sentence, at: now) == true else { return false }
            if let delivery = deliveries.first, delivery.id == playback.id, now - delivery.arrived >= 30 { return false }
            if blockage == nil, quietForSpeech(at: now) >= 2 {
                updateBlockage(at: now, lookingNow: true)
                guard blockage == nil else { continue }
                clearSegment()
                liveReplies[playback.id]?.speech.start(playback.sentence)
                livePlayback?.admitted = true
                reportWait(for: playback.id, at: now)
                speechInterruption = CoworkSpeechInterruption(playbackStartedAt: now)
                return true
            }
            do { try await Task.sleep(for: .milliseconds(100)) } catch { return false }
        }
        return false
    }

    private func routeDelivery(at now: TimeInterval) {
        if let playback = livePlayback, !playback.admitted,
           liveReplies[playback.id]?.speech.canStart(playback.sentence, at: now) != true {
            interruptDelivery()
        }
        if livePlayback == nil, let next = deliveries.first, next.kind == .voice, speechInterruption == nil,
           liveReplies[next.id]?.completion != .spoken, now - next.arrived >= 30 {
            interruptDelivery()
            deliveries[0].kind = .note
        }
        guard !playing, !playingCue else { return }
        if enabled, blockage == nil, !deferredNotes.isEmpty {
            let note = deferredNotes.removeFirst()
            system.stopWaitingTick()
            system.notify(id: note.id, target: note.target, line: note.line)
            return
        }
        guard let client else { return }
        if let first = queue.active.first?.id, liveReplies[first]?.speech.hasSpoken == true,
           let index = deliveries.firstIndex(where: { $0.id == first }), index > 0 {
            let delivery = deliveries.remove(at: index)
            deliveries.insert(delivery, at: 0)
        }
        guard let next = deliveries.first else {
            if let id = queue.active.first?.id { routeLive(id, at: now, client: client) }
            return
        }
        if let earliest = queue.active.first?.id, earliest != next.id,
           liveReplies[earliest]?.speech.hasSpoken == true, !deliveries.contains(where: { $0.id == earliest }) {
            routeLive(earliest, at: now, client: client)
            return
        }
        if let live = liveReplies[next.id] {
            switch live.completion {
            case .spoken:
                if live.speech.pending.isEmpty {
                    deliveries[0].kind = .voice
                    finishDelivery(spoken: true)
                    routeDelivery(at: now)
                } else if !voiceReplies || next.kind != .voice || now - next.arrived >= 30 {
                    liveReplies[next.id]?.completion = .note
                    routeDelivery(at: now)
                } else {
                    routeLive(next.id, at: now, client: client)
                }
                return
            case .note:
                liveReplies[next.id]?.completion = .regular
                deliveries[0].kind = .note
                routeDelivery(at: now)
                return
            default:
                break
            }
        }
        let quiet = quietForSpeech(at: now)
        switch CoworkDeliveryRoute.resolve(next.kind, voiceReplies: voiceReplies, paused: !enabled || blockage != nil,
                                           quietFor: quiet, waitingFor: now - next.arrived) {
        case .wait:
            if enabled, blockage == nil, quiet < 2 { scheduleQuiet(at: now) }
            return
        case .sound:
            waits[next.id]?.audible = false
            system.stopWaitingTick()
            playingCue = true
            system.playDone { [weak self] in
                guard let self, playingCue, deliveries.first?.id == next.id else { return }
                finishDelivery()
            }
        case .note:
            system.stopWaitingTick()
            deliveries[0].kind = .note
            system.notify(id: next.id, target: next.target, line: next.line)
            finishDelivery()
        case .speak:
            playing = true
            system.speak(id: next.id, body: next.body,
                         voice: client.cachedVoice(next.target.instance, language: next.language)?.identifier,
                         speed: client.cachedSpeed(next.target.instance),
                         language: next.language, client: client, waitToPlay: { [weak self] in
                await self?.waitToSpeak(next) == true
            }) { [weak self] spoken in
                guard let self, playing, deliveries.first?.id == next.id else { return }
                if spoken {
                    finishDelivery(spoken: true)
                } else {
                    interruptDelivery()
                    routeDelivery(at: VoiceClock.now())
                }
            }
        }
    }

    private func quietForSpeech(at now: TimeInterval) -> TimeInterval {
        CoworkDeliveryRoute.quietFor(holdMode: mode == .hold,
                                     keyDown: holding || releasing != nil || talkPending,
                                     listening: ready, hearingWords: !capture.text.isEmpty,
                                     lastHeard: lastHeard, now: now)
    }

    private func waitToSpeak(_ delivery: Delivery) async -> Bool {
        while !Task.isCancelled, playing, deliveries.first?.id == delivery.id {
            updateBlockage(at: VoiceClock.now())
            guard playing else { return false }
            let now = VoiceClock.now()
            if now - delivery.arrived >= 30 { break }
            if blockage == nil, quietForSpeech(at: now) >= 2 {
                updateBlockage(at: now, lookingNow: true)
                guard blockage == nil else { continue }
                clearSegment()
                speechInterruption = CoworkSpeechInterruption(playbackStartedAt: now)
                reportWait(for: delivery.id, at: now)
                return true
            }
            do { try await Task.sleep(for: .milliseconds(100)) } catch { return false }
        }
        return false
    }

    private func silenceWait(for id: String) {
        guard waits[id]?.audible == true else { return }
        waits[id]?.audible = false
        system.stopWaitingTick()
    }

    /// The first sound of an answer: how long it took from the operator's last word goes with it to the server.
    private func reportWait(for id: String, at now: TimeInterval) {
        system.stopWaitingTick()
        guard let wait = waits.removeValue(forKey: id) else { return }
        let total = now - wait.lastWord
        let turnEnd = wait.sent - wait.lastWord
        UXLog.shared.record(.voice, "turn", ms: Int(total * 1000), [
            "mode": .word("cowork"), "turn_end": .int(Int(turnEnd * 1000)),
        ])
        guard let client,
              let target = liveReplies[id]?.target ?? deliveries.first(where: { $0.id == id })?.target,
              let cid = target.cid else { return }
        Task {
            try? await client.voiceHeard(target.instance, cid: cid, mid: id, turnEnd: turnEnd, total: total)
        }
    }

    private func interruptDelivery() {
        if speechInterruption != nil {
            UXLog.shared.record(.voice, "interrupt", ["mode": .word("cowork")])
        }
        if let playback = livePlayback {
            livePlayback = nil
            playing = false
            speechInterruption = nil
            ownVoice.cut(at: VoiceClock.now())
            system.stopOutput()
            if playback.admitted {
                let now = VoiceClock.now()
                capture.discard(before: now)
                segmentAudio.discard(before: now)
                if !system.sentenceWasHeard { liveReplies[playback.id]?.speech.didNotSpeak(playback.sentence) }
                interruptLive(playback.id)
            }
            return
        }
        if playing || playingCue {
            if speechInterruption != nil {
                let now = VoiceClock.now()
                capture.discard(before: now)
                segmentAudio.discard(before: now)
            }
            speechInterruption = nil
            playing = false
            playingCue = false
            ownVoice.cut(at: VoiceClock.now())
            system.stopOutput()
            deliveries[0].kind = .note
        }
    }

    private func finishDelivery(spoken: Bool = false) {
        ownVoice.cut(at: VoiceClock.now())
        playing = false
        playingCue = false
        speechInterruption = nil
        let delivery = deliveries.removeFirst()
        waits[delivery.id] = nil
        discardLive(delivery.id)
        if CoworkDeliveryRoute.opensFollowUp(delivery.kind, spoken: spoken) {
            let now = VoiceClock.now()
            capture.discard(before: now)
            segmentAudio.discard(before: now)
            spokenDelivery = (delivery.target.instance, now)
        }
        let line = delivery.line
        queue.transition(id: delivery.id, to: .done(delivery.kind, line: line))
        answers.append(Answer(id: delivery.id, target: delivery.target, line: line, route: delivery.kind))
        if answers.count > 5 { answers.removeFirst() }
    }

    private func resetConnection() {
        unsent.flush()
        liveID = nil
        // A connection change or shutdown leaves the last heard words available for recovery.
        manualDraft = CoworkManualDraft()
        restartCapture()
        interruptDelivery()
        ownVoice = CoworkOwnVoice()
        submitting?.cancel()
        submitting = nil
        for item in pendingSubmissions {
            item.transcription.cancel()
            inFlight.remove(item.saved.id)
        }
        pendingSubmissions.removeAll()
        sending?.cancel()
        sending = nil
        for job in following.values { job.cancel() }
        following.removeAll()
        for job in streaming.values { job.cancel() }
        streaming.removeAll()
        liveReplies.removeAll()
        waits.removeAll()
        lastWaitingTick = nil
        tickAudio = nil
        system.stopWaitingTick()
        for job in preparingVoices.values { job.cancel() }
        preparingVoices.removeAll()
        quietWake?.cancel()
        quietWake = nil
        threads = nil
        refreshingInstances?.cancel()
        refreshingInstances = nil
        // The send already in progress releases its own id when it finishes.
        for work in outgoing { inFlight.remove(work.message.mid) }
        outgoing.removeAll()
        queue = CoworkQueue()
        deliveries.removeAll()
        deferredNotes.removeAll()
        answers.removeAll()
        lastRefresh = -Double.infinity
    }

    static func line(_ text: String) -> String {
        text.split(whereSeparator: \.isNewline).lazy
            .map { $0.trimmingCharacters(in: .whitespaces) }.first { !$0.isEmpty } ?? ""
    }
}
