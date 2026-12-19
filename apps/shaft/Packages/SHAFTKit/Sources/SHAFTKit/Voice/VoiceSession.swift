import Foundation
import Observation

/// One voice conversation with an instance: the conductor that runs `VoiceTurn` and carries out
/// its actions with the audio (transcriber, speech, sounds) and the server (send with `voice=1`, the reply stream).
///
/// Every input — a transcriber result, a speech start or finish, a stream event, the 100 ms tick, a send's answer —
/// goes through one inbox and is handled in arrival order on the main actor, so the state machine never sees two
/// inputs at once or out of order, whatever thread the audio callbacks come on.
///
/// The voice screen (M3) reads the observable properties and calls `start`, `setMuted` and `end`.
///
/// A spoken turn is sent straight to the server, never through the Outbox: a sentence said aloud and delivered
/// minutes later, after the conversation moved on, would be wrong, so a failed send is shown and you say it again.
@MainActor @Observable
public final class VoiceSession {
    /// What the screen shows.
    public private(set) var state: VoiceState = .idle
    /// Your live transcript ("" between turns).
    public private(set) var transcript = ""
    /// The latest line for the screen: a send's status, a failure, a voice substitution.
    public private(set) var statusLine = ""
    /// The notice shown while a stand-in speaks.
    public private(set) var voiceSubstitution: String?
    /// CarPlay is showing this session. A missing voice is announced once when the car takes over.
    public var shownInCar = false {
        didSet { announceVoiceSubstitutionInCar() }
    }
    /// The sentence being spoken, and whether it is a status line rather than the instance's own words.
    public private(set) var speaking: (text: String, isStatus: Bool)?
    /// From your last word to the reply's first spoken word; from the end of your turn where the microphone does not
    /// tell when that word ended.
    public private(set) var latency: TimeInterval?
    public private(set) var muted = false
    public var pendingPhotos: [OutgoingFile] { failedPhotos + photos }
    private var photos: [OutgoingFile] = []
    private var failedPhotos: [OutgoingFile] = []
    private var sendingPhotoCount = 0
    /// Hold a pause while the shutter's photo is being processed, so it joins the words being said.
    public var takingPhoto = false

    public var canAttachPhoto: Bool {
        !ended && pendingPhotos.count + sendingPhotoCount < Draft.photoSelectionLimit
    }

    @discardableResult
    public func attachPhoto(data: Data, name: String) -> Bool {
        guard canAttachPhoto else { return false }
        let url = FileManager.default.temporaryDirectory.appending(path: "shaft-voice-\(UUID().uuidString).jpg")
        do {
            try data.write(to: url, options: .atomic)
            photos.append(OutgoingFile(name: name, mimeType: "image/jpeg", fileURL: url))
            return true
        } catch {
            statusLine = Self.describe(error)
            return false
        }
    }

    public func removePhoto(_ file: OutgoingFile) {
        guard pendingPhotos.contains(file) else { return }
        photos.removeAll { $0 == file }
        failedPhotos.removeAll { $0 == file }
        try? FileManager.default.removeItem(at: file.fileURL)
    }
    public let language: VoiceLanguage
    public let instance: String
    /// The thread the session was started from (§3.5): its turns go there and its replies are followed there. Nil for
    /// the current chat (a server before threads).
    public let cid: String?

    private let client: APIClient
    private let transcriber: any TranscriptSource
    private let speech: any SpeechOutput
    private let sounds: any VoiceSounds
    private let graph: VoiceAudioGraph?
    private var turn: VoiceTurn
    private var texts: [Int: (String, Bool)] = [:]

