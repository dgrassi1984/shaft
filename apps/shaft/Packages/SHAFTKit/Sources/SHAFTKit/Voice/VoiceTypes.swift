import Foundation

// The voice engine's shared vocabulary (M2). Every voice file builds on these names:
// - SpeechText.swift        what is spoken: markdown pieces in, spoken sentences out (SpeechChunker: SpeechChunking)
// - VoiceTurn.swift         the turn state machine: VoiceInput in, VoiceAction out, no audio, no network
// - ChatStreamClient.swift  the reply stream (§6.1 of docs/app-api.md) and the voice routes (§17)
// - VoiceAudio*.swift       microphone + on-device transcriber, speech output, working sound, earcons
// - VoiceSession.swift      the conductor that wires them together
// Times are seconds on one monotonic clock (VoiceClock), never wall-clock dates: the state machine is driven by the
// times in its inputs, so tests run it without waiting.

/// The two languages a voice session speaks and hears. The voice screen's toggle picks one; it sets the
/// transcriber's locale, the speaking voice and the reply language.
public enum VoiceLanguage: String, Codable, Sendable, CaseIterable {
    case en, it

    /// The transcriber's locale (SpeechTranscriber).
    public var localeIdentifier: String { self == .en ? "en_US" : "it_IT" }
    /// The speech synthesizer's language (AVSpeechSynthesisVoice).
    public var bcp47: String { self == .en ? "en-US" : "it-IT" }
}

/// One monotonic clock for every voice time stamp.
public enum VoiceClock {
    public static func now() -> TimeInterval { ProcessInfo.processInfo.systemUptime }
}

/// The voice settings. Defaults are the plan's; M3 tunes them from a real session.
public struct VoiceTuning: Sendable, Equatable, Codable {
    /// How long you pause before your turn ends (with `autoSend`). 0.8 s cut people off mid-thought in the car
    /// (2026-12-02): pauses to think run longer than that.
    public var endpointS: TimeInterval
    /// Your turn is sent when you pause (`endpointS`). Off: only Send sends it, however long you pause.
    public var autoSend: Bool
    /// Words of yours, heard while the instance speaks, that stop it at once whatever they are (barge-in).
    public var bargeWords: Int
    /// No answer text and no tool for this long: the waiting sound starts, and a status that tells something is read.
    /// A tool still running after `fillerS × 3`: its name is read. At most one such line every `fillerS × 3`.
    public var fillerS: TimeInterval
    /// The sounds: the working sound while a tool runs, the waiting sound while the reply keeps you waiting in silence
    /// (before its first text, or for a cycle).
    public var workingSound: Bool
    /// Its volume, 0…1.
    public var workingVolume: Float
    /// After a `tool_end`, the working sound keeps playing this long, so back-to-back tools leave no gap.
    public var workingGraceS: TimeInterval
    /// How long Talk listens in silence before it announces that it will close. Zero means Never.
    public var idleS: TimeInterval

    public static let idleChoices: [TimeInterval] = [60, 300, 600, 1200, 0]

    /// The end-of-turn wait before 2026-12-02.
    public static let oldDefaultEndpointS: TimeInterval = 0.8

    /// A tuning saved as JSON on a device, laid over the defaults: one saved by an older build that lacks a newer field
    /// keeps the rest of what was chosen, and the new field takes its default. One saved before `autoSend` existed
    /// whose end-of-turn wait is still the old default never chose it (the settings form saves every field when any
    /// one changes): it takes the new default too.
    public static func saved(_ json: Data) throws -> VoiceTuning {
        let base = try JSONSerialization.jsonObject(with: JSONEncoder().encode(VoiceTuning())) as? [String: Any] ?? [:]
        var saved = try JSONSerialization.jsonObject(with: json) as? [String: Any] ?? [:]
        if saved["autoSend"] == nil, (saved["endpointS"] as? Double) == oldDefaultEndpointS {
            saved["endpointS"] = nil
        }
        let merged = base.merging(saved) { _, chosen in chosen }
        return try JSONDecoder().decode(VoiceTuning.self, from: JSONSerialization.data(withJSONObject: merged))
    }

    public init(endpointS: TimeInterval = 1.5, autoSend: Bool = true, bargeWords: Int = 2, fillerS: TimeInterval = 3,
                workingSound: Bool = true, workingVolume: Float = 0.25, workingGraceS: TimeInterval = 0.6,
                idleS: TimeInterval = 60) {
        self.endpointS = endpointS
        self.autoSend = autoSend
        self.bargeWords = bargeWords
        self.fillerS = fillerS
        self.workingSound = workingSound
        self.workingVolume = workingVolume
        self.workingGraceS = workingGraceS
        self.idleS = idleS
    }
}

