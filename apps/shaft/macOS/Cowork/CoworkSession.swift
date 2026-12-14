import Foundation
import Observation
import SHAFTKit

@MainActor
protocol CoworkSystem: AnyObject {
    var microphoneUser: String? { get }
    var screenLocked: Bool { get }
    var recordingMeeting: Bool { get }
    func makeDictation(language: VoiceLanguage) async throws -> (any TranscriptSource, VoiceAudioGraph)
    func playDone(onFinish: @escaping @MainActor () -> Void)
    func speak(id: String, body: String, voice: String?, language: VoiceLanguage, client: APIClient,
               onFinish: @escaping @MainActor () -> Void)
    func stopOutput()
    func notify(id: String, target: ChatTarget, line: String)
}

@MainActor @Observable
final class CoworkSession {
    enum Mode: String, CaseIterable {
        case auto, manual
        var title: String { self == .auto ? "Auto" : "Manual" }
    }

    enum Pause: Equatable {
        case otherApp(String), meeting, locked, shaftAudio, error(String), until(Date)

        var message: String {
            switch self {
            case .otherApp(let app): "\(app) is using the microphone"
            case .meeting: "meeting recording"
            case .locked: "screen locked"
            case .shaftAudio: "SHAFT audio is in use"
            case .error(let message): message
            case .until(let date): "until \(date.formatted(date: .abbreviated, time: .shortened))"
            }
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
        }
    }
    var mode: Mode {
        didSet {
            guard oldValue != mode else { return }
            defaults.set(mode.rawValue, forKey: "cowork.mode")
            clear()
        }
    }
    var voiceReplies: Bool {
        didSet {
            defaults.set(voiceReplies, forKey: "cowork.voiceReplies")
            if !voiceReplies, playing { interruptDelivery() }
        }
    }

    private(set) var queue = CoworkQueue()
    private(set) var answers: [Answer] = []
    private(set) var pauseUntil: Date? {
        didSet {
            if oldValue != pauseUntil, !devOverride { defaults.set(pauseUntil, forKey: "cowork.pauseUntil") }
        }
    }

    var state: State {
        guard enabled else { return .off }
        if let blockage { return .paused(blockage) }
        if let startError { return .paused(.error(startError)) }
        if playing { return .speaking }
        if !capture.text.isEmpty {
            return .hearing(capture.text.split(whereSeparator: \.isWhitespace).suffix(6).joined(separator: " "))
        }
        if sending != nil { return .sending }
        return .listening
    }

    var status: String {
        switch state {
        case .off: "Off"
        case .listening: ready ? "Listening for \(spokenName)" : "Starting microphone…"
        case .hearing(let words): "Hearing: \(words)"
        case .sending: "Sending…"
        case .paused(let reason): "Paused: \(reason.message)"
        case .speaking: "Speaking"
        }
    }

    // Keep live words out of the developer log.
    var debugStatus: String {
        if case .hearing = state { return "Hearing" }
        return status
    }

    var showsBadge: Bool { ready && state.showsBadge }

    func canPresentNotification(id: String) -> Bool {
        guard let answer = answers.first(where: { $0.id == id }), client === pairedStore()?.client else { return false }
        if enabled { updateBlockage(at: VoiceClock.now()) }
        if enabled, blockage == nil { return true }
        // The microphone can be claimed between submitting a local notification and its foreground callback.
        if !deferredNotes.contains(where: { $0.id == id }) { deferredNotes.append(answer) }
        if delivered?.id == id { delivered = nil }
        return false
    }

    var canClearManually: Bool { enabled && mode == .manual && !holding && !capture.text.isEmpty }

    private let defaults: UserDefaults
    private let system: any CoworkSystem
    private let pairedStore: () -> InstancesStore?
    private var spokenName: String { VoiceSetup.spokenName(instance) }
    private var client: APIClient?
    private var refreshingInstances: Task<Void, Never>?
    private var lastRefresh = -Double.infinity
    private var devStartPending = false
    private var devOverride = false
    private var monitor: Task<Void, Never>?
    private var pause = CoworkInputPause()
    private var blockage: Pause?
    private var startError: String?
    private var retryAt: TimeInterval = 0
    private var retryDelay: TimeInterval = 1

    private var capture = CoworkCapture()
    private var captureStartedAt: TimeInterval?
    private var lastHeard: TimeInterval = 0
    private var delivered: (id: String, instance: String, at: TimeInterval)?
    private var holding = false
    private var readySince: TimeInterval?
    private var ready: Bool { readySince != nil }
    private var captureID = 0
    private var source: (any TranscriptSource, VoiceAudioGraph)?
    private var starting: Task<Void, Never>?
    private var stopping: Task<Void, Never>?
    private var endTurn: Task<Void, Never>?

