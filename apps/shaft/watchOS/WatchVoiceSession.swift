import AVFoundation
import Observation
import WatchConnectivity
import WatchKit

/// A spoken conversation with one instance: the microphone stays open from turn to turn until it is closed. What to do
/// with each sound is WatchVoiceTurn's to say; this carries it out.
@MainActor
@Observable
final class WatchVoiceSession {
    /// Whom you are talking with, nil while closed.
    private(set) var instance: String? {
        didSet {
            guard instance != oldValue else { return }
            if let oldValue { onClosed?(oldValue) }
            onOpenChanged?()
        }
    }
    private(set) var state = WatchVoiceTurn.State.listening
    private(set) var starting = false
    /// The sound was taken away (a call), or does not stay open: Resume opens it again.
    private(set) var paused = false
    /// The sound broke off and is opening again by itself.
    private(set) var reopening = false
    /// A voice over the reply interrupts it. False when this watch's sound does not stay open with echo cancellation:
    /// it then listens only when the reply is over, and Interrupt stops it.
    private(set) var hearsOverReply = true
    /// The last thing you said, as it was understood.
    private(set) var said: String?
    private(set) var problem: String?
    /// The iPhone does not answer: what you say is kept, and sent when it does.
    private(set) var phoneSilent = false
    /// That is as much as one turn holds: nothing more is kept until the iPhone answers.
    private(set) var full = false

    var isOpen: Bool { instance != nil }
    /// Send what was said, by the way every message goes. Its reply is read aloud only while the conversation is open.
    @ObservationIgnored var onSend: ((String, String) -> Void)?
    /// Your last words, said as the conversation closed: their reply is only written.
    @ObservationIgnored var onLastSend: ((String, String, Date) -> Void)?
    /// It goes on after a pause: read what came meanwhile.
    @ObservationIgnored var onResumed: ((String) -> Void)?
    @ObservationIgnored var onOpenChanged: (() -> Void)?
    @ObservationIgnored var onClosed: ((String) -> Void)?

    @ObservationIgnored private let speaker: WatchSpeaker
    @ObservationIgnored private var audio: WatchVoiceAudio?
    /// What was learned about this watch's sound, kept from one conversation to the next.
    @ObservationIgnored private var recovery = WatchSoundRecovery()
    @ObservationIgnored private var turn = WatchVoiceTurn()
    /// The microphone's sound: the last moment of it, the samples not yet measured, and the time so far.
    @ObservationIgnored private var recent = Data()
    @ObservationIgnored private var unmeasured = Data()
    @ObservationIgnored private var time: TimeInterval = 0
    @ObservationIgnored private var lastTurn: TimeInterval = 0
    /// The reply was last sounding then.
    @ObservationIgnored private var spokeAt = -TimeInterval.infinity
    /// The reply that came and was not begun: a pause before its first sentence must not lose it.
    @ObservationIgnored private var unread: WatchReplyPayload?
    /// What you are saying, sent to the iPhone while you say it.
    @ObservationIgnored private var utterance: WatchVoiceUpload?
    /// The last words of a closed conversation are on their way: the iPhone takes one utterance at a time.
    @ObservationIgnored private var lastWordsUnderway = false
    /// Asking the iPhone again, after it did not answer.
    @ObservationIgnored private var retry: Task<Void, Never>?
    @ObservationIgnored private var opening = 0

    private static let bytesPerFrame = Int(WatchVoiceAudio.micRate * WatchVoiceTurn.frameS) * 2
    /// Nobody talks for this long: the microphone does not stay open by oversight.
    private static let idle: TimeInterval = 300
    private static let retryAfter: Duration = .seconds(2)
    /// What you said as it closed is sent for this long; after that it would answer nothing you still ask.
    private static let lastWordsFor: TimeInterval = 600

    init(speaker: WatchSpeaker) { self.speaker = speaker }

    func start(_ instance: String) async {
        guard !isOpen, !starting else { return }
        opening += 1
        let opening = opening
        starting = true
        problem = nil
        said = nil
        defer { if opening == self.opening { starting = false } }
        guard WCSession.default.activationState == .activated, WCSession.default.isReachable else {
            problem = "A conversation needs your iPhone nearby. Dictate works without it if the mailbox is set up."
            return
        }
        guard await AVAudioApplication.requestRecordPermission() else {
            problem = "Allow the microphone for SHAFT in the watch's Settings → Privacy."
            return
        }
        guard opening == self.opening else { return }          // closed while the permission was asked
        speaker.stop()
        self.instance = instance
        await openSound()
    }