/// One result from the on-device transcriber. A volatile result replaces the previous volatile one; a final result
/// is kept and the volatile text after it starts again empty (SpeechTranscriber's own semantics).
public struct TranscriptEvent: Sendable, Equatable {
    public var text: String
    public var isFinal: Bool
    public var at: TimeInterval
    /// The audio it transcribes, from when to when on VoiceClock; nil when the source does not say.
    public var audio: ClosedRange<TimeInterval>?
    /// Each piece of `text` (about a word) with when it was said, on VoiceClock; empty when the source does not say
    /// (a volatile result never does).
    public var words: [Word]
    /// How sure the transcriber is of the word it is surest of, 0…1; nil when it does not say (a volatile result never does).
    public var confidence: Double?

    public struct Word: Sendable, Equatable {
        public var text: String
        public var said: ClosedRange<TimeInterval>

        public init(text: String, said: ClosedRange<TimeInterval>) {
            self.text = text
            self.said = said
        }
    }

    public init(text: String, isFinal: Bool, at: TimeInterval, audio: ClosedRange<TimeInterval>? = nil,
                words: [Word] = [], confidence: Double? = nil) {
        self.text = text
        self.isFinal = isFinal
        self.at = at
        self.audio = audio
        self.words = words
        self.confidence = confidence
    }

    /// The first words of `text` were left out: their times go too, so that `count` words are left, each with its own.
    mutating func keepLast(_ count: Int) {
        var left = words.reduce(0) { $0 + VoiceTurn.wordCount($1.text) }
        while left > count, let first = words.first {
            left -= VoiceTurn.wordCount(first.text)
            words.removeFirst()
        }
    }
}

/// What the voice screen shows, each with its earcon: listening → you're talking → thinking → speaking → listening.
public enum VoiceState: String, Sendable, Equatable, CaseIterable {
    case idle            // not started
    case listening       // waiting for you
    case userTalking     // you are talking
    case thinking        // your turn was sent; nothing spoken yet
    case speaking        // the instance's reply is being spoken
    case ended           // End pressed: the chat stays open as it is
}

/// Everything that happens to a voice session, in order, each with its time on VoiceClock.
public enum VoiceInput: Sendable, Equatable {
    /// Voice mode opened: start listening.
    case start(at: TimeInterval)
    /// Speak a voice substitution notice when the operator is between turns.
    case announceVoiceSubstitution(String)
    /// A transcriber result (ignored while muted).
    case transcript(TranscriptEvent)
    case captureFailed(Int)
    case captureReset
    case captureUnavailable
    case notice(String)
    /// The microphone last picked up a voice at this time (`VoiceActivityMeter`), before the transcriber has any word
    /// of it. Sent before a tick whenever it changed; a source that cannot tell sends none.
    case voiced(until: TimeInterval)
    /// What a moment of the sound was (`HeardSound`). Sent before a tick; a source that cannot tell sends none.
    case sound(HeardSound)
    /// The clock moved on. The conductor sends one at least every 100 ms.
    case tick(at: TimeInterval)
    /// The send of your turn answered (§6); `said` is its status line.
    case sendAnswered(said: String, at: TimeInterval)
    /// The send failed; `message` is for the screen.
    case sendFailed(message: String, at: TimeInterval)
    /// What you added did not reach the reply under way, which goes on without it; `message` is for the screen.
    case additionFailed(message: String, at: TimeInterval)
    /// An event of the reply stream (docs/app-api.md §6.1).
    case stream(ChatStreamEvent, at: TimeInterval)
    /// The stream closed or could not open; `message` is for the screen (nil: closed after `end`, or `409
    /// not_replying`).
    case streamClosed(message: String?, at: TimeInterval)
    /// The speech output began the utterance `id` (a `.speak` action's id).
    case speechStarted(id: Int, at: TimeInterval)
    /// The speech output finished the utterance `id`, or dropped it on `.stopSpeaking`.
    case speechFinished(id: Int, at: TimeInterval)
    /// Mute on: the microphone is off and the instance keeps speaking. Off: listening again.
    case mute(Bool, at: TimeInterval)
    /// Send pressed: what you said so far is your turn, now, pause or not.
    case submit(at: TimeInterval)
    /// The photo it asked for was taken: it goes with the words being said, at their end, or at once when there are none.
    case photoTaken(at: TimeInterval)
    /// Add pressed while it thinks or speaks: what you say next goes to the reply under way, which goes on.
    case add(at: TimeInterval)
    /// Sending on a pause turned on or off (`VoiceTuning.autoSend`) while the session runs.
    case autoSend(Bool, at: TimeInterval)
    /// Something other than your voice started a reply in this conversation (a card answered, by tap or on another
    /// device): it is followed and spoken as yours is. Begun while you talk, it is held and said after (`arrived`).
    case replyExpected(at: TimeInterval)
    /// The answer to a card is on its way to the server, which may take a while to act on it; false: it has answered, or
    /// failed. Meanwhile, for a few minutes at most, Talk does not close by itself.
    case cardSending(Bool, at: TimeInterval)
    /// A result for this conversation that no reply followed here carries: said once, in the next silence. `id` names
    /// it (a reply's or a message's): one already followed, or given before, is not said again.
    case arrived(id: String, text: String, at: TimeInterval)
    /// Not to be said any more, unless it has begun: the server may notify it meanwhile. It can arrive again.
    case withdrawn(ids: Set<String>)
    /// The silence limit (`VoiceTuning.idleS`) changed while the session runs.
    case idleLimit(TimeInterval, at: TimeInterval)
    /// The server named the reply a `.stopReply` stopped (§7.2): none of it is spoken, even if its events come later
    /// on the stream followed for your next turn.
    case replyStopped(id: String, at: TimeInterval)
    /// End pressed.
    case end(at: TimeInterval)
}