    private var threads: DailyThreads?
    private var outgoing: [Outgoing] = []
    private var sending: Task<Void, Never>?
    private var following: [String: Task<Void, Never>] = [:]
    private var deliveries: [Delivery] = []
    private var deferredNotes: [Answer] = []
    private var preparingVoice: Task<Void, Never>?
    private var voicePreparedFor: String?
    private var playing = false
    private var playingCue = false

    init(defaults: UserDefaults = .standard, system: any CoworkSystem, pairedStore: @escaping () -> InstancesStore?) {
        self.defaults = defaults
        self.system = system
        self.pairedStore = pairedStore
        enabled = defaults.bool(forKey: "cowork.enabled")
        instance = defaults.string(forKey: "cowork.instance") ?? ""
        language = defaults.string(forKey: "cowork.language").flatMap(VoiceLanguage.init(rawValue:)) ?? .en
        mode = defaults.string(forKey: "cowork.mode").flatMap(Mode.init(rawValue:)) ?? .auto
        voiceReplies = defaults.object(forKey: "cowork.voiceReplies") == nil || defaults.bool(forKey: "cowork.voiceReplies")
        pauseUntil = defaults.object(forKey: "cowork.pauseUntil") as? Date
    }

    func startMonitoring() {
        #if DEBUG
        devStartPending = ProcessInfo.processInfo.environment["SHAFT_DEV_COWORK"] == "1"
        if devStartPending {
            devOverride = true
            enabled = true
        }
        #endif
        guard monitor == nil else { return }
        monitor = Task { [weak self] in
            while !Task.isCancelled {
                self?.tick()
                try? await Task.sleep(for: .seconds(1))
            }
        }
    }

    func shutdown() {
        monitor?.cancel()
        monitor = nil
        resetConnection()
    }

    func toggle() { setEnabled(!enabled) }

    func setEnabled(_ on: Bool) {
        enabled = on
        if !devOverride { defaults.set(on, forKey: "cowork.enabled") }
        if on { pauseUntil = nil }
        resetRetry()
        tick()
    }

    #if DEBUG
    func setDevEnabled(_ on: Bool) {
        devOverride = true
        devStartPending = on && instance.isEmpty
        setEnabled(on)
    }
    #endif

    func pauseListening(until date: Date?) {
        pauseUntil = date
        tick()
    }

    func sendNow() {
        guard canCapture, mode == .manual, !holding, !playing else { return }
        finishRequest()
    }

    func hold(_ down: Bool) {
        if down {
            guard canCapture, !holding else { return }
            if playing { finishDelivery(stop: true) }
            clear()
            capture.discard(before: VoiceClock.now())
            holding = true
        } else if holding {
            holding = false
            finishRequest(bypassAddress: true)
        }
    }

    func clear() {
        _ = capture.take()
        captureStartedAt = nil
        endTurn?.cancel()
        endTurn = nil
    }

    private var canCapture: Bool {
        enabled && blockage == nil && startError == nil && ready
    }