    private let inbox: AsyncStream<VoiceInput>
    private let post: AsyncStream<VoiceInput>.Continuation
    private var tasks: [Task<Void, Never>] = []
    /// The reply stream being followed, and what of it the app holds.
    private var follow: Task<Void, Never>?
    private var held: (reply: String?, after: Int) = (nil, 0)
    /// A turn was sent while the stream was followed: an interjection. The instance may answer it with a reply of its
    /// own after this one ends (docs/app-api.md §6.1), which is followed in turn.
    private var interjected = false
    /// The chat the last send went into (for Stop).
    private var chat: String?
    /// The last turn sent, whose wait is measured.
    private var sent: String?
    private var sentAt: TimeInterval = 0
    /// When the server took the turn, its reply's first text came and its first sentence was ready to be said.
    private var marks: [String: TimeInterval] = [:]
    private func mark(_ what: String) { if marks[what] == nil { marks[what] = VoiceClock.now() } }
    /// Nobody spoke for a minute, and that was said: whoever shows the session closes it.
    @ObservationIgnored public var onSilence: (@MainActor () -> Void)?
    private var readied = -TimeInterval.infinity
    private var ended = false
    private var flushing: Task<Void, Never>?
    private var muteGeneration = 0
    private var voiceAnnouncement: String?
    private var preparedVoiceIdentifier: String?
    @ObservationIgnored var voiceLookupTimeout: Duration = .seconds(3)
    private var voiceRefresh: Task<Void, Never>?
    private var voiceRefreshPending = false
    /// The last send or stop posted, which the next one waits for: the server sees them in the order they were
    /// decided. A stop decided while your turn's send is still on its way stops the reply that send starts (else
    /// "no reply is running", and the reply you talked over went on), and your next turn goes after the stop.
    private var serverStep: Task<Void, Never>?
    /// Counts each send and stop as it is decided. A send whose answer comes after a later one was decided is
    /// superseded: it starts no follow (the stop decided after it already left its reply, whose events would be taken
    /// for the next turn's reply) and its failure is not the turn now awaited (Codex review).
    private var decided = 0

    public init(client: APIClient, instance: String, cid: String? = nil, instanceName: String, language: VoiceLanguage,
                tuning: VoiceTuning = VoiceTuning(), transcriber: any TranscriptSource, speech: any SpeechOutput,
                sounds: any VoiceSounds, graph: VoiceAudioGraph? = nil) {
        self.client = client
        self.instance = instance
        self.cid = cid
        self.language = language
        self.transcriber = transcriber
        self.speech = speech
        self.sounds = sounds
        self.graph = graph
        turn = VoiceTurn(tuning: tuning, language: language, instanceName: instanceName,
                         chunker: { SpeechChunker(language: language) })
        sounds.setWorkingVolume(tuning.workingVolume)
        (inbox, post) = AsyncStream.makeStream(of: VoiceInput.self)
    }

    /// Open the session: the audio, the instance's voice for this language, then listening. Throws when the audio
    /// cannot start (no permission, the transcriber's language model not installed): the screen shows why.
    public func start() async throws {
        guard state == .idle, !ended else { return }
        try graph?.start()
        // Not waited for, and a failure (an older server) costs only the time it would have saved.
        Task { [client, instance, cid] in try? await client.warmVoice(instance, cid: cid) }
        let voice = await client.voiceForSession(instance, language: language, within: voiceLookupTimeout)
        graph?.speechRate = client.cachedSpeed(instance)       // the answer just fetched, else the last one saved
        await prepareVoice(voice)
        let post = post
        try await transcriber.start(language: language) { post.yield(.transcript($0)) }
        announceVoiceSubstitutionInCar()
        tasks.append(Task { [weak self] in await self?.run() })
        tasks.append(Task { [transcriber] in
            var voiced: TimeInterval?
            while !Task.isCancelled {
                try? await Task.sleep(for: .milliseconds(100))
                if let until = transcriber.voicedUntil, until != voiced {
                    voiced = until
                    post.yield(.voiced(until: until))
                }
                post.yield(.tick(at: VoiceClock.now()))
            }
        })
        post.yield(.start(at: VoiceClock.now()))
    }

    private func prepareVoice(_ voice: VoicesResponse.Voice?) async {
        let selection = await speech.prepareVoice(identifier: voice?.identifier, name: voice?.name, language: language)
        guard !ended else { return }
        preparedVoiceIdentifier = voice?.identifier
        voiceSubstitution = selection.message
        voiceAnnouncement = nil
        if selection.message != nil, let voice {
            voiceAnnouncement = substitutionAnnouncement(voice: voice, standIn: selection.standInName)
        }
    }

    nonisolated static func isSetMySettingTool(_ name: String?) -> Bool {
        guard let name else { return false }
        return name == "set_my_setting" || name.hasSuffix("__set_my_setting") || name.hasSuffix(".set_my_setting")
    }