/// What the session must do, in order. The state machine decides; the conductor carries it out.
public enum VoiceAction: Sendable, Equatable {
    /// The state changed (show it, play its earcon).
    case state(VoiceState)
    /// Send your turn: `POST /app/v1/chat/<n>/send`, `voice=1`, `mode=now` (a new reply, or an interjection), then
    /// follow the reply stream.
    case send(text: String)
    /// Send your words as a message of the running reply, which goes on and is still followed.
    case sendAddition(text: String)
    /// `POST /app/v1/chat/<n>/stop`: "stop" / "basta" said alone while it replied, or you talked over it (barge-in).
    case stopReply
    /// The stream followed after your turn closed with nothing of that turn's reply on it (the reply it showed was one
    /// you stopped): follow the next reply.
    case followNext
    /// Queue `text` to be spoken, after what is already queued. `isStatus`: a status line (a filler), not the
    /// instance's own words — shown and spoken as status.
    case speak(id: Int, text: String, isStatus: Bool)
    /// Drop everything queued and stop the current utterance now (barge-in, stop, end).
    case stopSpeaking
    /// Hold the speech where it is (true) while you add something, or until it is known whether a sound over it was you,
    /// and carry on from there (false).
    case holdSpeaking(Bool)
    /// The working sound on or off.
    case workingSound(Bool)
    /// The waiting sound on or off: a soft tick looping while the reply keeps you waiting in silence.
    case waitingSound(Bool)
    /// Lower the working sound while you talk (true), back to its volume after (false).
    case duckWorkingSound(Bool)
    /// Your live transcript, for the screen ("" clears it).
    case showTranscript(String)
    /// A line for the screen: a failure, a substitution, the send's status.
    case showStatus(String)
    /// From the end of your turn to the first spoken word of the reply, measured; shown on the voice screen.
    case latency(TimeInterval)
    /// What you waited, from your last word (where the microphone tells when that was): until your turn was sent, and
    /// until the reply's first spoken word. Once per turn, with `latency`; kept with the answer on the server.
    case waited(turnEnd: TimeInterval, total: TimeInterval)
    /// A result given by `.arrived` was said, to its end or until you talked over it: it needs no other delivery. One the
    /// session's end cut short was not. `utterances`: the ids it was spoken as.
    case resultSaid(id: String, utterances: ClosedRange<Int>)
    /// Close the conversation: nothing was said for the chosen silence limit, and you were told; or the instance said
    /// goodbye (`ChatStreamEvent.closesTalk`) and you said nothing more.
    case hangUp
}

/// Markdown pieces of a reply in (as they stream), sentences ready to speak out. SpeechText.swift has the real one;
/// VoiceTurn takes any, so its tests need no markdown.
public protocol SpeechChunking: Sendable {
    /// A piece of the reply's markdown, as streamed. Returns the sentences now complete, rendered for speech
    /// (markdown marks dropped, tables and code announced), in order. Empty while a sentence is still open.
    mutating func feed(_ markdown: String) -> [String]
    /// The reply's text ended: whatever is still open, rendered.
    mutating func finish() -> [String]
    /// What is still open reads as a finished sentence: it only waits for the next character to be sure.
    var restsOnASentence: Bool { get }
    /// The markdown behind each sentence the last `feed` or `finish` returned, with what was skipped before it: joined,
    /// they are the text received so far. Empty from a chunker that does not keep it.
    var sources: [String] { get }
}

