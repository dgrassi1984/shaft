import Foundation
import Observation
import os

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
/// minutes later, after the conversation moved on, would be wrong, so a failed send is saved in the draft.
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
    /// The send that left `failedPhotos`. The server may have taken it and its answer been lost: the same photos sent
    /// again with no words go under its id, which the server takes once.
    private var failedSend: (mid: String, files: [URL])?
    private var sendingPhotoCount = 0
    /// Retained by file while a requested photo is queued, sending, or waiting after a failed turn.
    private var photoReplyTargets: [URL: String] = [:]
    public var canAnswerPhotoRequest: Bool { canAttachPhoto && !ending && photoReplyTargets.isEmpty }
    private var hasRequestedShot: Bool { pendingPhotos.contains { photoReplyTargets[$0.fileURL] != nil } }
    @ObservationIgnored public weak var photoRequestChat: ChatStore?
    @ObservationIgnored public var photoOriginals: PhotoOriginals?
    private enum Original {
        case preparing
        case ready(URL)
        case accepted(mid: String, index: Int)
    }
    @ObservationIgnored private var originals: [URL: Original] = [:]
    @ObservationIgnored var readPhotoCodes: @Sendable (Data) async -> [PhotoCode] = PhotoCodes.read
    @ObservationIgnored private var codeReads: [URL: Task<[PhotoCode]?, Never>] = [:]
    private var shutterOpen = false
    private var holds: Set<UUID> = []
    /// Hold a pause while the shutter's photo is being processed, so it joins the words being said.
    public var takingPhoto: Bool {
        get { shutterOpen || !holds.isEmpty || !codeReads.isEmpty }
        set { shutterOpen = newValue }
    }

    /// Reading a chosen photo takes a moment: until `attach` returns, a pause does not send the words without it. One
    /// that takes longer than `limit` follows them.
    public func holdingTurn(upTo limit: Duration = .seconds(5), _ attach: @MainActor () async -> Void) async {
        let hold = UUID()
        holds.insert(hold)
        let release = Task { [weak self] in
            do { try await Task.sleep(for: limit) } catch { return }
            self?.holds.remove(hold)
        }
        await attach()
        release.cancel()
        holds.remove(hold)
    }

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

    @discardableResult
    public func attachPhoto(data: Data, name: String, original: @escaping @Sendable () async -> Data?) -> Bool {
        guard attachPhoto(data: data, name: name) else { return false }
        guard let photoOriginals, let light = photos.last?.fileURL else { return true }
        originals[light] = .preparing
        let file = light.appendingPathExtension("original")
        let lightSize = data.count
        let release = photoOriginals.holdAwake()
        let prepare = Task.detached(priority: .utility) {
            guard let jpeg = await original() else {
                PhotoOriginals.log.error("Could not encode a voice photo original")
                return false
            }
            guard jpeg.count > lightSize else { return false }
            do {
                try PhotoOriginals.write(jpeg, to: file)
                return true
            } catch {
                PhotoOriginals.log.error("Could not stage a voice photo original")
                return false
            }
        }
        Task {
            defer { release?() }
            guard await prepare.value else {
                originals[light] = nil
                return
            }
            switch originals[light] {
            case .preparing:
                originals[light] = .ready(file)
            case .accepted(let mid, let index):
                originals[light] = nil
                enqueueOriginal(file, mid: mid, index: index)
            default:
                try? FileManager.default.removeItem(at: file)
            }
        }
        return true
    }

    @discardableResult
    public func attachPhoto(data: Data, name: String, shot: Data,
                            original: @escaping @Sendable () async -> Data?) -> Bool {
        guard attachPhoto(data: data, name: name, original: original), let file = photos.last else { return false }
        let deadline = ContinuousClock.now + .milliseconds(500)
        let read = Task { [readPhotoCodes] in
            await PhotoCodes.before(deadline) { await readPhotoCodes(shot) }
        }
        codeReads[file.fileURL] = read
        Task { [weak self] in
            let codes = await read.value
            guard let self, codeReads.removeValue(forKey: file.fileURL) != nil,
                  let index = photos.firstIndex(where: { $0.fileURL == file.fileURL }) else { return }
            photos[index].photoCodes = codes
        }
        return true
    }

    @discardableResult
    public func answerPhotoRequest(_ file: String, data: Data, name: String, shot: Data,
                                   original: @escaping @Sendable () async -> Data?) -> Bool {
        guard canAnswerPhotoRequest,
              attachPhoto(data: data, name: name, shot: shot, original: original), let photo = photos.last else {
            return false
        }
        photoReplyTargets[photo.fileURL] = file
        submit(photo: true)
        return true
    }

    private func enqueueOriginal(_ file: URL, mid: String, index: Int) {
        defer { try? FileManager.default.removeItem(at: file) }
        photoOriginals?.enqueue(file, client: client, instance: instance, mid: mid, index: index)
    }

    private func discardPhoto(_ file: OutgoingFile) {
        photoReplyTargets[file.fileURL] = nil
        codeReads.removeValue(forKey: file.fileURL)?.cancel()
        try? FileManager.default.removeItem(at: file.fileURL)
        if case .ready(let original) = originals.removeValue(forKey: file.fileURL) {
            try? FileManager.default.removeItem(at: original)
        }
    }

    public func removePhoto(_ file: OutgoingFile) {
        // By its file: the codes can arrive after the screen took its copy.
        guard pendingPhotos.contains(where: { $0.fileURL == file.fileURL }) else { return }
        photos.removeAll { $0.fileURL == file.fileURL }
        failedPhotos.removeAll { $0.fileURL == file.fileURL }
        discardPhoto(file)
    }
    public let language: VoiceLanguage
    public let instance: String
    /// The thread the session was started from (§3.5): its turns go there and its replies are followed there. Nil for
    /// the current chat (a server before threads).
    public let cid: String?
    /// The route used for this session, or the legacy chat id learned when a send was accepted.
    public var conversationID: String? { cid ?? chat }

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
    /// The conversation is over (`VoiceAction.hangUp`): whoever shows the session closes it.
    @ObservationIgnored public var onHangUp: (@MainActor () -> Void)?
    @ObservationIgnored public var onReplyEnd: (@MainActor () -> Void)?
    private var readied = -TimeInterval.infinity
    @ObservationIgnored public var draftOwner: InstancesStore?
    @ObservationIgnored public var messageLocation: MessageLocation?
    private var ended = false
    private var ending = false
    /// Send was pressed just before End.
    private var sendAtEnd = false
    /// The words not sent yet are kept for the next launch: they are not sent too.
    private var keptForQuit = false
    /// This session's name for the results it asks for (§6.7), and those said that the server does not know of yet.
    private let resultsID = UUID().uuidString
    private var resultsSaid: [String] = []
    /// The results the server gave to be said, said or not.
    private var resultsGiven: Set<String> = []
    /// When the last asking that was answered went out. This clock goes on while the Mac sleeps.
    private var resultsAskedAt: ContinuousClock.Instant?
    /// Without an answer for this long none of them begins: the server notifies them after 20 seconds.
    @ObservationIgnored var resultsStaleAfter: Duration = .seconds(15)
    /// False with a server from before them, which notifies them as ever.
    private var resultsOffered = true
    @ObservationIgnored var resultsEvery: Duration = .seconds(3)
    /// Telling the server that the conversation is over.
    private var overStep: Task<Void, Never>?
    private var closingNotices: [String] = []
    private var audioUse: IOSAudioUse?
    private var holdsAudioClaim = false
    private var runner: Task<Void, Never>?
    private var recovery: Task<Void, Never>?
    private var pendingFailure: Int?
    private var restartAttempts: [TimeInterval] = []
    private var captureGeneration = 0
    private var unmuting: Task<Void, Never>?
    private var bufferedResults: [TranscriptEvent] = []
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
    private var pendingSends: [OutgoingMessage] = []
    /// Counts each send and stop as it is decided. A send whose answer comes after a later one was decided is
    /// superseded: it starts no follow (the stop decided after it already left its reply, whose events would be taken
    /// for the next turn's reply) and its failure is not the turn now awaited (Codex review).
    private var decided = 0
    /// Replies whose heard part was told to the server.
    private var told: Set<String> = []
    /// Why the speech was last cut.
    private var cutWhy = HeardReply.Why.speech
    private var soundRows: [VoiceLogRow] = []
    /// What the audio itself did. Sent apart: a server from before these rows refuses the whole request.
    private var audioRows: [VoiceLogRow] = []
    /// A device that changes without end does not fill the log.
    private var audioChangesLeft = 40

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

    /// Take responsibility for the caller's voice claim, through the last closing notice.
    public func takeAudioClaim(_ audioUse: IOSAudioUse) {
        self.audioUse = audioUse
        holdsAudioClaim = true
    }

    private func releaseAudioClaim() {
        guard holdsAudioClaim else { return }
        holdsAudioClaim = false
        audioUse?.release(.voice)
    }

    /// Open the session: the audio, the instance's voice for this language, then listening. Throws when the audio
    /// cannot start (no permission, the transcriber's language model not installed): the screen shows why.
    public func start() async throws {
        guard state == .idle, !ended else { return }
        graph?.onAudioChange = { [weak self, weak graph] why in
            let row = VoiceAudioRow(why: why), state = graph?.audioState()
            Task { @MainActor [weak self] in self?.keepAudioChange(VoiceLogRow(.audio(row), state: state)) }
        }
        try graph?.start()
        // Not waited for, and a failure (an older server) costs only the time it would have saved.
        Task { [client, instance, cid] in try? await client.warmVoice(instance, cid: cid) }
        let voice = await client.voiceForSession(instance, language: language, within: voiceLookupTimeout)
        graph?.speechRate = client.cachedSpeed(instance)       // the answer just fetched, else the last one saved
        transcriber.measureManner(client.hearsManner(instance))
        await prepareVoice(voice)
        let post = post
        announceVoiceSubstitutionInCar()          // before the start, so it is said before listening shows
        post.yield(.start(at: VoiceClock.now()))
        try await startCapture()
        runner = Task { [weak self] in await self?.run() }
        tasks.append(Task { [weak self] in
            // The session asks, not the chat's feed: with the phone locked or in the car no screen follows the chat.
            while !Task.isCancelled, let self, self.resultsOffered {
                await self.askForResults()
                try? await Task.sleep(for: self.resultsEvery)
            }
        })
        tasks.append(Task { [weak self, transcriber] in
            var voiced: TimeInterval?, classified = -TimeInterval.infinity
            while !Task.isCancelled {
                try? await Task.sleep(for: .milliseconds(100))
                if let until = transcriber.voicedUntil, until != voiced {
                    voiced = until
                    post.yield(.voiced(until: until))
                }
                for sound in transcriber.sounds(after: classified) {
                    classified = max(classified, sound.during.upperBound)
                    post.yield(.sound(sound))
                }
                self?.withdrawStaleResults()          // before the tick that could say one
                post.yield(.tick(at: VoiceClock.now()))
            }
        })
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
                self.transcriber.measureManner(self.client.hearsManner(self.instance))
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
    public func submit() { submit(photo: false) }

    private func submit(photo: Bool) {
        guard !ended else { return }
        if let flushing {
            sendAtEnd = true                        // End may come first
            Task { [weak self, post] in
                await flushing.value
                guard let self, !self.ending, !self.ended else { return }
                self.sendAtEnd = false
                post.yield(photo ? .photoTaken(at: VoiceClock.now()) : .submit(at: VoiceClock.now()))
            }
        } else {
            post.yield(photo ? .photoTaken(at: VoiceClock.now()) : .submit(at: VoiceClock.now()))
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

    /// The answer to a card is being sent (true), or that is over (false): Talk does not close by itself meanwhile.
    public func cardSending(_ on: Bool) {
        guard !ended, !ending else { return }
        post.yield(.cardSending(on, at: VoiceClock.now()))
    }

    /// The server has taken the answer to a card of this conversation, given by tap here or on another device: the reply
    /// it started is followed and spoken. Not for an answer left for the next cycle, which starts none.
    public func cardAnswered() {
        guard !ended, !ending else { return }
        post.yield(.replyExpected(at: VoiceClock.now()))
        // As with what you add (Add): the running reply may take it, or another begins after it.
        interjected = true
        if follow == nil { followReply(fresh: false) }
    }

    /// A result for this conversation that came outside the replies followed here, such as a cycle's: said once, in
    /// the next silence, never over anyone. `id`: the reply's or the message's. After End nothing of it is said.
    public func deliver(id: String, text: String) {
        guard !ended, !ending else { return }
        post.yield(.arrived(id: id, text: text, at: VoiceClock.now()))
    }

    /// Start a fresh silence interval with this limit. Zero keeps Talk open through silence.
    public func setIdleLimit(_ limit: TimeInterval) {
        guard !ended else { return }
        post.yield(.idleLimit(limit, at: VoiceClock.now()))
    }

    private func startCapture() async throws {
        captureGeneration += 1
        let mine = captureGeneration
        let post = post
        graph?.onMicrophoneLost = { post.yield(.captureFailed(mine)) }
        if let source = transcriber as? any RecoverableTranscriptSource {
            try await source.start(language: language, onFailure: { _ in post.yield(.captureFailed(mine)) }) {
                post.yield(.transcript($0))
            }
        } else {
            try await transcriber.start(language: language) { post.yield(.transcript($0)) }
        }
    }

    private func recoverCapture(_ generation: Int) {
        guard generation == captureGeneration, !ending, !ended else { return }
        if unmuting != nil || recovery != nil {
            pendingFailure = generation
            return
        }
        guard !muted else { return }
        let mine = muteGeneration
        recovery = Task {
            defer {
                recovery = nil
                replayCaptureFailure()
            }
            await transcriber.finish()
            guard !muted, !ending, muteGeneration == mine else { return }
            post.yield(.captureReset)
            restartAttempts.removeAll { VoiceClock.now() - $0 > 60 }
            while restartAttempts.count < 3 {
                try? await Task.sleep(for: .seconds(0.3 * Double(restartAttempts.count)))
                guard !muted, !ending, muteGeneration == mine else { return }
                restartAttempts.append(VoiceClock.now())
                do {
                    try await startCapture()
                    return
                } catch {}
            }
            guard !muted, !ending, muteGeneration == mine else { return }
            microphoneUnavailable()
        }
    }

    private func replayCaptureFailure() {
        if let pendingFailure {
            self.pendingFailure = nil
            post.yield(.captureFailed(pendingFailure))
        }
    }

    private func microphoneUnavailable() {
        muted = true
        captureGeneration += 1
        post.yield(.captureUnavailable)
        let line = language == .en ? "I cannot hear you. Unmute to try again."
            : "Non riesco a sentirti. Riattiva il microfono per riprovare."
        post.yield(.notice(line))
    }

    public func announce(_ line: String) {
        guard !ended, !ending else { return }
        post.yield(.notice(line))
    }

    /// Mute closes the capture and flushes its remaining words while the instance keeps speaking.
    /// Unmute opens a new capture after the flush.
    public func setMuted(_ on: Bool) async {
        guard !ended, !ending, on != muted, on || unmuting == nil else { return }
        muteGeneration += 1
        captureGeneration += 1
        let mine = muteGeneration
        if on {
            muted = true
            let flush = flushing ?? Task { [transcriber, post, recovery] in
                await recovery?.value
                await transcriber.finish()
                post.yield(.mute(true, at: VoiceClock.now()))
            }
            flushing = flush
            await flush.value
            if flushing == flush { flushing = nil }
        } else {
            let opening = Task {
                defer {
                    unmuting = nil
                    replayCaptureFailure()
                }
                await flushing?.value
                guard !ending, !ended, muteGeneration == mine else { return }
                flushing = nil
                restartAttempts.removeAll()
                do {
                    try await startCapture()
                    guard !ending, !ended, muteGeneration == mine else { return }
                    muted = false
                    post.yield(.mute(false, at: VoiceClock.now()))
                } catch {
                    guard !ending, !ended, muteGeneration == mine else { return }
                    microphoneUnavailable()
                }
            }
            unmuting = opening
            await opening.value
        }
    }

    /// End: the microphone and the speech stop at once, and what the microphone had heard until then is drained. With
    /// `sending`, those words are your last turn: sent once, answered in writing in the same thread. Without it, or where
    /// only Send sends, they go to the message box. A reply under way is left alone: the server finishes it.
    public func end(sending: Bool = true) async {
        guard !ended, !ending else { return }
        ending = true
        turn.beginClosing()
        captureGeneration += 1
        graph?.onMicrophoneLost = nil
        graph?.onAudioChange = nil
        tellHeard(turn.takeCutAtEnd(position: speech.position))
        speech.stopAll()
        sounds.working(false)
        sounds.waiting(false)
        await recovery?.value
        await unmuting?.value
        if let flushing { await flushing.value } else { await transcriber.finish() }
        post.finish()
        await runner?.value
        restoreBufferedResults()
        if sending, !keptForQuit, hasRequestedShot {
            apply(turn.handle(.submit(at: VoiceClock.now()), endpointing: false, hasPhotos: true, answeringPhoto: true))
        } else {
            apply(turn.endTurn(at: VoiceClock.now(), sending: sending && !keptForQuit && (turn.autoSend || sendAtEnd)))
        }
        saveUnsent(turn.takeUnsentText(), announce: false)
        apply(turn.handle(.end(at: VoiceClock.now())))
        ended = true
        let before = serverStep
        overStep = Task { [client, instance, cid] in
            await before?.value       // what was heard and your last turn go first: nothing waits for him after this
            await closeResults()
            try? await client.voiceOver(instance, cid: cid)
        }
        sendSoundRows()
        keepTriedPhotos(reason: "Voice mode closed before the photo was sent.")
        for file in pendingPhotos { discardPhoto(file) }
        photos.removeAll()
        failedPhotos.removeAll()
        follow?.cancel()
        voiceRefresh?.cancel()
        tasks.forEach { $0.cancel() }
        await transcriber.stop()
        speech.stopAll()
        sounds.working(false)
        sounds.waiting(false)
        graph?.stop()
        ending = false
        if !closingNotices.isEmpty {
            speakAfterEnd(closingNotices.joined(separator: " "))
            closingNotices.removeAll()
        } else {
            releaseAudioClaim()
        }
    }

    /// The app is quitting, so a send's final answer must be accounted for before the process exits.
    public func waitForPendingSends() async {
        await serverStep?.value
        if !closingSpeechIDs.isEmpty {
            await withCheckedContinuation { closingSpeechWaiters.append($0) }
        }
    }

    /// All that `end` left to do with the server: an app in the background is kept awake for it.
    public func waitUntilClosed() async {
        await waitForPendingSends()
        await overStep?.value
    }

    /// The closing work may wait on an unresponsive server or audio callback. A structured task group would wait
    /// for that work even after cancellation, so the deadline does not join the closing task.
    public static func waitForQuit(timeout: Duration, closing: @escaping @MainActor () async -> Void,
                                   onTimeout: @MainActor () -> Void) async {
        let clock = ContinuousClock()
        let deadline = clock.now + timeout
        var finished = false
        let task = Task {
            await closing()
            finished = true
        }
        while !finished, clock.now < deadline {
            do { try await clock.sleep(until: min(deadline, clock.now + .milliseconds(25))) } catch { break }
        }
        if !finished {
            task.cancel()
            onTimeout()
        }
    }

    /// Called at the quit deadline, including sends queued behind a reply that has not answered.
    public func preservePendingSendsForQuit() {
        keptForQuit = true
        let reason = "The app closed before the send finished."
        for send in pendingSends where !keepInChat(send, reason: reason) { saveUnsent(send.text, announce: false) }
        pendingSends.removeAll()
        keepTriedPhotos(reason: reason)
        if !ended { saveUnsent(turn.takeUnsentText(), announce: false) }
        stopClosingSpeech()
    }

    // MARK: The loop

    private func run() async {
        for await input in inbox {
            if ended { break }
            if ending {
                switch input {
                case .transcript(let event):
                    restoreBufferedResults()
                    if turn.muted { apply(turn.handle(.mute(false, at: event.at))) }
                    apply(turn.handle(.transcript(event), endpointing: false))
                case .speechFinished: apply(turn.handle(input, endpointing: false))
                case .notice(let line): closingNotices.append(line)
                case .start, .autoSend, .idleLimit: apply(turn.handle(input))
                case .submit: sendAtEnd = true             // with the words still being written down
                default: break
                }
                continue
            }
            if case .captureFailed(let generation) = input {
                recoverCapture(generation)
                continue
            }
            if case .transcript(let event) = input, turn.muted {
                bufferedResults.append(event)
                continue
            }
            if case .mute(false, _) = input {
                restoreBufferedResults()
                apply(turn.handle(input))
                continue
            }
            if case .captureUnavailable = input { restoreBufferedResults() }
            if case .speechStarted(let id, _) = input, let t = texts.removeValue(forKey: id) {
                speaking = (t.0, t.1)
            }
            if case .speechFinished(let id, _) = input { texts[id] = nil }       // dropped before it began
            // A pause during the flush must wait for the remaining transcript before sending.
            apply(turn.handle(input, endpointing: !muted && recovery == nil && flushing == nil && !takingPhoto,
                              hasPhotos: !pendingPhotos.isEmpty, answeringPhoto: hasRequestedShot))
        }
    }

    private func restoreBufferedResults() {
        guard !bufferedResults.isEmpty else { return }
        apply(turn.handle(.mute(false, at: VoiceClock.now())))
        for event in bufferedResults { apply(turn.handle(.transcript(event), endpointing: false)) }
        bufferedResults.removeAll()
    }

    private func apply(_ actions: [VoiceAction]) {
        keepSoundRows()
        for action in actions {
            switch action {
            case .state(let s):
                if state == .speaking, s != .speaking { keepSpokenRow() }
                if state != .speaking, s == .speaking { graph?.beginEchoSpan() }
                state = s
                if s == .listening || s == .ended { speaking = nil }
                // Closing, or about to: nothing sounds like it is your turn, or like it goes on.
                if s == .ended || !ending && !(s == .listening && turn.isGoodbye) { sounds.earcon(s) }
            case .send(let text):
                if let lost = speech.position?.lost, !lost.isEmpty { tellHeard(turn.takeLost(lost)) }
                send(text, manner: manner(for: text))
            case .sendAddition(let text):
                send(text, adding: true, manner: manner(for: text))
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
                let cut = turn.takeCut(position: speech.position)        // before the output forgets where it was
                if let why = cut.why { cutWhy = why }
                tellHeard(cut.replies)
                speech.stopAll()
                sendSoundRows()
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
                UXLog.shared.record(.voice, "turn", ms: Int(total * 1000), surface: shownInCar ? .carplay : nil,
                                    ["mode": .word("talk"), "turn_end": .int(Int(turnEnd * 1000))])
                guard let sent, let chat = chat ?? cid else { break }
                let sentAfter = turnEnd - sentAt     // the marks, counted from your last word as the rest is
                let marks = marks.mapValues { $0 + sentAfter }
                Task { [client, instance] in
                    try? await client.voiceHeard(instance, cid: chat, mid: sent, turnEnd: turnEnd, total: total, marks: marks)
                }
            case .resultSaid(let id, let utterances):
                // The sound broke off under it: not heard, so it is left to be notified.
                if speech.position?.lost.contains(where: utterances.contains) != true { resultsSaid.append(id) }
            case .hangUp:
                if let onHangUp { onHangUp() } else { Task { await self.end() } }
            }
        }
    }

    // MARK: The server

    /// What cycles sent into this conversation is said in the next silence, once. What was said is told with the next
    /// asking, until the server has it.
    private func askForResults() async {
        guard !ended, !ending else { return }
        let said = resultsSaid, asked = ContinuousClock.now
        do {
            let results = try await client.voiceResults(instance, cid: chat ?? cid, session: resultsID, said: said)
            resultsSaid.removeAll(where: said.contains)
            guard ContinuousClock.now - asked < resultsStaleAfter else { return }      // the Mac slept on the answer
            resultsAskedAt = asked
            // No longer offered: said by another device, read, or notified.
            post.yield(.withdrawn(ids: resultsGiven.subtracting(results.map(\.file))))
            for result in results {
                resultsGiven.insert(result.file)
                deliver(id: result.file, text: result.text)
            }
        } catch let error as APIError where error.status == 404 {
            resultsOffered = false
        } catch {
            // Without word from here the server soon notifies what was not said: none of it begins now. Asked again in
            // a moment, it gives again what it has not.
            post.yield(.withdrawn(ids: resultsGiven))
        }
    }

    private func withdrawStaleResults() {
        guard let asked = resultsAskedAt, ContinuousClock.now - asked > resultsStaleAfter else { return }
        resultsAskedAt = nil
        post.yield(.withdrawn(ids: resultsGiven))
    }

    /// Talk is over: what was not said is notified by the server. One that never hears of it does so a little later.
    private func closeResults() async {
        guard resultsOffered else { return }
        for delay in [0.3, nil] {
            do {
                _ = try await client.voiceResults(instance, cid: chat ?? cid, session: resultsID, said: resultsSaid, over: true)
                return
            } catch let error as APIError where error.isRetryable {
                guard let delay else { return }
                try? await Task.sleep(for: .seconds(delay))
            } catch { return }
        }
    }

    /// While you speak: the server gets the reply ready for the words heard so far, so that none of it waits for your
    /// last one. From the third word, and again every few seconds of a long turn; a failure costs only the time it
    /// would have saved.
    private func getReady(for text: String) {
        let now = VoiceClock.now()
        guard follow == nil, now - readied >= Self.readyEveryS, text.split(separator: " ").count >= 3 else { return }
        readied = now
        let before = serverStep               // what was heard of the reply you talk over is part of what it readies
        Task { [client, instance, cid] in
            await before?.value
            try? await client.warmVoice(instance, cid: cid, text: text)
        }
    }

    private static let readyEveryS: TimeInterval = 5

    /// The speech was cut: tell the server how much of each reply was heard, before the stop and before your next turn,
    /// whose answer must know it.
    private func tellHeard(_ replies: [HeardReply]) {
        for heard in replies where told.insert(heard.reply).inserted {
            let before = serverStep
            serverStep = Task { [client, instance, cid] in
                await before?.value
                guard let chat = self.chat ?? cid else { return }
                await Self.deliver(heard, to: instance, cid: chat, client)
            }
        }
    }

    /// Tried again a moment later when the connection dropped: the server takes the first report of a reply only. Given
    /// up after that: your next turn waits for it, and an answer with no report is one nobody knows to be cut.
    private static func deliver(_ heard: HeardReply, to instance: String, cid: String, _ client: APIClient) async {
        for delay in [0.3, nil] {
            do {
                return try await client.voicePosition(instance, cid: cid, heard)
            } catch let error as APIError where error.isRetryable {
                guard let delay else { return }
                try? await Task.sleep(for: .seconds(delay))
            } catch { return }                 // an older server, or a reply it does not keep
        }
    }

    /// What the microphone heard over the speech, with how it was playing: sent when the speech is cut and at the end.
    private func keepSoundRows() {
        for var row in turn.takeSoundRows() {
            row.route = VoiceAudioGraph.routeName
            row.volume = VoiceAudioGraph.playbackVolume
            row.level_db = transcriber.recentLevel.map { Double(20 * log10(max($0, 0.00001))) }
            soundRows.append(VoiceLogRow(.sound(row), state: graph?.audioState()))
        }
        if soundRows.count >= 50 { sendSoundRows() }
    }

    private func keepAudioChange(_ row: VoiceLogRow) {
        guard audioChangesLeft > 0 else { return }
        audioChangesLeft -= 1
        audioRows.append(row)
        if audioRows.count >= 25 { sendSoundRows() }
    }

    /// How much of its own voice was heard over all it just said: kept also when nothing went wrong, or how often
    /// something does could not be told.
    private func keepSpokenRow() {
        guard let graph, let span = graph.takeEchoSpan() else { return }
        var row = VoiceAudioRow(why: .spoken), state = graph.audioState()
        row.looks = span.count
        row.echo_max = span.highest
        state.echo_share = span.share
        audioRows.append(VoiceLogRow(.audio(row), state: state))
        if audioRows.count >= 25 { sendSoundRows() }
    }

    private func sendSoundRows() {
        guard let chat = chat ?? cid else { return }
        for rows in [soundRows, audioRows] {
            for from in stride(from: 0, to: rows.count, by: 50) {          // the most a request takes
                let part = Array(rows[from..<min(from + 50, rows.count)])
                Task { [client, instance] in try? await client.voiceLog(instance, cid: chat, rows: part) }
            }
        }
        soundRows = []
        audioRows = []
    }

    /// How the turn being sent was said, measured here while it was transcribed; nil leaves the words alone.
    private func manner(for text: String) -> SpokenManner? {
        turn.takeSaid().flatMap { transcriber.manner(of: $0) }?.fitted(to: text)
    }

    private func send(_ text: String, adding: Bool = false, manner: SpokenManner? = nil) {
        draftOwner?.flushDrafts()
        let reserved = pendingPhotos
        let reads = reserved.map { codeReads.removeValue(forKey: $0.fileURL) }
        photos.removeAll()
        failedPhotos.removeAll()
        sendingPhotoCount += reserved.count
        var message = OutgoingMessage(mid: mid(text: text, files: reserved), text: text, mode: .now, files: reserved,
                                      voice: true, cid: cid)
        let again = message.mid == failedSend?.mid
        message.manner = manner
        if shownInCar { message.surface = .carplay }
        UXLog.shared.beginSend(message, instance: instance, server: client.credential.baseURL,
                              surface: shownInCar ? .carplay : nil)
        pendingSends.append(message)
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
            for (index, read) in reads.enumerated() {
                if let read { message.files[index].photoCodes = await read.value }
            }
            // The app may have kept these words in the message box while the send waited.
            if self.keptForQuit, !self.pendingSends.contains(where: { $0.mid == message.mid }) {
                for file in message.files { self.discardPhoto(file) }
                self.sendingPhotoCount -= message.files.count
                return
            }
            // A preceding send may have failed while this turn was already waiting to send.
            // Under an id tried before they would be lost: a server that has it takes nothing more. They wait their turn.
            if !again {
                message.files.insert(contentsOf: self.failedPhotos, at: 0)
                self.sendingPhotoCount += self.failedPhotos.count
                self.failedPhotos.removeAll()
            }
            let photos = message.files
            message.replyTarget = photos.lazy.compactMap { self.photoReplyTargets[$0.fileURL] }.first
            let outgoing = message
            if let index = self.pendingSends.firstIndex(where: { $0.mid == message.mid }) {
                self.pendingSends[index] = outgoing            // with the photos of the send that failed before it
            }
            defer { self.sendingPhotoCount -= photos.count }
            do {
                let answer: SendResponse
                if let location = self.messageLocation {
                    answer = try await location.send(to: instance) {
                        try await Self.deliver(outgoing, to: instance, client)
                    }
                } else {
                    answer = try await Self.deliver(outgoing, to: instance, client)
                }
                self.pendingSends.removeAll { $0.mid == message.mid }
                if let target = message.replyTarget, answer.answer != nil {
                    self.photoRequestChat?.recordMarkedAnswer(file: target, mid: message.mid, response: answer)
                }
                for (index, file) in photos.enumerated() {
                    self.photoReplyTargets[file.fileURL] = nil
                    try? FileManager.default.removeItem(at: file.fileURL)
                    switch self.originals[file.fileURL] {
                    case .preparing:
                        self.originals[file.fileURL] = .accepted(mid: message.mid, index: index)
                    case .ready(let original):
                        self.originals[file.fileURL] = nil
                        self.enqueueOriginal(original, mid: message.mid, index: index)
                    default: break
                    }
                }
                if !adding, mine == self.decided { self.mark("taken_s") }
                if let chat = answer.chat { self.chat = chat }
                post.yield(.sendAnswered(said: answer.said, at: VoiceClock.now()))
                if adding {
                    // Which reply took it only the server knows; one that ended before reading it is followed by
                    // another, which answers it.
                    guard !self.ended, !self.ending, mine == self.decided else { return }
                    self.interjected = true
                    if self.follow == nil { self.followReply(fresh: false) }
                    return
                }
                // The send starts the reply before it answers (§6.1): follow it now, unless the reply already
                // followed takes this turn as an interjection, or a later stop or send superseded it.
                if !self.ended, !self.ending, self.follow == nil, mine == self.decided { self.followReply(fresh: true) }
            } catch {
                let waiting = self.pendingSends.contains { $0.mid == message.mid }
                if waiting, self.ended || self.ending, self.keepInChat(message, reason: Self.describe(error)) {
                    self.tell(self.language == .en ? "I could not send that. It is in the chat, to send again."
                              : "Non sono riuscito a inviarlo. È nella chat, da inviare di nuovo.", announce: true)
                } else if message.text.isEmpty {
                    self.statusLine = Self.describe(error)
                } else if waiting {
                    self.saveUnsent(message.text, announce: true)
                }
                self.pendingSends.removeAll { $0.mid == message.mid }
                if self.ended || self.ending || self.keptForQuit {
                    for file in photos { self.discardPhoto(file) }
                } else {
                    self.failedSend = self.failedPhotos.isEmpty && !photos.isEmpty
                        ? (message.mid, photos.map(\.fileURL)) : nil
                    self.failedPhotos.insert(contentsOf: photos, at: 0)
                }
                if !self.ending, !self.ended {
                    if adding, message.text.isEmpty {
                        post.yield(.additionFailed(message: Self.describe(error), at: VoiceClock.now()))
                    } else if !adding, mine == self.decided {
                        post.yield(.sendFailed(message: self.statusLine, at: VoiceClock.now()))
                    }
                }
            }
        }
    }

    /// Send it, and again a moment later when the connection dropped: the same message with the same id, which the server
    /// takes once. Its answer lost on the way, a photo that had arrived would go again with your next words.
    private static func deliver(_ message: OutgoingMessage, to instance: String,
                                _ client: APIClient) async throws -> SendResponse {
        for delay in [0.3, 1.0] {
            do { return try await client.send(instance, message) } catch let error as APIError where error.isRetryable {
                try await Task.sleep(for: .seconds(delay))
            }
        }
        return try await client.send(instance, message)
    }

    /// A photo is not lost with the conversation: its message, words and request included, waits in the chat as not sent.
    /// False when there is no photo, or no place to keep it. The session's own copies are left to the caller.
    private func keepInChat(_ message: OutgoingMessage, reason: String) -> Bool {
        guard !message.files.isEmpty, let draftOwner, draftOwner.draftWritesAllowed else { return false }
        var message = message
        message.replyTarget = message.replyTarget ?? message.files.lazy.compactMap { self.photoReplyTargets[$0.fileURL] }.first
        do {
            try draftOwner.outbox.keep(message, to: instance, reason: reason)
            return true
        } catch {
            statusLine = Self.describe(error)
            return false
        }
    }

    private func mid(text: String, files: [OutgoingFile]) -> String {
        if text.isEmpty, let failedSend, failedSend.files == files.map(\.fileURL) { return failedSend.mid }
        return OutgoingMessage.newMid()
    }

    /// The photos left by a send that failed, and one taken for a request. A photo never sent is dropped at End.
    private func keepTriedPhotos(reason: String) {
        let tried = failedPhotos + photos.filter { photoReplyTargets[$0.fileURL] != nil }
        let message = OutgoingMessage(mid: mid(text: "", files: tried), text: "", files: tried, voice: true, cid: cid)
        guard keepInChat(message, reason: reason) else { return }
        for file in tried { removePhoto(file) }
    }

    private func saveUnsent(_ text: String, announce: Bool) {
        guard !text.isEmpty else { return }
        let line: String
        var shouldAnnounce = announce
        do {
            guard let draftOwner else { throw APIError.notPaired }
            try draftOwner.appendVoiceDraft(text, instance: instance, cid: cid)
            if announce {
                line = language == .en ? "I could not send that. It is in the message box."
                    : "Non sono riuscito a inviarlo. È nella casella del messaggio."
            } else {
                line = language == .en ? "Your words are in the message box." : "Le tue parole sono nella casella del messaggio."
            }
        } catch {
            shouldAnnounce = true
            line = language == .en ? "I could not save these words: " + text
                : "Non sono riuscito a salvare queste parole: " + text
        }
        tell(line, announce: shouldAnnounce)
    }

    private func tell(_ line: String, announce: Bool) {
        statusLine = line
        guard announce else { return }
        if ending {
            closingNotices.append(line)
        } else if ended {
            speakAfterEnd(line)
        } else {
            post.yield(.notice(line))
        }
    }

    private var closingSpeechIDs: Set<Int> = []
    private var closingSpeechID = 0
    private var closingSpeechWaiters: [CheckedContinuation<Void, Never>] = []
    private var closingSpeechWatchdog: Task<Void, Never>?
    @ObservationIgnored var closingSpeechTimeout: Duration = .seconds(10)

    private func speakAfterEnd(_ line: String) {
        if let audioUse, !holdsAudioClaim {
            // A send may fail after end released the audio. Speak only if it is still available.
            guard audioUse.claim(.voice) else { return }
            holdsAudioClaim = true
        }
        closingSpeechID -= 1
        closingSpeechIDs.insert(closingSpeechID)
        speech.hold(false)
        speech.speak(id: closingSpeechID, text: line, onStart: { _ in }, onFinish: { [self] id in
            Task { @MainActor in
                guard self.closingSpeechIDs.remove(id) != nil, self.closingSpeechIDs.isEmpty else { return }
                self.stopClosingSpeech()
            }
        })
        closingSpeechWatchdog?.cancel()
        closingSpeechWatchdog = Task { [weak self] in
            guard let self else { return }
            do { try await Task.sleep(for: self.closingSpeechTimeout) } catch { return }
            self.stopClosingSpeech()
        }
    }

    private func stopClosingSpeech() {
        closingSpeechWatchdog?.cancel()
        closingSpeechWatchdog = nil
        closingSpeechIDs.removeAll()
        speech.stopAll()
        graph?.stop()
        if ended, !ending { releaseAudioClaim() }
        for waiter in closingSpeechWaiters { waiter.resume() }
        closingSpeechWaiters.removeAll()
    }

    private func stopReply() {
        // Its late events would be ignored anyway (VoiceTurn); stop reading them.
        follow?.cancel()
        follow = nil
        interjected = false
        let post = post
        let before = serverStep
        let why = cutWhy
        decided += 1
        serverStep = Task { [client, instance, cid] in
            await before?.value                         // the send that started it has answered: its chat is known
            guard let chat = self.chat ?? cid else { return }
            do {
                let stopped = try await client.stop(instance, cid: chat)
                if let id = stopped.reply {
                    post.yield(.replyStopped(id: id, at: VoiceClock.now()))
                    // Stopped before any event of it came: nothing of it was heard.
                    if self.told.insert(id).inserted {
                        await Self.deliver(HeardReply(reply: id, why: why), to: instance, cid: chat, client)
                    }
                }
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
                        guard !Task.isCancelled else { return }
                        events += 1
                        self?.held = (event.reply, event.seq)
                        post.yield(.stream(event, at: VoiceClock.now()))
                        if event.type == .draft { self?.mark("text_s") }
                        if event.type == .toolEnd, event.ok == true, Self.isSetMySettingTool(event.name) {
                            self?.refreshVoiceSettings()
                        }
                        if event.type == .end {
                            sawEnd = true
                            self?.onReplyEnd?()
                        }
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