    private func refreshVoiceSettings() {
        guard !ended else { return }
        voiceRefreshPending = true
        guard voiceRefresh == nil else { return }
        voiceRefresh = Task { [weak self] in
            guard let self else { return }
            defer { self.voiceRefresh = nil }
            // A second change during a fetch or voice preparation requires another fetch.
            while self.voiceRefreshPending && !self.ended {
                self.voiceRefreshPending = false
                let updated = await self.client.voices(self.instance, within: .seconds(3))
                guard !self.ended else { return }
                guard updated != nil else { continue }
                self.graph?.speechRate = self.client.cachedSpeed(self.instance)
                let voice = self.client.cachedVoice(self.instance, language: self.language)
                if voice?.identifier != self.preparedVoiceIdentifier {
                    await self.prepareVoice(voice)
                    self.announceVoiceSubstitutionInCar()
                }
            }
        }
    }

    private func announceVoiceSubstitutionInCar() {
        guard shownInCar, !ended, let line = voiceAnnouncement else { return }
        voiceAnnouncement = nil
        post.yield(.announceVoiceSubstitution(line))
    }

    private func substitutionAnnouncement(voice: VoicesResponse.Voice, standIn: String?) -> String {
        func plainName(_ name: String) -> String {
            name.components(separatedBy: " (").first ?? name
        }
        let chosen = plainName(voice.name.isEmpty ? voice.identifier : voice.name)
        let speaker = standIn.map(plainName)
        switch language {
        case .en: return "\(chosen) is not on this iPhone, so \(speaker ?? "the system voice") is speaking."
        case .it: return "\(chosen) non è su questo iPhone, quindi parla \(speaker ?? "la voce di sistema")."
        }
    }

    /// Send the current utterance without waiting for a pause. Wait for any mute flush to deliver its final words.
    public func submit() {
        guard !ended else { return }
        if let flushing {
            Task { [post] in
                await flushing.value
                post.yield(.submit(at: VoiceClock.now()))
            }
        } else {
            post.yield(.submit(at: VoiceClock.now()))
        }
    }

    /// Add: what you say next goes to the reply under way, without stopping it.
    public func add() {
        guard !ended, !muted else { return }
        post.yield(.add(at: VoiceClock.now()))
    }

    /// Send on a pause, or only on Send, from now on.
    public func setAutoSend(_ on: Bool) {
        guard !ended else { return }
        post.yield(.autoSend(on, at: VoiceClock.now()))
    }

    /// Mute closes the capture and flushes its remaining words while the instance keeps speaking.
    /// Unmute opens a new capture after the flush.
    public func setMuted(_ on: Bool) async {
        guard !ended, on != muted else { return }
        muted = on
        muteGeneration += 1
        let mine = muteGeneration
        if on {
            let flush = flushing ?? Task { [transcriber, post] in
                await transcriber.finish()
                post.yield(.mute(true, at: VoiceClock.now()))
            }
            flushing = flush
            await flush.value
            if flushing == flush { flushing = nil }
        } else {
            await flushing?.value
            guard !ended, !muted, muteGeneration == mine else { return }
            flushing = nil
            post.yield(.mute(false, at: VoiceClock.now()))
            let post = post
            do {
                try await transcriber.start(language: language) { post.yield(.transcript($0)) }
            } catch {
                statusLine = error.localizedDescription
            }
        }
    }

    /// End: speech and sounds stop, the microphone closes. The chat stays open as it is; a reply still running goes
    /// on and lands in the chat.
    public func end() async {
        guard !ended else { return }
        apply(turn.handle(.end(at: VoiceClock.now())))
        ended = true
        // On its own: closing does not wait for the network, and without it the server notices the silence.
        Task { [client, instance, cid] in try? await client.voiceOver(instance, cid: cid) }
        for file in pendingPhotos { try? FileManager.default.removeItem(at: file.fileURL) }
        photos.removeAll()
        failedPhotos.removeAll()
        follow?.cancel()
        voiceRefresh?.cancel()
        tasks.forEach { $0.cancel() }
        // A late callback from the watchdog-bounded flush can only yield into the finished inbox.
        post.finish()
        await transcriber.stop()
        speech.stopAll()
        sounds.working(false)
        sounds.waiting(false)
        graph?.stop()
    }

    // MARK: The loop