    private func tick() {
        let store = pairedStore()
        if client !== store?.client {
            resetConnection()
            client = store?.client
            if !devOverride, let data = defaults.data(forKey: "cowork.thread") {
                threads = try? JSONDecoder().decode(DailyThreads.self, from: data)
            }
        }
        let now = VoiceClock.now()
        if let store, enabled || devStartPending {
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

        guard enabled else {
            if ready || starting != nil { stopCapture() }
            interruptDelivery()
            return
        }
        if let pauseUntil, pauseUntil <= Date() { self.pauseUntil = nil }
        updateBlockage(at: now)
        if blockage == nil, now >= retryAt { startCapture() }
        routeDelivery(at: now)
    }

    private func updateBlockage(at now: TimeInterval) {
        let external = pause.update(otherApp: system.microphoneUser, at: now)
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
        if ready || starting != nil { stopCapture() }
        if asNote {
            for index in deliveries.indices {
                deliveries[index].kind = CoworkDeliveryRoute.deferAsNote(deliveries[index].kind, microphoneBusy: true)
            }
        }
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

    private func startCapture() {
        guard !ready, starting == nil, stopping == nil else { return }
        let audio = IOSAudioUse.shared
        guard audio.claimCowork(yield: { [weak self] next in
            self?.block(next == .meeting ? .meeting : .shaftAudio, asNote: next == .meeting)
        }) else { return }
        let id = captureID
        let language = language
        starting = Task { [self] in
            defer { if id == captureID { starting = nil } }
            do {
                let (transcriber, graph) = try await system.makeDictation(language: language)
                guard id == captureID, !Task.isCancelled else { graph.retireMicrophone(); return }
                // A permission or model check may have taken longer than the poll interval.
                updateBlockage(at: VoiceClock.now())
                guard id == captureID else { graph.retireMicrophone(); return }
                source = (transcriber, graph)
                let onResult: @Sendable (TranscriptEvent) -> Void = { [weak self] event in
                    Task { @MainActor in self?.heard(event, captureID: id) }
                }
                if let recoverable = transcriber as? any RecoverableTranscriptSource {
                    try await recoverable.start(language: language, onFailure: { [weak self] problem in
                        Task { @MainActor in self?.captureFailed(problem, id: id) }
                    }, onResult: onResult)
                } else {
                    try await transcriber.start(language: language, onResult: onResult)
                }
                guard id == captureID else { return }
                let now = VoiceClock.now()
                readySince = now
                lastHeard = now
                startError = nil
                retryAt = 0
            } catch {
                captureFailed(error.localizedDescription, id: id)
            }
        }
    }

    private func captureFailed(_ problem: String, id: Int) {
        guard id == captureID else { return }
        if let readySince, VoiceClock.now() - readySince >= 10 { retryDelay = 1 }
        stopCapture()
        interruptDelivery()
        startError = problem
        retryAt = VoiceClock.now() + retryDelay
        retryDelay = min(retryDelay * 2, 30)
    }

    private func stopCapture() {
        captureID += 1
        delivered = nil
        readySince = nil
        holding = false
        clear()
        capture = CoworkCapture()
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
        }
    }

    private func heard(_ event: TranscriptEvent, captureID id: Int) {
        guard id == captureID, canCapture else { return }
        let changed = capture.apply(event)
        if changed, !event.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            lastHeard = VoiceClock.now()
        }
        if playing {
            let interrupt = CoworkCapture.stopsSpeech(capture.text, name: deliveries[0].target.instance)
            clear()
            if interrupt { finishDelivery(stop: true) }
            return
        }
        guard !capture.text.isEmpty else { return }
        if captureStartedAt == nil { captureStartedAt = event.audio?.lowerBound ?? event.at }
        guard !holding else { return }
        if mode == .manual {
            if let (command, remaining) = CoworkCapture.command(in: capture.text, addressedTo: instance) {
                if command == .clear { clear() }
                else { finishRequest(text: remaining, commandAddress: true) }
            }
        } else if changed || event.isFinal || endTurn == nil {
            endTurn?.cancel()
            let delay = max(0, lastHeard + SmartPause.endDelay(for: capture.text, language: language) - VoiceClock.now())
            endTurn = Task { [weak self] in
                do { try await Task.sleep(for: .seconds(delay)) } catch { return }
                self?.finishRequest()
            }
        }
    }

    private func finishRequest(text: String? = nil, bypassAddress: Bool = false, commandAddress: Bool = false) {
        let heard = text ?? capture.text
        let began = captureStartedAt ?? VoiceClock.now()
        clear()
        updateBlockage(at: VoiceClock.now())
        guard canCapture else { return }
        let address = CoworkAddressing(names: [instance, spokenName])
        let last = delivered.flatMap { $0.instance == instance ? $0.at : nil }
        let resolved = bypassAddress ? heard : address.request(in: heard, at: began, deliveredAt: last)
            ?? (commandAddress ? heard : nil)
        guard let request = resolved?.trimmingCharacters(in: .whitespacesAndNewlines),
              request.contains(where: { $0.isLetter || $0.isNumber }),
              let client else { return }
        let message = OutgoingMessage(text: request, mode: .queue, voice: true)
        queue.enqueue(message, created: VoiceClock.now())
        outgoing.append(Outgoing(message: message, instance: instance, language: language))
        if sending == nil {
            sending = Task {
                while !Task.isCancelled, !outgoing.isEmpty {
                    await send(outgoing.removeFirst(), client: client)
                }
                if !Task.isCancelled { sending = nil }
            }
        }
    }

    private func send(_ work: Outgoing, client: APIClient) async {
        let id = work.message.mid
        do {
            let day = Calendar.current.startOfDay(for: Date())
            let device = client.credential.device
            var cache = threads ?? DailyThreads(date: day, device: device)
            if cache.date != day || cache.device != device { cache = DailyThreads(date: day, device: device) }
            let cid: String
            if let cached = cache.ids[work.instance] {
                cid = cached
            } else {
                cid = try await client.coworkThread(instance: work.instance).id
                try Task.checkCancellation()
                cache.ids[work.instance] = cid
                threads = cache
                if !devOverride { defaults.set(try? JSONEncoder().encode(cache), forKey: "cowork.thread") }
            }
            var message = work.message
            message.cid = cid
            _ = try await client.send(work.instance, message)
            try Task.checkCancellation()
            queue.transition(id: id, to: .queued)
            let target = ChatTarget(instance: work.instance, cid: cid)
            following[id] = Task {
                await follow(id: id, language: work.language, target: target, client: client)
                if !Task.isCancelled { following[id] = nil }
            }
        } catch {
            if !Task.isCancelled { queue.transition(id: id, to: .failed(reason: error.localizedDescription)) }
        }
    }