    /// Take the sound back after a call.
    func resume() async {
        guard isOpen, paused, !reopening else { return }
        await openSound()
    }

    /// The app is on the screen again. watchOS gives the microphone back only there.
    func becameActive() {
        askAgain()
        Task { await resume() }
    }

    /// The iPhone may answer now: what waits is sent without waiting for the next try.
    func askAgain() {
        guard retry != nil else { return }
        retry?.cancel()
        retry = nil
        send()
    }

    private func openSound() async {
        let audio = self.audio ?? makeSound()
        self.audio = audio
        reopening = true
        let open = await audio.start()
        guard self.audio === audio else { return }            // ended meanwhile
        reopening = false
        if open { goOn() }                                   // or it said why not, and waits for Resume
    }

    private func makeSound() -> WatchVoiceAudio {
        let audio = WatchVoiceAudio(recovery: recovery)
        audio.onSound = { [weak self] in self?.hear($0) }
        audio.onReport = { Self.tell($0) }
        audio.onEvent = { [weak self, weak audio] event in
            guard let self, let audio, self.audio === audio else { return }
            switch event {
            case .broke: soundBroke()
            case .back: goOn()
            case .taken: soundLost("Another app or a call took the sound.")
            // The number tells which error of the system's it was.
            case .failed(let code): soundLost("The microphone did not stay on (error \(code)).")
            }
        }
        // The microphone's sound so far belongs to another conversation.
        recent = Data()
        unmeasured = Data()
        time = 0
        lastTurn = 0
        spokeAt = -.infinity
        turn = WatchVoiceTurn()
        return audio
    }

    /// The sound is open: for the first time, or again.
    private func goOn() {
        guard let audio, let instance else { return }
        let waited = paused
        recovery = audio.recovery
        hearsOverReply = recovery.echoCancelled
        turn.hearsOverReply = hearsOverReply
        speaker.output = audio
        paused = false
        reopening = false
        if waited { problem = nil }
        show()
        guard waited else { return }
        lastTurn = time
        if let unread { speak(unread) } else { onResumed?(instance) }
    }

    /// The microphone and the voice stop at once. What you were just saying is still your turn, answered in writing.
    func end(sending: Bool = true) {
        opening += 1
        starting = false
        guard let instance else { return }
        if sending { sendLastWords(to: instance) }
        speaker.stop()
        speaker.output = nil
        audio?.stop()
        audio = nil
        self.instance = nil
        paused = false
        reopening = false
        unread = nil
        forgetUtterance()
        recent = Data()
        unmeasured = Data()
        turn = WatchVoiceTurn()
        state = .listening
    }

    // MARK: - The reply

    func speak(_ reply: WatchReplyPayload) {
        // One that comes while you talk stays on the screen.
        guard isOpen, !paused, turn.state == .waiting || turn.state == .listening else { return }
        unread = reply
        speaker.speak(reply, sentence: { [weak self] in
            self?.unread = nil
            self?.turn.speaks($0)
            self?.show()
        }, finished: { [weak self] in self?.speechEnded(goodbye: reply.closesTalk) })
    }

    /// Stop the reply by hand: it is your turn.
    func interrupt() {
        guard isOpen, turn.state == .speaking else { return }
        speaker.stop()
        speechEnded()
    }

    /// The turn has no reply to read: it could not be sent, or failed.
    func replyFailed() { if isOpen { speechEnded() } }

    private func speechEnded(goodbye: Bool = false) {
        unread = nil
        turn.speechEnded(goodbye: goodbye)
        show()
    }

    // MARK: - The microphone