public extension SpeechChunking {
    var restsOnASentence: Bool { false }
    var sources: [String] { [] }
}

/// The microphone and transcriber, or a recorded file standing in for them (Debug test hook).
public protocol TranscriptSource: AnyObject, Sendable {
    /// Start hearing in `language`. Each result goes to `onResult`, on any thread.
    func start(language: VoiceLanguage, onResult: @escaping @Sendable (TranscriptEvent) -> Void) async throws
    /// Stop hearing new audio, deliver the results for audio already heard, then stop.
    func finish() async
    /// Stop hearing and discard pending results. Safe to call when not started.
    func stop() async
    /// When a voice was last picked up, on VoiceClock; nil when nothing was yet, or the source cannot tell.
    var voicedUntil: TimeInterval? { get }
    /// The loudest the microphone picked up in the last moments (RMS, 0…1), after echo cancellation; nil when the
    /// source cannot tell.
    var recentLevel: Float? { get }
    /// What the sound was in the windows that ended after `time`, oldest first; none when the source cannot tell.
    func sounds(after time: TimeInterval) -> [HeardSound]
    /// Whether it also measures how you say things (`manner`). Off: nothing is measured.
    func measureManner(_ on: Bool)
    /// How a turn was said, from the same sound; nil when that is off, was not clear enough, or cannot be told here.
    func manner(of turn: SaidTurn) -> SpokenManner?
}

public extension TranscriptSource {
    func finish() async { await stop() }
    var voicedUntil: TimeInterval? { nil }
    var recentLevel: Float? { nil }
    func sounds(after time: TimeInterval) -> [HeardSound] { [] }
    func measureManner(_ on: Bool) {}
    func manner(of turn: SaidTurn) -> SpokenManner? { nil }
}

/// A long-lived source can report an analyzer failure that happens after start returns.
public protocol RecoverableTranscriptSource: TranscriptSource {
    func start(language: VoiceLanguage, onFailure: @escaping @Sendable (String) -> Void,
               onResult: @escaping @Sendable (TranscriptEvent) -> Void) async throws
}

/// Where the speech is: the utterance playing now, or between two the last one played, and how much of it was heard.
public struct SpeechPosition: Sendable, Equatable {
    public var id: Int
    /// 1 only when all of it was played; nil when it cannot be told (the utterance is still being generated, and no
    /// earlier one says how fast this voice speaks).
    public var fraction: Double?
    /// Utterances that ended without being played whole: the audio engine was down, or their speech stopped coming.
    public var lost: Set<Int>

    public init(id: Int, fraction: Double?, lost: Set<Int> = []) {
        self.id = id
        self.fraction = fraction
        self.lost = lost
    }
}

/// Speech out in the instance's voice. Utterances play in the order queued.
public protocol SpeechOutput: AnyObject, Sendable {
    /// Select an installed voice or the language default. Return a screen message when the chosen voice is missing.
    func useVoice(identifier: String?, name: String?, language: VoiceLanguage) -> String?
    /// Select the session's voice, looking for a stand-in when the chosen voice is missing.
    /// Return its screen message and stand-in name. A message without a name means the system voice is used.
    func prepareVoice(identifier: String?, name: String?, language: VoiceLanguage) async
        -> (message: String?, standInName: String?)
    /// Queue one utterance. `onStart` and `onFinish` come once each, on any thread; `onFinish` also when it is
    /// dropped by `stopAll`.
    func speak(id: Int, text: String, onStart: @escaping @Sendable (Int) -> Void,
               onFinish: @escaping @Sendable (Int) -> Void)
    /// Drop the queue and stop the current utterance now.
    func stopAll()
    /// Pause in place: nothing plays, and what is queued meanwhile waits. Off: it carries on from there.
    func hold(_ on: Bool)
    /// The utterance that has begun and not finished, as played, never as generated; between two, the last one played.
    var position: SpeechPosition? { get }
}

public extension SpeechOutput {
    func hold(_ on: Bool) {}
    var position: SpeechPosition? { nil }

    func prepareVoice(identifier: String?, name: String?, language: VoiceLanguage) async
        -> (message: String?, standInName: String?) {
        (useVoice(identifier: identifier, name: name, language: language), nil)
    }
}

/// The soft looping "working" sound, the "waiting" sound and the state earcons.
public protocol VoiceSounds: AnyObject, Sendable {
    func working(_ on: Bool)
    /// The waiting sound on or off. The working sound wins while both are on.
    func waiting(_ on: Bool)
    func duckWorking(_ ducked: Bool)
    func setWorkingVolume(_ volume: Float)
    func earcon(_ state: VoiceState)
}
