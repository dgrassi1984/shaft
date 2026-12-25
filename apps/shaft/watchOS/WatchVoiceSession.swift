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
    private(set) var instance: String?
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

    var isOpen: Bool { instance != nil }
    /// Send what was said, by the way every message goes.
    @ObservationIgnored var onSend: ((String, String) -> Void)?
    /// It goes on after a pause: read what came meanwhile.
    @ObservationIgnored var onResumed: ((String) -> Void)?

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
    @ObservationIgnored private var utterance: Utterance?
    @ObservationIgnored private var opening = 0

    /// What you are saying, sent to the iPhone while you say it.
    private struct Utterance {
        let id = UUID()
        var pcm: Data
        let over: Bool
        var sent = 0
        var index = 0
        var ended = false
        var sending = false
    }

    private static let bytesPerFrame = Int(WatchVoiceAudio.micRate * WatchVoiceTurn.frameS) * 2
    /// Nobody talks for this long: the microphone does not stay open by oversight.
    private static let idle: TimeInterval = 300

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
    func becameActive() { Task { await resume() } }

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

    func end() {
        opening += 1
        starting = false
        guard isOpen else { return }
        speaker.stop()
        speaker.output = nil
        audio?.stop()
        audio = nil
        instance = nil
        paused = false
        reopening = false
        unread = nil
        utterance = nil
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
        }, finished: { [weak self] in self?.speechEnded() })
    }

    /// Stop the reply by hand: it is your turn.
    func interrupt() {
        guard isOpen, turn.state == .speaking else { return }
        speaker.stop()
        speechEnded()
    }

    /// The turn has no reply to read: it could not be sent, or failed.
    func replyFailed() { if isOpen { speechEnded() } }

    private func speechEnded() {
        unread = nil
        turn.speechEnded()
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
            if utterance?.ended == false {
                utterance?.pcm += frame
            } else {
                // The reply's own voice is no beginning of yours.
                recent = turn.deaf ? Data()
                    : Data((recent + frame).suffix(Int(WatchVoiceAudio.micRate * WatchVoiceTurn.preRoll) * 2))
            }
            act(turn.level(Self.level(frame), at: time))
            if turn.state == .speaking { spokeAt = time }
        }
        send()
        if turn.state == .hearing || turn.state == .speaking { lastTurn = time }
        if time - lastTurn > Self.idle {
            end()
            problem = "The conversation closed after five quiet minutes."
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
                utterance = Utterance(pcm: recent, over: turn.overReply || time - spokeAt < 1)
                problem = nil
                recent = Data()
            case .finish:
                utterance?.ended = true
                send()
            case .drop: utterance = nil
            case .holdSpeech: audio?.hold(true)
            case .resumeSpeech: audio?.hold(false)
            case .stopSpeech: speaker.stop()
            case .send(let text):
                said = text
                if let instance { onSend?(text, instance) }
            }
        }
        show()
    }

    private func show() {
        guard state != turn.state else { return }
        state = turn.state
        // Without looking: a tap on the wrist when it is your turn, and when your turn is taken.
        switch state {
        case .listening: WKInterfaceDevice.current().play(.start)
        case .waiting: WKInterfaceDevice.current().play(.click)
        default: break
        }
    }

    /// It opens again by itself. The reply goes on then, and what you were saying is lost.
    private func soundBroke() {
        reopening = true
        recent = Data()
        unmeasured = Data()
        let talking = turn.state == .hearing
        act(turn.soundBroke())
        if talking { problem = "The sound broke off. Say it again." }
    }

    private func soundLost(_ why: String) {
        speaker.stop()
        act(turn.soundLost())
        utterance = nil
        recent = Data()
        unmeasured = Data()
        speaker.output = nil
        reopening = false
        problem = why
        paused = true
    }

    // MARK: - To the iPhone

    /// Why the sound broke off, for the iPhone's interaction log. Delivered when it can be; an older iPhone app ignores it.
    private static func tell(_ report: WatchSoundReport) {
        guard WCSession.default.activationState == .activated else { return }
        WCSession.default.transferUserInfo(report.dictionary)
    }

    /// The next part of the utterance, once the one before was taken: a full part while you talk, what is left at the end.
    private func send() {
        guard let current = utterance, !current.sending, let instance,
              current.ended || current.pcm.count - current.sent >= WatchVoicePart.maxBytes else { return }
        let end = min(current.pcm.count, current.sent + WatchVoicePart.maxBytes)
        let part = WatchVoicePart(instance: instance, utterance: current.id, index: current.index,
                                  last: current.ended && end == current.pcm.count,
                                  pcm: current.pcm.subdata(in: current.sent..<end), over: current.over)
        utterance?.sending = true
        Task {
            let answer = await Self.ask(part)
            guard utterance?.id == part.utterance else { return }     // closed, or begun again
            utterance?.sending = false
            utterance?.sent = end
            utterance?.index += 1
            if answer.error == nil, !part.last { send(); return }
            // Refused half-way: what is still being said is lost with it.
            utterance = nil
            problem = answer.error
            if turn.state == .understanding {
                act(turn.heard(answer.error == nil ? answer.text : nil))
            } else {
                speaker.stop()
                act(turn.soundLost())
            }
        }
    }

    /// The iPhone's answer. WatchConnectivity may take minutes to say that one was lost, so it has a time limit here.
    private static func ask(_ part: WatchVoicePart) async -> WatchVoiceAnswer {
        let (answers, out) = AsyncStream.makeStream(of: WatchVoiceAnswer.self)
        // Called on WatchConnectivity's queue: @Sendable, never main-actor closures (see WatchModel.askPhone).
        WCSession.default.sendMessage(part.dictionary, replyHandler: { @Sendable reply in
            out.yield(WatchVoiceAnswer(reply))
        }, errorHandler: { @Sendable _ in
            out.yield(WatchVoiceAnswer(text: nil, error: "Your iPhone didn't answer. Say it again."))
        })
        let limit = Task {
            do { try await Task.sleep(for: .seconds(part.last ? 45 : 15)) } catch { return }
            out.yield(WatchVoiceAnswer(text: nil, error: "Your iPhone took too long. Say it again."))
        }
        defer { limit.cancel() }
        for await answer in answers { return answer }
        return WatchVoiceAnswer(text: nil, error: "Your iPhone didn't answer. Say it again.")
    }
}