    private func hear(_ sound: Data) {
        guard isOpen, !paused else { return }
        unmeasured += sound
        while unmeasured.count >= Self.bytesPerFrame {
            let frame = Data(unmeasured.prefix(Self.bytesPerFrame))
            unmeasured = Data(unmeasured.dropFirst(Self.bytesPerFrame))
            time += WatchVoiceTurn.frameS
            utterance?.hear(frame)
            if utterance?.ended != false {
                // The reply's own voice is no beginning of yours.
                recent = turn.deaf ? Data()
                    : Data((recent + frame).suffix(Int(WatchVoiceAudio.micRate * turn.before) * 2))
            }
            act(turn.level(Self.level(frame), at: time))
            guard isOpen else { return }                         // that was the goodbye
            if turn.state == .speaking { spokeAt = time }
        }
        send()
        // While the iPhone does not answer your turn stays open, and only your voice counts.
        if turn.state == .speaking { lastTurn = time } else if let voicedAt = turn.voicedAt { lastTurn = max(lastTurn, voicedAt) }
        if time - lastTurn > Self.idle {
            let unsent = utterance != nil
            end(sending: false)
            problem = "The conversation closed after five quiet minutes."
                + (unsent ? " Your iPhone never got the last thing you said." : "")
        }
    }

    private static func level(_ frame: Data) -> Float {
        frame.withUnsafeBytes { raw in
            let samples = raw.bindMemory(to: Int16.self)
            let power = samples.reduce(Float(0)) { $0 + (Float($1) / 32768) * (Float($1) / 32768) }
            return (power / Float(max(1, samples.count))).squareRoot()
        }
    }

    private func act(_ actions: [WatchVoiceTurn.Action]) {
        for action in actions {
            switch action {
            case .begin:
                utterance = WatchVoiceUpload(pcm: recent, over: turn.overReply || time - spokeAt < 1)
                problem = nil
                recent = Data()
            case .finish:
                utterance?.end()
                send()
            case .goOn: utterance?.goOn()
            case .drop: forgetUtterance()
            case .holdSpeech: audio?.hold(true)
            case .resumeSpeech: audio?.hold(false)
            case .stopSpeech: speaker.stop()
            case .send(let text):
                said = text
                if let instance { onSend?(text, instance) }
            case .close: end()
            }
        }
        show()
    }

    private func show() {
        if full != turn.stuck {
            full = turn.stuck
            if full { WKInterfaceDevice.current().play(.failure) }
        }
        guard state != turn.state else { return }
        state = turn.state
        // Without looking: a tap on the wrist when it is your turn, and when your turn is taken.
        switch state {
        case .listening: WKInterfaceDevice.current().play(.start)
        case .waiting: WKInterfaceDevice.current().play(.click)
        default: break
        }
    }

    /// It opens again by itself. The reply and what you were saying go on then.
    private func soundBroke() {
        let again = reopening
        reopening = true
        if turn.state != .understanding { recent = Data() }     // you may have begun to go on
        unmeasured = Data()
        let talking = turn.state == .hearing
        act(turn.soundBroke())
        guard talking else { return }
        problem = turn.state == .hearing ? "The sound broke off for a moment: a word may be missing."
            : "The sound broke off. Say it again."
        if !again { WKInterfaceDevice.current().play(.retry) }
    }

    private func soundLost(_ why: String) {
        speaker.stop()
        act(turn.soundLost())
        if turn.state != .understanding { recent = Data() }
        unmeasured = Data()
        speaker.output = nil
        reopening = false
        problem = turn.state == .hearing ? why + " What you said is kept: resume to go on." : why
        if turn.state == .hearing { WKInterfaceDevice.current().play(.retry) }
        paused = true
    }

    // MARK: - To the iPhone

    /// Why the sound broke off, for the iPhone's interaction log. Delivered when it can be; an older iPhone app ignores it.
    private static func tell(_ report: WatchSoundReport) {
        guard WCSession.default.activationState == .activated else { return }
        WCSession.default.transferUserInfo(report.dictionary)
    }

    /// The next part of the utterance, once the one before was taken.
    private func send() {
        guard retry == nil, !lastWordsUnderway, let instance, let part = utterance?.next(for: instance) else { return }
        Task {
            let answer = await Self.ask(part)
            // Closed, or begun again: the answer is to nothing that is still being sent.
            guard let outcome = utterance?.answered(part, answer), outcome != .stale else { return }
            if outcome == .unanswered {
                phoneIsSilent()
                return
            }
            var goesOn: [WatchVoiceTurn.Action] = []
            if case .words = outcome { goesOn = turn.wordsBack() }
            // Once it ended, its words may still not come: what you go on saying belongs to it until they do.
            if turn.state == .hearing || !goesOn.isEmpty { turn.phoneAnswered() }
            if phoneSilent {
                phoneSilent = false
                WKInterfaceDevice.current().play(.success)
            }
            switch outcome {
            case .words where !goesOn.isEmpty:
                act(goesOn)
                send()
            case .words(let text):
                forgetUtterance()
                act(turn.heard(text))
            case .refused(let why):
                problem = why
                WKInterfaceDevice.current().play(.failure)
                forgetUtterance()
                act(turn.state == .understanding ? turn.heard(nil) : turn.refused())
            case .taken, .again:
                show()
                send()
            case .unanswered, .stale: break
            }
        }
    }