    private func run() async {
        for await input in inbox {
            if ended { break }
            if case .speechStarted(let id, _) = input, let t = texts.removeValue(forKey: id) {
                speaking = (t.0, t.1)
            }
            if case .speechFinished(let id, _) = input { texts[id] = nil }       // dropped before it began
            // A pause during the flush must wait for the remaining transcript before sending.
            apply(turn.handle(input, endpointing: !muted && flushing == nil && !takingPhoto,
                              hasPhotos: !pendingPhotos.isEmpty))
        }
    }

    private func apply(_ actions: [VoiceAction]) {
        for action in actions {
            switch action {
            case .state(let s):
                state = s
                if s == .listening || s == .ended { speaking = nil }
                sounds.earcon(s)
            case .send(let text):
                send(text)
            case .sendAddition(let text):
                send(text, adding: true)
            case .stopReply:
                stopReply()
            case .followNext:
                if !ended, follow == nil { followReply(fresh: false) }
            case .speak(let id, let text, let isStatus):
                if !isStatus { mark("sentence_s") }
                texts[id] = (text, isStatus)
                let post = post
                speech.speak(id: id, text: text,
                             onStart: { post.yield(.speechStarted(id: $0, at: VoiceClock.now())) },
                             onFinish: { post.yield(.speechFinished(id: $0, at: VoiceClock.now())) })
            case .stopSpeaking:
                speech.stopAll()
            case .holdSpeaking(let on):
                speech.hold(on)
            case .workingSound(let on):
                sounds.working(on)
            case .waitingSound(let on):
                sounds.waiting(on)
            case .duckWorkingSound(let on):
                sounds.duckWorking(on)
            case .showTranscript(let text):
                transcript = text
                if state == .userTalking { getReady(for: text) }
            case .showStatus(let line):
                statusLine = line
            case .latency(let seconds):
                latency = seconds
            case .waited(let turnEnd, let total):
                latency = total                 // what you felt, where it can be told
                guard let sent, let chat = chat ?? cid else { break }
                let sentAfter = turnEnd - sentAt     // the marks, counted from your last word as the rest is
                let marks = marks.mapValues { $0 + sentAfter }
                Task { [client, instance] in
                    try? await client.voiceHeard(instance, cid: chat, mid: sent, turnEnd: turnEnd, total: total, marks: marks)
                }
            case .hangUp:
                if let onSilence { onSilence() } else { Task { await self.end() } }
            }
        }
    }

    // MARK: The server

    /// While you speak: the server gets the reply ready for the words heard so far, so that none of it waits for your
    /// last one. From the third word, and again every few seconds of a long turn; a failure costs only the time it
    /// would have saved.
    private func getReady(for text: String) {
        let now = VoiceClock.now()
        guard follow == nil, now - readied >= Self.readyEveryS, text.split(separator: " ").count >= 3 else { return }
        readied = now
        Task { [client, instance, cid] in try? await client.warmVoice(instance, cid: cid, text: text) }
    }

    private static let readyEveryS: TimeInterval = 5

    private func send(_ text: String, adding: Bool = false) {
        let reserved = pendingPhotos
        photos.removeAll()
        failedPhotos.removeAll()
        sendingPhotoCount += reserved.count
        let message = OutgoingMessage(text: text, mode: .now, files: reserved, voice: true, cid: cid)
        if !adding {
            sent = message.mid
            sentAt = VoiceClock.now()
            marks = [:]
        }
        if follow != nil && !adding { interjected = true }
        let post = post
        let before = serverStep
        if !adding { decided += 1 }            // an addition supersedes nothing: the reply it joins is still followed
        let mine = decided
        serverStep = Task { [client, instance] in      // on the main actor, as this method
            await before?.value
            var message = message
            // A preceding send may have failed while this turn was already waiting to send.
            message.files.insert(contentsOf: self.failedPhotos, at: 0)
            self.sendingPhotoCount += self.failedPhotos.count
            self.failedPhotos.removeAll()
            let photos = message.files
            defer { self.sendingPhotoCount -= photos.count }
            do {
                let answer = try await Self.deliver(message, to: instance, client)
                for file in photos { try? FileManager.default.removeItem(at: file.fileURL) }
                if !adding, mine == self.decided { self.mark("taken_s") }
                if let chat = answer.chat { self.chat = chat }
                post.yield(.sendAnswered(said: answer.said, at: VoiceClock.now()))
                if adding {
                    // Which reply took it only the server knows; one that ended before reading it is followed by
                    // another, which answers it.
                    guard !self.ended, mine == self.decided else { return }
                    self.interjected = true
                    if self.follow == nil { self.followReply(fresh: false) }
                    return
                }
                // The send starts the reply before it answers (§6.1): follow it now, unless the reply already
                // followed takes this turn as an interjection, or a later stop or send superseded it.
                if !self.ended, self.follow == nil, mine == self.decided { self.followReply(fresh: true) }
            } catch {
                if self.ended {
                    for file in photos { try? FileManager.default.removeItem(at: file.fileURL) }
                } else {
                    self.failedPhotos.insert(contentsOf: photos, at: 0)
                }
                if adding {
                    post.yield(.additionFailed(message: Self.describe(error), at: VoiceClock.now()))
                } else if mine == self.decided {
                    post.yield(.sendFailed(message: Self.describe(error), at: VoiceClock.now()))
                }
            }
        }
    }