    private func follow(id: String, language: VoiceLanguage, target: ChatTarget, client: APIClient) async {
        do {
            for try await event in FeedPoll(client: client, instance: target.instance, cid: target.cid) {
                guard !Task.isCancelled, pairedStore()?.client === client else { return }
                guard case .feed(let feed) = event else { continue }
                if let reply = feed.coworkReply(to: id) {
                    if let failure = reply.failure {
                        queue.transition(id: id, to: .failed(reason: failure.detail))
                        return
                    }
                    let parsed = CoworkDelivery.parse(reply.content)
                    let kind = reply.delivery.flatMap(CoworkDelivery.Delivery.init(rawValue:)) ?? parsed.0 ?? .note
                    let now = VoiceClock.now()
                    if enabled { updateBlockage(at: now) }
                    let deferAsNote = switch blockage {
                    case .otherApp, .meeting: true
                    default: !enabled
                    }
                    deliveries.append(Delivery(id: id, target: target, body: parsed.body, language: language,
                                               arrived: now, kind: CoworkDeliveryRoute.deferAsNote(
                                                   kind, microphoneBusy: deferAsNote)))
                    routeDelivery(at: now)
                    return
                }
                if feed.coworkIsWorking(on: id) { queue.transition(id: id, to: .working) }
            }
        } catch {
            if !Task.isCancelled { queue.transition(id: id, to: .failed(reason: error.localizedDescription)) }
        }
    }

    private func routeDelivery(at now: TimeInterval) {
        guard !playing, !playingCue else { return }
        if enabled, blockage == nil, !deferredNotes.isEmpty {
            let note = deferredNotes.removeFirst()
            system.notify(id: note.id, target: note.target, line: note.line)
            delivered = (note.id, note.target.instance, now)
            return
        }
        guard let next = deliveries.first, let client else { return }
        let quiet = ready && !holding && capture.text.isEmpty ? now - lastHeard : 0
        switch CoworkDeliveryRoute.resolve(next.kind, voiceReplies: voiceReplies, paused: !enabled || blockage != nil,
                                           quietFor: quiet, waitingFor: now - next.arrived) {
        case .wait:
            return
        case .sound:
            playingCue = true
            system.playDone { [weak self] in
                guard let self, playingCue, deliveries.first?.id == next.id else { return }
                finishDelivery(stop: false)
            }
        case .note:
            deliveries[0].kind = .note
            system.notify(id: next.id, target: next.target, line: Self.line(next.body))
            finishDelivery(stop: false)
        case .speak:
            guard next.id == voicePreparedFor else {
                guard preparingVoice == nil else { return }
                preparingVoice = Task {
                    _ = await client.voices(next.target.instance, within: .seconds(2))
                    guard !Task.isCancelled else { return }
                    preparingVoice = nil
                    voicePreparedFor = next.id
                    tick()
                }
                return
            }
            playing = true
            clear()
            system.speak(id: next.id, body: next.body,
                         voice: client.cachedVoice(next.target.instance, language: next.language)?.identifier,
                         language: next.language, client: client) { [weak self] in
                guard let self, playing, deliveries.first?.id == next.id else { return }
                finishDelivery(stop: false)
            }
        }
    }

    private func interruptDelivery() {
        preparingVoice?.cancel()
        preparingVoice = nil
        voicePreparedFor = nil
        if playing || playingCue {
            playing = false
            playingCue = false
            system.stopOutput()
            deliveries[0].kind = .note
        }
    }

    private func finishDelivery(stop: Bool) {
        playing = false
        playingCue = false
        if stop { system.stopOutput() }
        preparingVoice?.cancel()
        preparingVoice = nil
        voicePreparedFor = nil
        let delivery = deliveries.removeFirst()
        if delivery.kind == .voice { capture.discard(before: VoiceClock.now()) }
        let line = Self.line(delivery.body)
        queue.transition(id: delivery.id, to: .done(delivery.kind, line: line))
        answers.append(Answer(id: delivery.id, target: delivery.target, line: line, route: delivery.kind))
        if answers.count > 5 { answers.removeFirst() }
        delivered = (delivery.id, delivery.target.instance, VoiceClock.now())
    }

    private func resetConnection() {
        restartCapture()
        interruptDelivery()
        sending?.cancel()
        sending = nil
        for job in following.values { job.cancel() }
        following.removeAll()
        threads = nil
        refreshingInstances?.cancel()
        refreshingInstances = nil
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