    /// Nothing said is lost with it: it is kept, you are told at once, and the iPhone is asked again until it answers.
    private func phoneIsSilent() {
        let (kept, actions) = turn.phoneSilent()
        guard kept else {
            // Perhaps the reply's own voice, or a cough: the held reply goes on.
            forgetUtterance()
            problem = "Your iPhone didn't answer. Say it again."
            act(turn.heard(nil))
            return
        }
        if !phoneSilent {
            phoneSilent = true
            WKInterfaceDevice.current().play(.retry)
        }
        retry = Task { [weak self] in
            do { try await Task.sleep(for: Self.retryAfter) } catch { return }
            self?.askAgain()
        }
        act(actions)
    }

    /// What you were saying when the conversation closed goes on to the iPhone by itself: a new conversation may begin
    /// meanwhile. A cough, the reply's own voice or "stop" is no turn, as always.
    private func sendLastWords(to instance: String) {
        guard var upload = utterance else { return }
        var turn = turn
        if turn.closed().contains(.goOn) { upload.goOn() }
        guard turn.state == .understanding else { return }
        upload.endAtClose()
        let closed = Date(), until = closed.addingTimeInterval(Self.lastWordsFor)
        Task {
            var why = "Your iPhone never got the last thing you said.", mine = false
            @MainActor func letGo() {
                guard mine else { return }
                mine = false
                lastWordsUnderway = false
                send()
            }
            defer { letGo() }
            sending: while Date() < until {
                if !mine, utterance != nil || lastWordsUnderway {           // what you are saying now goes first
                    try? await Task.sleep(for: .milliseconds(200))
                    continue
                }
                (mine, lastWordsUnderway) = (true, true)
                guard let part = upload.next(for: instance) else { break }
                switch upload.answered(part, await Self.ask(part)) {
                case .taken, .again: continue
                case .unanswered:
                    letGo()
                    try? await Task.sleep(for: Self.retryAfter)
                case .words(let text):
                    for case .send(let text) in turn.heard(text) {
                        if !isOpen { said = text }
                        onLastSend?(text, instance, closed)
                    }
                    return
                case .refused(let reason):
                    why = reason
                    break sending
                case .stale: break sending
                }
            }
            lastWordsFailed(why, instance)
        }
    }

    /// Another conversation may be open by now: it then says whose words they were.
    func lastWordsFailed(_ why: String, _ closed: String) {
        problem = isOpen ? "The last thing you said to \(closed) before End was not sent. \(why)" : why
        WKInterfaceDevice.current().play(.failure)
    }

    private func forgetUtterance() {
        utterance = nil
        retry?.cancel()
        retry = nil
        phoneSilent = false
        full = false
        turn.phoneAnswered()
    }

    /// The iPhone's answer, nil when none came. WatchConnectivity may take minutes to say that one was lost, so it has a
    /// time limit here.
    private static func ask(_ part: WatchVoicePart) async -> WatchVoiceAnswer? {
        let (answers, out) = AsyncStream.makeStream(of: WatchVoiceAnswer?.self)
        // Called on WatchConnectivity's queue: @Sendable, never main-actor closures (see WatchModel.askPhone).
        WCSession.default.sendMessage(part.dictionary, replyHandler: { @Sendable reply in
            out.yield(WatchVoiceAnswer(reply))
        }, errorHandler: { @Sendable _ in
            out.yield(nil)
        })
        let limit = Task {
            do { try await Task.sleep(for: .seconds(part.last ? 45 : 15)) } catch { return }
            out.yield(nil)
        }
        defer { limit.cancel() }
        for await answer in answers { return answer }
        return nil
    }
}