    /// Send it, and again a moment later when the connection dropped: the same message with the same id, which the server
    /// takes once. Its answer lost on the way, a photo that had arrived would go again with your next words.
    private static func deliver(_ message: OutgoingMessage, to instance: String,
                                _ client: APIClient) async throws -> SendResponse {
        for delay in [0.3, 1.0] {
            do { return try await client.send(instance, message) } catch APIError.transport {
                try await Task.sleep(for: .seconds(delay))
            }
        }
        return try await client.send(instance, message)
    }

    private func stopReply() {
        // Its late events would be ignored anyway (VoiceTurn); stop reading them.
        follow?.cancel()
        follow = nil
        interjected = false
        let post = post
        let before = serverStep
        decided += 1
        serverStep = Task { [client, instance, cid] in
            await before?.value                         // the send that started it has answered: its chat is known
            guard let chat = self.chat ?? cid else { return }
            do {
                let stopped = try await client.stop(instance, cid: chat)
                if let id = stopped.reply { post.yield(.replyStopped(id: id, at: VoiceClock.now())) }
            } catch {
                // 409 "no reply is running": it ended meanwhile, and nothing is left to stop.
            }
        }
    }

    /// Follow the reply stream to its end. `fresh`: the reply just started by a send (no `after`). Else the reply
    /// after the one held (an interjection answered late): asked with the reply and `after` held, a few times while
    /// it may still be starting.
    private func followReply(fresh: Bool) {
        let post = post
        let start = fresh ? (reply: String?.none, after: 0) : held
        follow = Task { [client, instance, cid, weak self] in     // on the main actor; awaits the network
            var sawEnd = false
            var events = 0
            // The reply after one held may still be starting: after a stop it starts once the stopped one has finished.
            let tries = fresh ? 1 : 10
            for attempt in 0..<tries {
                if attempt > 0 { try? await Task.sleep(for: .milliseconds(300)) }
                do {
                    for try await event in client.followReply(instance, after: start.after, reply: start.reply,
                                                              cid: cid) {
                        events += 1
                        self?.held = (event.reply, event.seq)
                        post.yield(.stream(event, at: VoiceClock.now()))
                        if event.type == .draft { self?.mark("text_s") }
                        if event.type == .toolEnd, event.ok == true, Self.isSetMySettingTool(event.name) {
                            self?.refreshVoiceSettings()
                        }
                        if event.type == .end { sawEnd = true }
                    }
                } catch {
                    if Task.isCancelled || error is CancellationError { return }
                    post.yield(.streamClosed(message: Self.describe(error), at: VoiceClock.now()))
                    self?.follow = nil
                    return
                }
                if Task.isCancelled { return }
                if events > 0 { break }          // 409 with nothing: the next reply may not have begun yet
            }
            post.yield(.streamClosed(message: nil, at: VoiceClock.now()))
            guard let self else { return }
            self.follow = nil
            // As long as replies keep coming: each may have ended before it read what was said during it.
            if events == 0 { self.interjected = false }
            if sawEnd, self.interjected, !self.ended { self.followReply(fresh: false) }
        }
    }

    private static func describe(_ error: any Error) -> String {
        (error as? LocalizedError)?.errorDescription ?? error.localizedDescription
    }
}
