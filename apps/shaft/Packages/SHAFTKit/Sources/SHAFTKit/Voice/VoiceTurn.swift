import Foundation

/// The turn state machine of a voice session: what you say, the reply's stream and the speech
/// output's progress go in as `VoiceInput`; what the session must do comes out as `VoiceAction`s, in order. It plays
/// nothing, sends nothing and keeps no timer: every time it uses comes from its inputs (the conductor sends a `tick`
/// at least every 100 ms), so tests drive a whole conversation without waiting.
///
/// Choices the contract left open, made for a hands-free spoken conversation:
/// - **Nothing is spoken over you.** While you talk during a reply (after a barge-in), the reply's text is not
///   spoken. The step that was interrupted is not resumed either: its text is dropped until its `step_end`, since you
///   cut it off and the instance reads your interjection only at its next step. The next step, or a new reply, is
///   spoken again.
/// - **Talking over it stops it (barge-in).** Your words while it thinks or speaks stop its speech and the reply
///   itself (`.stopReply`): what you say then is a turn of its own, answered by a new reply, rather than an
///   interjection the reply it cut off would read at its next step and carry on (in the car, 2026-12-02, a turn cut
///   off mid-thought could not be taken back). While it is silent, still thinking, any word does: nothing can leak
///   then, and a turn cut off too early goes on with a word.
/// - **A sound over it holds it, and only words stop it (#543).** While it speaks, the first thing heard that is not its
///   own voice holds the speech where it is. A word people interrupt with ("no", "wait"), or `bargeWords` words, stops
///   it. A cough or a throat cleared comes as no word ("M", "Ehm"), or as a piece of the word being played: once it is
///   quiet the same speech goes on from there, nothing is sent and nothing is asked again. One other word waits, in
///   silence, for the transcriber's final result, and stops it unless that says it was hardly heard (`Doubt`).
/// - **Adding does not stop it.** After Add (`.add`), or when your words over it begin with "add" or "aggiungi"
///   (`addWords`), the speech is held where it is, what you say goes to the server as a message of the running reply
///   (read at the instance's next step, or answered right after it), and the speech carries on. What the reply says
///   meanwhile is queued, not dropped. Add with nothing said after it is given up, and "stop" still stops.
/// - **Its own voice is not you.** Words heard while the very same words are played are its own voice leaking into the
///   microphone (`SpokenTimeline`): they stop nothing, add nothing and are never your turn, however many they are, also
///   with one misheard between two of them and when they are transcribed only after it finished speaking. Yours are heard as
///   before, a repeated word of its too, since you say it after it was played.
/// - **Echo is not an interjection**, and neither is a sound that was no word: dropped, never sent.
/// - **A pause sends your turn only with `autoSend`.** Without it, you take as long as you like, and Send
///   (`.submit`) sends what you said. Send works with `autoSend` too, without waiting for the pause.
/// - **"Stop" acts on the transcriber's final result**, or after a moment of silence while the speech is held, not
///   after the end-of-turn silence: it is already "said alone". `.stopReply` is sent only while a reply is
///   still expected; when only its last sentences are still being spoken, speech stops and nothing is posted.
/// - **A reply ends at `end`, or at a failure,** and the session returns to listening once the speech already
///   queued has been spoken. A failure (`sendFailed`, `streamClosed` with a message) leaves the reply it was
///   following: nothing more of that reply is spoken.
/// - **`streamClosed(message: nil)`** after the stream's own `end` changes nothing; without one (`409 not_replying`)
///   the reply is over, as at `end`. The close of a reply you stopped, coming after your next turn was sent, is
///   ignored: that turn's reply is still to come.
/// - **Latency is measured once per turn you send**: from the moment the turn ended (the input that sent it) to the
///   first spoken word of the instance's own text after it. One turn, one reply: exactly once per reply.
/// - **Waiting is heard as sound, as unobtrusive as can be, not as words.** The working sound plays only while a
///   tool runs. The soft waiting sound (`.waitingSound`, one quiet tick every two seconds) plays while the reply
///   keeps you waiting in silence: before its first text, from `fillerS` after your turn (a narration counts as text:
///   it already said what it is doing); and at once while it waits for a cycle ("waiting: x is pausing its cycle
///   for you", "pausing a cycle"), whose phrases are never read. It stops when anything else is heard: the reply's
///   text, a status line, a tool's working sound, you talking, the reply's end. Nobody says "<name> is thinking". A
///   status line is read only when it tells something, before the reply's first text: a `detail` other than
///   "thinking" as "<name> is <detail>"; a tool running longer than three `fillerS` as "<name> is using web search"
///   (spaces for underscores). The same line is never read twice in a row. The Italian voice reads only the tool
///   line, so it never reads English.
/// - **Muting ends your turn like a pause**: with auto-send on, your words go now. In manual mode they wait for Send.
public struct VoiceTurn: Sendable {
    /// What the screen shows.
    public private(set) var state: VoiceState = .idle
    /// The microphone is off: transcripts are ignored, the instance keeps speaking.
    public private(set) var muted = false
    /// A pause ends your turn (`VoiceTuning.autoSend`); off, only Send does.
    public private(set) var autoSend: Bool
    /// The silence limit (`VoiceTuning.idleS`), as last set for this session.
    public private(set) var idleS: TimeInterval

    private let tuning: VoiceTuning
    private let language: VoiceLanguage
    private let instanceName: String
    private let makeChunker: @Sendable () -> any SpeechChunking

    private var out: [VoiceAction] = []
    private var nextId = 1
    /// Utterances queued and not yet finished; the status lines among them.
    private var queued: [Int: String] = [:]
    private var statusIds: Set<Int> = []
    private var speechEndedAt: TimeInterval?
    private var speakingID: Int?
    private var lastSpoken = ""
    private var voiceAnnouncement: String?
    private var working = false
    /// The waiting sound plays (the reply keeps you waiting in silence: before its first text, or for a cycle).
    private var waiting = false
    private var ducked = false
    private var shown = ""

    /// What the replies said aloud and how far it got; when its words were played.
    private var spoken = SpokenRecord()
    private var timeline = SpokenTimeline()
    /// The speech was cut for this reason, and `takeCut` has not told yet what was heard.
    private var cutFor: HeardReply.Why?
    private var cutRunning: String?
    /// The turn just sent, until `takeSaid`.
    private var said: SaidTurn?
    /// For the log (`takeSoundRows`).
    private var soundRows: [VoiceSoundRow] = []
    private var loggedEcho = -1

    private var heard = Heard()
    /// What you are saying is added to the reply under way: its speech is held, not dropped.
    private var adding = false
    /// Something was added to the reply last followed, which may end without reading it: another then answers it.
    private var additionOpen = false
    /// A volatile result that was taken as final; the transcriber's own final for the same words is not heard twice.
    private var promoted: String?
    /// The audio `promoted` covers ends here (nil: the source does not say).
    private var promotedUntil: TimeInterval?
    /// Those words were added to the reply: more of them in a late result is added too.
    private var promotedAdded = false
    /// They were no words of yours (`goOn`): only what follows them is.
    private var promotedDismissed = false
    /// What was dismissed was written as a word, but sounded like a cough: its final result may still say it was one.
    private var dismissedBySound = false
    /// When it was said: a later result for it may come without times.
    private var dismissedSaid: ClosedRange<TimeInterval>?
    /// What the last seconds sounded like.
    private var sounds: [HeardSound] = []
    /// With `promotedDismissed`: the words before those, already sent.
    private var sentBefore: String?
    /// The speech is held while it is not known whether what was heard over it is you.
    private var doubt: Doubt?
    /// The time of the last tick or result, for what comes without one.
    private var lastAt: TimeInterval = 0

    private var reply = Reply()
    private var chunker: any SpeechChunking
    private var deliveryPrefix = SpokenDeliveryPrefix()
    /// Replies already over: a late event of one is ignored.
    private var doneReplies: Set<String> = []
    /// A reply is expected or running: from your turn's send (or a new reply's first event) to its end or a failure.
    private var replyOpen = false
    /// An event of a followed reply came since the last send.
    private var seenSinceSend = false
    /// The reply awaited was stopped or failed before its first event: when it shows up, it is not spoken.
    private var dropUnseen = false
    /// Streams followed for this turn that closed with nothing of its reply (`.followNext`); after a few, it is over.
    private var emptyCloses = 0

    /// When the microphone last picked up a voice (`.voiced`); nil when the source does not tell.
    private var voicedUntil: TimeInterval?
    /// The photo it asked for waits for the end of what you are saying since then.
    private var photoTakenAt: TimeInterval?
    /// When the reply's last piece of text came; nil once what it left open was said or closed.
    private var draftAt: TimeInterval?
    /// Since when nobody has said anything, and whether it was said that the conversation closes.
    private var silentSince: TimeInterval?
    private var closing = false
    /// End was pressed (`beginClosing`).
    private var draining = false
    /// The reply just ended was a goodbye: once it was heard and you say nothing more, the conversation closes.
    private var goodbye = false
    /// Since when it was heard whole, with nothing else going on.
    private var goodbyeHeardAt: TimeInterval?
    /// Replies nobody asked for aloud that are still to begin (`.replyExpected`), and until when each keeps Talk open.
    private var expected: [TimeInterval] = []
    /// Until then Talk does not close by itself: a card's answer is on its way.
    private var sendingUntil: TimeInterval?
    /// Results that wait for a silence to be said, oldest first, and every one ever given (`.arrived`).
    private var arrivals: [(id: String, text: String)] = []
    private var arrived: Set<String> = []
    /// Those whose stream began while you talked: the rest of it is not taken either.
    private var passedOver: Set<String> = []
    /// Since when only a voice with no words keeps them waiting.
    private var arrivalsDueAt: TimeInterval?
    /// The one being said.
    private var saying: (id: String, text: String, utterances: ClosedRange<Int>, begun: Bool)?
    private var sentAt: TimeInterval?
    /// When your last word of the turn sent ended, as the microphone heard it.
    private var lastWordAt: TimeInterval?
    /// The first utterance id that counts for this turn's latency; nil once measured (or nothing to measure).
    private var latencyFrom: Int?
    /// Text of the reply came since your turn was sent (or since a new reply began): no more fillers.
    private var textSinceSend = false
    /// When the silence the first filler measures began: the send, a new reply, the last tool's end.
    private var quietSince: TimeInterval = 0
    private var lastFillerAt: TimeInterval?
    private var lastFillerText: String?

    /// - Parameters:
    ///   - instanceName: as spoken in status lines ("Tundra is using web search").
    ///   - chunker: makes a fresh sentence chunker; one is used per step of the reply.
    public init(tuning: VoiceTuning, language: VoiceLanguage, instanceName: String,
                chunker: @escaping @Sendable () -> any SpeechChunking) {
        self.tuning = tuning
        autoSend = tuning.autoSend
        idleS = tuning.idleS
        self.language = language
        self.instanceName = instanceName
        self.makeChunker = chunker
        self.chunker = chunker()
    }

    /// One input, in order; the actions it causes, in order. After `end`, nothing.
    public mutating func handle(_ input: VoiceInput) -> [VoiceAction] {
        handle(input, endpointing: true)
    }

    mutating func handle(_ input: VoiceInput, endpointing: Bool, hasPhotos: Bool = false, answeringPhoto: Bool = false) -> [VoiceAction] {
        guard state != .ended else { return [] }
        out = []
        switch input {
        case .start:
            if state == .idle { setState(.listening) }
        case .announceVoiceSubstitution(let line):
            voiceAnnouncement = line
            if state == .idle || state == .listening { speakVoiceAnnouncement() }
        case .end(let at):
            out.append(.stopSpeaking)
            endAdding(at: at)
            endDoubt(at: at)
            queued.removeAll()
            statusIds.removeAll()
            if working {
                working = false
                out.append(.workingSound(false))
            }
            stopWaiting()
            setState(.ended)
        default:
            guard state != .idle else { return [] }
            step(input, endpointing: endpointing, hasPhotos: hasPhotos, answeringPhoto: answeringPhoto)
            // The clock turns the waiting sound on, or a wait for a cycle at once; anything may turn it off.
            if case .tick(let at) = input { syncWaiting(at: at) } else { syncWaiting(at: nil) }
        }
        return out
    }

    /// What was heard of each reply just cut, once, right after the input that cut the speech (`.stopSpeaking`), with the
    /// output's position read before it is stopped. Empty when nothing was cut.
    mutating func takeCut(position: SpeechPosition?) -> (why: HeardReply.Why?, replies: [HeardReply]) {
        guard let why = cutFor else { return (nil, []) }
        defer { cutFor = nil; cutRunning = nil }
        return (why, spoken.cut(why: why, position: position, running: cutRunning))
    }

    /// When the turn just sent (`.send`, `.sendAddition`) was said, once, right after the input that sent it.
    mutating func takeSaid() -> SaidTurn? {
        defer { said = nil }
        return said
    }

    /// End pressed: what the transcriber still writes down, and the speech breaking off, settle nothing by themselves and do
    /// not stop the reply under way. `endTurn` settles it all once every word is in.
    /// A result being said is not heard to its end: stopping the speech finishes its sentences too.
    mutating func beginClosing() {
        draining = true
        saying = nil
        arrivals.removeAll()
    }

    /// The microphone's last words are in. With `sending` what you said is your turn, as after a pause; without it the
    /// words are left for `takeUnsentText`. Words over the speech that nothing had
    /// settled yet go to the reply under way: they are too unsure to stop it, which would leave it unfinished.
    mutating func endTurn(at: TimeInterval, sending: Bool) -> [VoiceAction] {
        guard state != .idle, state != .ended else { return [] }
        out = []
        if !heard.visible, doubt != nil || !heard.isEmpty {
            if doubt != nil, Self.isStopWord(heard.live) {
                itWasStop(at: at)
            } else if heard.interrupting, Self.isStopWord(heard.live) {
                stop(at: at)
            } else if isTakenForNoise {
                goOn(at: at)
                heard = Heard()
            } else {
                startAdding(at: at)
            }
        }
        if sending { submit(at: at) }
        return out
    }

    /// The conversation closes: what was heard of what it was saying. Read before the output is stopped.
    mutating func takeCutAtEnd(position: SpeechPosition?) -> [HeardReply] {
        guard state != .ended else { return [] }
        return spoken.cut(why: .end, position: position, running: replyOpen && reply.running ? reply.id : nil)
    }

    /// Before your next turn: what was heard of the replies whose sound broke off (`lost`, SpeechPosition) though nobody
    /// talked over them.
    mutating func takeLost(_ lost: Set<Int>) -> [HeardReply] { spoken.lost(lost) }

    /// What the microphone heard over the speech since the last call.
    mutating func takeSoundRows() -> [VoiceSoundRow] {
        defer { soundRows = [] }
        return soundRows
    }

    private mutating func log(_ kind: VoiceSoundRow.Kind, _ text: String, _ match: SpokenTimeline.Match, at: TimeInterval,
                              held: TimeInterval? = nil, confidence: Double? = nil, bySound: Bool = false) {
        guard !timeline.isEmpty || doubt != nil else { return }
        let sound = heardNoise
        soundRows.append(VoiceSoundRow(kind: kind, state: state.rawValue, heard: String(text.suffix(300)),
                                       playing: String(timeline.lastText.prefix(300)), words: match.words,
                                       matched: match.matched, lag_s: match.lag, held_s: held,
                                       confidence: confidence, sound: sound?.name, sound_sure: sound?.noise,
                                       decided: held == nil ? nil : bySound ? "sound" : "words", at_s: at))
    }

    // MARK: - Inputs

    private mutating func step(_ input: VoiceInput, endpointing: Bool, hasPhotos: Bool, answeringPhoto: Bool) {
        switch input {
        case .start, .end, .announceVoiceSubstitution:
            break
        case .transcript(let event):
            lastAt = event.at
            hear(event)
        case .captureFailed:
            break
        case .captureReset, .captureUnavailable:
            if case .captureUnavailable = input {
                muted = true
                if adding {
                    timeline.hold(false, at: lastAt)
                    out.append(.holdSpeaking(false))
                }
            }
            if doubt != nil {                             // no more of it will be heard: a word is yours, a noise is not
                if Self.isStopWord(heard.live) { itWasStop(at: lastAt) }
                else if isTakenForNoise { goOn(at: lastAt) }
                else { itWasYou(at: lastAt) }
            }
            if heard.visible && !heard.volatile.isEmpty { promoteVolatile() }
            forgetPromoted()
            voicedUntil = nil
            if muted, photoTakenAt != nil, answeringPhoto {        // no more words will come for the photo
                submit(at: lastAt, allowEmpty: true, answeringPhoto: true)
            }
        case .notice(let line):
            out.append(.showStatus(line))
            speak([line], status: true)
            if state == .listening { setState(.speaking) }
        case .voiced(let until):
            if doubt != nil { doubt?.voiced(until: until) }
            else if state != .speaking { voicedUntil = until } // while it speaks, its own voice may be what was heard
        case .sound(let sound):
            sounds.append(sound)
            sounds.removeAll { $0.during.upperBound < sound.during.upperBound - HeardSound.keptS }
        case .tick(let at):
            lastAt = at
            if doubt != nil { settleDoubt(at: at) }
            else if endpointing && !muted {
                if photoTakenAt != nil, answeringPhoto { photoTurnIfDue(at: at) } else { endTurnIfDue(at: at) }
            }
            speakWhatRests(at: at)
            syncWorking(at: at)
            fillIfQuiet(at: at)
            speakArrivals(at: at)
            closeAfterGoodbye(at: at)
            hangUpIfSilent(at: at)
        case .sendAnswered(let said, _):
            if !said.isEmpty { out.append(.showStatus(said)) }
        case .sendFailed(let message, let at):
            fail(message, at: at)
        case .additionFailed(let message, _):
            out.append(.showStatus(message))
            // Said aloud: in the car nothing else tells, and the reply goes on as if it had been heard.
            speak([language == .en ? "I could not add that." : "Non sono riuscito ad aggiungerlo."], status: true)
            if state == .listening { setState(.speaking) }
        case .stream(let event, let at):
            stream(event, at: at)
        case .streamClosed(let message, let at):
            if let message {
                fail(message, at: at)
            } else if replyOpen {
                // Nothing of this turn's reply came on it: the stream showed a reply you stopped (its stop still
                // under way when your next turn was sent, which the server then answers next), or the reply had not
                // begun. That turn's reply is still to come: follow the next one, a few times at most.
                if !seenSinceSend && emptyCloses < Self.maxEmptyCloses {
                    emptyCloses += 1
                    out.append(.followNext)
                    return
                }
                finishReply(at: at, failure: nil, flush: true)
            }
        case .speechStarted(let id, let at):
            guard let text = queued[id] else { return }
            lastSpoken = text
            speechEndedAt = nil
            speakingID = id
            timeline.started(id, text: text, at: at)
            spoken.started(id)
            if saying?.utterances.contains(id) == true { saying?.begun = true }
            guard !statusIds.contains(id) else { return }
            if state == .thinking { setState(.speaking) }
            if let from = latencyFrom, id >= from, let sentAt {
                latencyFrom = nil
                out.append(.latency(at - sentAt))
                if let lastWordAt { out.append(.waited(turnEnd: sentAt - lastWordAt, total: at - lastWordAt)) }
            }
        case .speechFinished(let id, let at):
            guard queued.removeValue(forKey: id) != nil else { return }
            statusIds.remove(id)
            timeline.finished(id, at: at)
            spoken.finished(id)
            if let result = saying, result.utterances.upperBound == id {
                saying = nil
                out.append(.resultSaid(id: result.id, utterances: result.utterances))
            }
            if speakingID == id {
                speakingID = nil
                speechEndedAt = at
            }
            if draining { return }
            if queued.isEmpty {
                // Nothing left to go on with: a noise is dropped, a word may be the start of your turn.
                if isTakenForNoise { goOn(at: at) } else { endDoubt(at: at) }
                promotePastSpeech()
            }
            settle()
        case .mute(let on, let at):
            guard on != muted else { return }
            muted = on
            if on {
                if state == .listening && !heard.isEmpty && !heard.visible {
                    becomeVisible()
                    show(heard.live)
                }
                if heard.visible && !heard.isEmpty {
                    if autoSend { submit(at: at) }
                    else if !heard.volatile.isEmpty { promoteVolatile() }
                } else {
                    if doubt != nil {
                        if Self.isStopWord(heard.live) { itWasStop(at: at) } else { goOn(at: at) }
                    }
                    abandonTurn(at: at)
                }
                forgetPromoted()       // this capture has ended, so there is no late final to match
                if photoTakenAt != nil, answeringPhoto { submit(at: at, allowEmpty: true, answeringPhoto: true) }
            }
        case .submit(let at):
            submit(at: at, allowEmpty: hasPhotos, answeringPhoto: answeringPhoto)
        case .photoTaken(let at):
            guard answeringPhoto else { return }               // gone already, with the words a mute ended
            // While it speaks, the microphone does not tell your voice from its own: your words may be on their way.
            let voiced = state == .speaking || voicedUntil.map { at - $0 < Self.wordsLateS } ?? false
            if !muted, doubt != nil || !heard.isEmpty || voiced { photoTakenAt = at }
            else { submit(at: at, allowEmpty: true, answeringPhoto: true) }
        case .add(let at):
            guard !muted, !heard.visible, state == .thinking || state == .speaking else { return }
            heard = Heard()                // what was heard of it so far was its own voice, or a noise
            heard.interrupting = true
            heard.lastSpeechAt = at
            startAdding(at: at)
        case .autoSend(let on, _):
            autoSend = on              // the next tick ends a turn already paused long enough
        case .replyExpected(let at):
            lastAt = max(lastAt, at)
            expected.append(at + Self.replyHoldS)
            dropUnseen = false                   // what is dropped is the reply you stopped, not this one
            closing = false
        case .cardSending(let on, let at):
            sendingUntil = on ? at + Self.cardHoldS : nil
            silentSince = nil                    // you just did something: the silence is counted again
            closing = false
            if on { goodbye = false }            // not once it is over: a goodbye said meanwhile stands
        case .withdrawn(let ids):
            arrived.subtract(arrivals.map(\.id).filter(ids.contains))
            arrivals.removeAll { ids.contains($0.id) }
        case .arrived(let id, let text, _):
            arrive(id, text)
        case .idleLimit(let limit, _):
            guard limit != idleS else { return }
            closing = false                      // choosing it is a sign of life
            idleS = limit
            silentSince = nil
        case .replyStopped(let id, let at):
            doneReplies.insert(id)
            arrivals.removeAll { $0.id == id }
            if id != reply.id { dropUnseen = false }     // the one to drop has its name now: not the next to begin
            if reply.id == id, reply.running {
                reply.dropped = true
                syncWorking(at: at)
            }
        }
    }

    // MARK: - Your turn

    /// What has been heard of the turn you are saying now.
    private struct Heard {
        var finals: [String] = []
        var volatile = ""
        /// Where the audio of `volatile` ends.
        var volatileUntil: TimeInterval?
        /// The audio range of the last result, volatile or final.
        var audio: ClosedRange<TimeInterval>?
        var until: TimeInterval? { audio?.upperBound }
        /// Where its last words are in it, for what the sound was then: a result can cover seconds before them.
        var said: ClosedRange<TimeInterval>?
        /// Some of the last result was its own voice: speech in the sound may be that.
        var withOwnVoice = false
        /// When its words last changed.
        var lastSpeechAt: TimeInterval = 0
        /// Started while the instance thought or spoke.
        var interrupting = false
        /// Shown, with the state `userTalking`: a turn from listening, or a barge-in.
        var visible = false

        /// Each of `finals` with the audio it was heard in (nil: the source does not say).
        var pieces: [SaidTurn.Piece] = []

        /// The words of `finals` and of `volatile` that are not the ones being played when they were heard.
        var finalOthers: [String] = []
        var volatileOthers: [String] = []
        /// How sure the transcriber was of its surest word; nil until a final result says.
        var confidence: Double?
        /// A hum before its first word was left out, and is again in each later result for it.
        var hummed = false

        var isEmpty: Bool { finals.isEmpty && volatile.isEmpty }
        var live: String { (volatile.isEmpty ? finals : finals + [volatile]).joined(separator: " ") }
        var finalText: String { finals.joined(separator: " ") }
    }

    private mutating func hear(_ result: TranscriptEvent) {
        var event = result                     // its words follow `text`: the first ones left out here are left out there
        guard !muted, state != .ended else { return }
        var text = event.text.trimmingCharacters(in: .whitespacesAndNewlines)
        var moreAdded = false                  // the rest of words already added to the reply
        var dismissed = false                  // the same sound was taken for a noise before
        let before = (word: promoted, said: dismissedSaid)
        if let promoted {
            // Later results for the audio of a turn already sent (or of its first part): only words said since are
            // new. Heard whole, the turn would go twice (M2 end-to-end: "…by the" then "…by the door?").
            let words = Self.normalized(text)
            // Without times, the word dismissed by its sound is known by itself: it may still prove to be one.
            let sameAudio = promotedUntil.flatMap { until in event.audio.map { $0.lowerBound < until } }
                ?? (dismissedBySound && (words + " ").hasPrefix(promoted + " ") ? true : nil)
            if sameAudio == true {
                moreAdded = promotedAdded
                dismissed = promotedDismissed
                let since = sentBefore.map { Self.after($0, in: text) } ?? text
                // The transcriber may have corrected a word in it ("alle nove", then "alle 9"): not new either. A
                // final says when each word was said; a volatile is compared with the words already sent.
                text = promotedDismissed
                    // Dismissed by its sound though it was written as a word: with another word after it, both are yours.
                    ? dismissedBySound && Self.wordCount(since) > Self.wordCount(promoted) && !Self.isOnlyNoise(since)
                        ? since : Self.afterNoise(promoted, in: since, final: event.isFinal)
                    : event.words.isEmpty ? Self.after(promoted, in: text)
                    : event.words.filter { $0.said.lowerBound >= promotedUntil ?? 0 }.map(\.text).joined()
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                if promotedDismissed { event.keepLast(Self.wordCount(text)) }
                if event.isFinal { forgetPromoted() }
                if text.isEmpty && heard.isEmpty { return }
            } else if sameAudio == nil, words.isEmpty || words == promoted {
                if event.isFinal { forgetPromoted() }
                return
            } else {
                let added = promotedAdded
                forgetPromoted()
                if sameAudio == nil, words.hasPrefix(promoted + " ") {
                    moreAdded = added
                    text = Self.dropping(promoted.split(separator: " ").count, wordsOf: text)
                }
            }
        }
        // "Ehm, basta": the hum is no part of what you say over it, so "basta" is a command and "ehm" is not sent.
        if heard.hummed && heard.finals.isEmpty || !heard.visible && (state == .thinking || state == .speaking) {
            let words = Self.normalized(text).split(separator: " ").map(String.init)
            let hums = words.prefix(while: Self.isHum).count
            if hums < words.count {
                if doubt != nil, !heard.finals.isEmpty, Self.isOnlyNoise(heard.live) { heard = Heard() }
                if hums > 0 {
                    text = Self.dropping(hums, wordsOf: text)
                    event.keepLast(words.count - hums)
                    heard.hummed = true
                }
            }
        }
        // A full stop alone (a click came as one): no word, and nothing that could become one.
        if heard.isEmpty, Self.normalized(text).isEmpty { return }
        // Its own voice, whenever the transcriber tells. Once you are talking its speech is cut or held, and a result
        // that is all its own is still taken for yours: your words are never lost.
        let match = timeline.match(event, text: text)
        if !heard.visible, match.isEcho {
            heard.volatile = ""
            heard.volatileOthers = []
            if doubt != nil, heard.isEmpty { goOn(at: event.at) }        // its own voice after all
            if loggedEcho != nextId {                 // once for what was queued then: a leak repeats at every result
                loggedEcho = nextId
                log(.echo, text, match, at: event.at)
            }
            return
        }
        // Its words and then yours, in one result: yours alone count, for a command as for the turn.
        // One word of its own is left out only where it would make a command of yours, or hide one: you may be repeating it.
        if match.leading > 0, match.leading < match.words {
            let yours = Self.dropping(match.leading, wordsOf: text, wholeOnly: true)
            let first = String(text.prefix { !$0.isWhitespace })
            if match.leading >= 2 || match.leadsForSure
                && (Self.isStopWord(yours) || Self.isStopWord(first) || Self.addsToReply(first) == true) { text = yours }
        }
        // A final result for a short echo can arrive after the speech has finished.
        // Not one sure of a word that was taken for a cough while it spoke, and that it did not say itself.
        // Without the time of each word, only a result that ends with the cough: later it may have said the word.
        let provedWord = dismissed && event.isFinal && event.confidence ?? 0 >= Self.surelyHeard && !match.others.isEmpty
            && (!event.words.isEmpty || event.audio?.upperBound ?? .infinity <= (before.said?.upperBound ?? 0) + HeardSound.margin)
        // After a goodbye a word that it did not say keeps the conversation open: dropped, it would close on you.
        // So does one still written down while End closes it over the speech: `endTurn` tells a noise from a word.
        let mayBeLast = (goodbye || draining && state != .listening) && !match.others.isEmpty && !Self.isOnlyNoise(text)
        if !heard.visible, !provedWord, !mayBeLast, queued.isEmpty, let speechEndedAt, let audio = event.audio,
           Self.wordCount(text) < tuning.bargeWords, !isPastSpeech(text, audio: audio, endedAt: speechEndedAt) { return }
        let wasEmpty = heard.isEmpty
        heard.audio = event.audio
        heard.said = event.words.first.map { min($0.said.lowerBound, event.words.last!.said.upperBound)...event.words.last!.said.upperBound }
            ?? event.audio.map { max($0.lowerBound, $0.upperBound - Self.lastWordS)...$0.upperBound }
        if dismissed, heard.said == nil, let said = before.said, Self.normalized(text) == before.word,
           !sounds.contains(where: { $0.during.lowerBound >= said.upperBound && $0.speech >= HeardSound.talking }) {
            heard.said = said                       // nobody spoke since: it is the cough again, not the word said after it
        }
        heard.withOwnVoice = match.matched > 0
        // The transcriber adds a full stop, and confirms its words as final, seconds after you stopped (Italian,
        // 2026-12-10: the final came 2.8 to 4.7 s after the last word): only new words say you are still talking.
        let newWords = Self.normalized(text) != Self.normalized(heard.volatile)
        heard.volatileOthers = event.isFinal ? [] : match.strangers
        if event.isFinal {
            heard.volatile = ""
            if let sure = event.confidence { heard.confidence = max(heard.confidence ?? 0, sure) }
            if !text.isEmpty {
                heard.finals.append(text)
                heard.finalOthers += event.confidence ?? 0 >= Self.surelyHeard ? match.others : match.strangers
                heard.pieces.append(SaidTurn.Piece(text: text, audio: event.audio))
                // The last word's own time when known: a correction ("nove", now "9") is no sign of you talking.
                let saidUntil = event.words.last.map { $0.said.upperBound + Self.volatileEveryS } ?? event.at
                if newWords { heard.lastSpeechAt = min(event.at, saidUntil) }
            }
        } else if text != heard.volatile {
            heard.volatile = text
            heard.volatileUntil = event.audio?.upperBound
            if !text.isEmpty && newWords { heard.lastSpeechAt = event.at }
        }
        if wasEmpty && !heard.isEmpty && !heard.visible {
            heard.interrupting = state == .thinking || state == .speaking
        }
        // Checked before barge-in, so "Stop it." (two words) stops at once instead of first showing you talking.
        if !draining && event.isFinal && heard.interrupting && Self.isStopWord(heard.finalText) {
            log(.stop, heard.live, match, at: event.at)
            stop(at: event.at)
            return
        }
        if !heard.visible && !heard.isEmpty {
            if state == .listening {
                if dismissed, soundsLikeNoise() || event.isFinal && isHardlyHeard {     // the reply ended meanwhile: still no turn of yours
                    heard = Heard()
                    return
                }
                becomeVisible()
            } else if !draining, state == .thinking || state == .speaking {
                switch moreAdded ? true : Self.addsToReply(heard.live) {
                case true?:
                    log(.add, heard.live, match, at: event.at)
                    startAdding(at: event.at)
                case nil where !event.isFinal:         // one word that may become "aggiungi": the next result says
                    if !silent { startDoubt(match, at: event.at) }
                default:
                    if silent && !event.isFinal ? saysAWord : saysItIsYou(match, final: event.isFinal) {
                        log(.barge, heard.live, match, at: event.at)
                        bargeIn(at: event.at)
                    } else if dismissed, event.isFinal, doubt == nil {
                        heard = Heard()                      // it went on after this already: not held for it twice
                    } else {
                        startDoubt(match, at: event.at)
                    }
                }
            }
        }
        if heard.visible { show(heard.live) }
    }

    private mutating func becomeVisible() {
        heard.visible = true
        goodbye = false                        // you go on: it is not over
        setState(.userTalking)
        if working && !ducked {
            ducked = true
            out.append(.duckWorkingSound(true))
        }
    }

    /// Your words go to the reply under way: its speech waits for you.
    private mutating func startAdding(at: TimeInterval) {
        adding = true
        if doubt == nil {
            timeline.hold(true, at: at)
            out.append(.holdSpeaking(true))
        }
        doubt = nil                            // held already, for what turned out to be this
        becomeVisible()
    }

    private mutating func endAdding(at: TimeInterval) {
        guard adding else { return }
        adding = false
        timeline.hold(false, at: at)
        out.append(.holdSpeaking(false))
    }

    /// You are talking over the reply, not adding to it: what it says meanwhile is dropped.
    private var talkingOver: Bool { state == .userTalking && !adding }

    /// You talk, or may be: something was heard whose words are still to come. What you did not ask for waits for it.
    private func mayBeTalking(at: TimeInterval) -> Bool {
        talkingOver || !heard.isEmpty || doubt != nil || photoTakenAt != nil
            || !muted && voicedUntil.map { at - $0 < Self.wordsLateS } ?? false
    }

    /// What nobody asked for aloud does not begin to speak then: the whole answer is said after.
    private func holdsBack(at: TimeInterval) -> Bool { reply.outside && !reply.stepSpoke && mayBeTalking(at: at) }

    /// Nothing is spoken or about to be: nothing heard is its own voice, so any word talks over it. A noise does not: the
    /// reply is still being thought of or written, and what comes of it meanwhile waits until the noise is over.
    private var silent: Bool { state == .thinking && queued.isEmpty }

    // MARK: - You, or a noise

    /// The speech is held for something heard over it, until it is known whether that was you.
    private struct Doubt {
        var heldAt: TimeInterval
        /// The last voice picked up once the held speech had died away: you may be going on.
        var voicedUntil: TimeInterval?
        var match: SpokenTimeline.Match

        mutating func voiced(until: TimeInterval) {
            if until > heldAt + VoiceTurn.tailS { voicedUntil = until }
        }
    }

    /// The held speech still sounds this long (the way out, the room): a voice after it is not its own.
    static let tailS: TimeInterval = 0.25
    /// What was no word is over after this much quiet, and the speech goes on.
    static let noiseQuietS: TimeInterval = 0.6
    /// The same without words, where the microphone goes on picking up sound (a noisy place).
    static let noiseLongestS: TimeInterval = 3
    /// A word waits this long for its final result (in Italian it comes 2.5 to 4.2 s after it), then it is yours.
    static let finalWaitS: TimeInterval = 4.5
    /// Below this the transcriber hardly heard a word: noises made with a voice came at 0.28 to 0.86 and short words at 0.50
    /// to 0.99 (synthetic voices, 2026-12-28), so it settles only what is plainly bad.
    static let hardlyHeard = 0.45
    /// From here a word is a word also where it is a piece of the one being played ("ma" over "macchina").
    static let surelyHeard = 0.9

    /// The sound of a cough alone is over after this much quiet: nothing more of it is to come.
    static let bodyQuietS: TimeInterval = 0.3

    /// The cough, sneeze or laugh in what was heard last; nil when the sound was none, or cannot tell.
    private var heardNoise: HeardSound? { heard.said.flatMap { HeardSound.noise(in: sounds, during: $0) } }

    /// The last word of a result that does not say when each was said is in this much of its end.
    static let lastWordS: TimeInterval = 1.5

    /// One word, not one people interrupt with, where the sound was a cough or the like: half a word made of a cough is
    /// written down so. A final result that is sure of the word says it was one.
    private func soundsLikeNoise(atLeast sure: Double = HeardSound.likely) -> Bool {
        let words = Self.normalized(heard.live).split(separator: " ").map(String.init)
        guard words.count <= 1, !words.contains(where: Self.interrupting.contains),
              !heard.volatile.isEmpty || heard.confidence ?? 1 < Self.surelyHeard, let noise = heardNoise else { return false }
        return noise.noise >= sure
    }

    /// The transcriber's final result hardly heard its one word, and the sound was not speech either: "Piove", said clearly,
    /// came at 0.38.
    private var isHardlyHeard: Bool {
        heard.volatile.isEmpty && likelyYours.count < tuning.bargeWords && !likelyYours.contains(where: Self.interrupting.contains)
            && heard.confidence.map { $0 < Self.hardlyHeard } == true
            && (heard.withOwnVoice || heard.said.map { HeardSound.isSpeech(in: sounds, during: $0) } != true)
    }

    /// As things stand, what the speech is held for is no word of yours: none was written down, or one that its final
    /// result or its sound say is none.
    private var isTakenForNoise: Bool {
        likelyYours.isEmpty || isHardlyHeard || soundsLikeNoise(atLeast: heard.volatile.isEmpty ? HeardSound.likely : HeardSound.certain)
    }

    /// While it is silent: a word, and no cough written down as one.
    private var saysAWord: Bool { !Self.isOnlyNoise(heard.live) && !soundsLikeNoise() }

    private mutating func startDoubt(_ match: SpokenTimeline.Match, at: TimeInterval) {
        if doubt == nil {
            doubt = Doubt(heldAt: at, match: match)
            timeline.hold(true, at: at)
            out.append(.holdSpeaking(true))
        }
        doubt?.match = match
    }

    /// The hold ends; what was heard is left as it is.
    private mutating func endDoubt(at: TimeInterval) {
        guard doubt != nil else { return }
        doubt = nil
        timeline.hold(false, at: at)
        out.append(.holdSpeaking(false))
    }

    /// It was not you: the speech goes on from where it was held, and what was heard is forgotten, also when the
    /// transcriber says it again.
    private mutating func goOn(at: TimeInterval, bySound: Bool = false) {
        guard let was = doubt else { return }
        log(.resume, heard.live, was.match, at: at, held: at - was.heldAt, confidence: heard.confidence, bySound: bySound)
        if !heard.volatile.isEmpty {
            let sent = promotedDismissed ? sentBefore : promoted, said = heard.said
            forgetPromoted()
            promoteVolatile()
            promotedDismissed = true
            dismissedBySound = !Self.isOnlyNoise(heard.finalText)
            dismissedSaid = said
            sentBefore = sent
        }
        heard = Heard()
        endDoubt(at: at)
    }

    /// It was you, talking over it.
    private mutating func itWasYou(at: TimeInterval) {
        guard let was = doubt else { return }
        log(.barge, heard.live, was.match, at: at, held: at - was.heldAt, confidence: heard.confidence)
        bargeIn(at: at)
        show(heard.live)
    }

    /// It was "stop", said alone.
    private mutating func itWasStop(at: TimeInterval) {
        guard let was = doubt else { return }
        log(.stop, heard.live, was.match, at: at, held: at - was.heldAt)
        if !heard.volatile.isEmpty { promoteVolatile() }       // its final result is not a turn
        heard = Heard()
        stop(at: at)
    }

    /// The words of `heard` that may be yours: words, not being played then, nor a piece of one that was. Of 7
    /// interruptions by its own voice in the record (2026-12-24 to 28) 7 had a played word in them; of 14 of his, 1 had.
    private var likelyYours: [String] {
        (heard.finalOthers + heard.volatileOthers)
            .filter { !Self.isNoise($0) }
    }

    /// Whether what was heard over the speech is surely you: enough words, or one that people interrupt with. A lone word
    /// the speech itself says waits for the final result, which tells when it was said; so does "stop", said alone or not.
    private func saysItIsYou(_ match: SpokenTimeline.Match, final: Bool) -> Bool {
        let words = likelyYours
        if final, soundsLikeNoise() || isHardlyHeard { return false }
        if words.count >= tuning.bargeWords || final && !words.isEmpty { return true }
        guard let word = words.first(where: Self.interrupting.contains), !Self.isStopWord(heard.live) else { return false }
        return !match.doubtful.contains(word)
    }

    /// The clock moved on while the speech is held.
    private mutating func settleDoubt(at: TimeInterval) {
        guard let was = doubt else { return }
        let sinceWords = at - heard.lastSpeechAt
        let quiet = min(sinceWords, at - (was.voicedUntil ?? was.heldAt))
        let over = quiet >= Self.noiseQuietS || at - was.heldAt >= Self.noiseLongestS       // however the noise changes
        let noise = heardNoise
        // A cough and nothing more: the quiet counts from the end of the sound, not from the late word for it.
        let coughOver = noise.map { at - max($0.during.upperBound, was.voicedUntil ?? was.heldAt) >= Self.bodyQuietS } ?? false
        if heard.isEmpty {
            if over { goOn(at: at) }
        } else if Self.isStopWord(heard.live) {
            if over { itWasStop(at: at) }
        } else if isTakenForNoise {              // of a word still volatile, the final result can say it was one
            let finished = likelyYours.isEmpty || heard.volatile.isEmpty
            if over || finished && coughOver { goOn(at: at, bySound: !over || !likelyYours.isEmpty && !isHardlyHeard) }
        } else if heard.volatile.isEmpty {       // its sound no longer says it was a cough: a word it is
            itWasYou(at: at)
        } else if at - was.heldAt >= Self.finalWaitS {
            itWasYou(at: at)
        }
    }

    /// You talk over the instance: its speech stops at once, and so does the reply (nothing of it is spoken any
    /// more). What you are saying becomes your next turn, answered by a new reply.
    private mutating func bargeIn(at: TimeInterval) {
        cutSpeech(.speech, at: at)
        endDoubt(at: at)
        queued.removeAll()
        statusIds.removeAll()
        stopServerReply()
        latencyFrom = nil
        resetChunker()
        syncWorking(at: at)
        becomeVisible()
    }

    private mutating func cutSpeech(_ why: HeardReply.Why, at: TimeInterval) {
        cutFor = why
        cutRunning = replyOpen && reply.running ? reply.id : nil
        timeline.cut(at: at)
        if let result = saying {
            saying = nil
            // You heard it begin and chose to talk. Not begun, it waits for the next silence.
            if result.begun {
                out.append(.resultSaid(id: result.id, utterances: result.utterances))
            } else {
                arrivals.insert((result.id, result.text), at: 0)
            }
        }
        out.append(.stopSpeaking)
    }

    /// Ask the server to stop the reply you talk over, or the one that may be starting to answer what you added.
    private mutating func stopServerReply() {
        if replyOpen {
            if reply.running { reply.dropped = true }
            if !seenSinceSend { dropUnseen = true }
        }
        if replyOpen || additionOpen { out.append(.stopReply) }
        replyOpen = false
        additionOpen = false
    }

    /// Send: what you said so far is your turn now. Said while it thinks or speaks, it talks over it, whatever its
    /// length.
    private mutating func submit(at: TimeInterval, allowEmpty: Bool = false, answeringPhoto: Bool = false) {
        if doubt != nil {
            if !answeringPhoto, Self.isStopWord(heard.live) { itWasStop(at: at); return }
            if isTakenForNoise { goOn(at: at) }                // a cough is not sent
        }
        guard !heard.isEmpty || allowEmpty else { return }
        if !heard.visible {
            if state == .thinking || state == .speaking { bargeIn(at: at) } else { becomeVisible() }
        }
        if !heard.volatile.isEmpty { promoteVolatile() }
        if !answeringPhoto, heard.interrupting, Self.isStopWord(heard.finalText) {
            stop(at: at)
            return
        }
        sendTurn(at: at, allowEmpty: allowEmpty)
    }

    /// The transcriber's volatile results come about once a second: a pause of `endpointS` shows as up to this much
    /// longer between two of them.
    static let volatileEveryS: TimeInterval = 1

    /// How long after your voice its words may still come.
    static let wordsLateS = volatileEveryS + settleS

    /// What a sentence left hanging ("e", "per", "ehm") adds to the wait: you are looking for the next word.
    static let hangingS: TimeInterval = 1
    /// Words that came this recently may still be followed by others of the same breath.
    public static let settleS: TimeInterval = 0.3

    /// When your last word ended, as the microphone heard it; nil where that has nothing to do with the words heard.
    private var wordEnd: TimeInterval? {
        guard let voicedUntil, voicedUntil >= heard.lastSpeechAt - Self.volatileEveryS - Self.settleS else { return nil }
        return voicedUntil
    }

    /// You have been silent since then, and the transcriber has written down all you said before: no word came just
    /// now, and its last result covers the last of your voice. Then the silence counts from your last word,
    /// with no allowance for the next result. A noise the transcriber has no words for, or one that never stops,
    /// fails this, and the words alone decide.
    private func quiet(for pause: TimeInterval, at: TimeInterval) -> Bool {
        guard let wordEnd, let until = heard.until, until >= wordEnd - Self.settleS else { return false }
        // Should the microphone have lost your voice before you stopped, the words still get most of the wait.
        return at - wordEnd >= pause && at - heard.lastSpeechAt >= max(Self.settleS, pause - Self.volatileEveryS)
    }

    /// The end-of-turn rule (with `autoSend`): `endpointS` of silence after your last word, as the microphone hears it
    /// (`quiet`). Where that cannot be told: `endpointS` without new words once the transcriber's last result is
    /// final; while it is volatile, `volatileEveryS` more, and then it counts as final. Waiting for the final itself
    /// and then `endpointS` made every Italian turn go 4.5 to 6 s after its last word (2026-12-10). Either way a
    /// sentence that cannot end where it stopped gets `hangingS` more.
    private mutating func endTurnIfDue(at: TimeInterval) {
        guard !heard.isEmpty || heard.visible else { return }
        if heard.isEmpty {
            // Shown, then taken back by the transcriber, and nothing more said.
            if at - heard.lastSpeechAt >= tuning.endpointS * 3 { abandonTurn(at: at) }
            return
        }
        // Send sends a turn; a noise or echo heard while it replied is still dropped at its pause (Codex review:
        // kept, "okay" and a later "right" made two words and stopped the reply).
        guard autoSend || !heard.visible, hasPaused(at: at) else { return }
        if !heard.volatile.isEmpty {
            promoteVolatile()
            if heard.interrupting && Self.isStopWord(heard.finalText) {
                stop(at: at)
                return
            }
        }
        sendTurn(at: at)
    }

    private func hasPaused(at: TimeInterval) -> Bool {
        let pause = tuning.endpointS + (SmartPause.hangs(heard.live, language: language) ? Self.hangingS : 0)
        return quiet(for: pause, at: at)
            || at - heard.lastSpeechAt >= pause + (heard.volatile.isEmpty ? 0 : Self.volatileEveryS)
    }

    /// The photo it asked for, taken while you were speaking: it goes at the end of what you are saying, with
    /// `autoSend` off too. A voice with no word yet gets the time the transcriber needs; a noise that goes on does not
    /// hold the photo.
    private mutating func photoTurnIfDue(at: TimeInterval) {
        guard let taken = photoTakenAt else { return }
        if heard.isEmpty {
            guard at - min(max(voicedUntil ?? taken, taken), taken + Self.wordsLateS) >= Self.wordsLateS else { return }
        } else {
            guard hasPaused(at: at) else { return }
            if !heard.volatile.isEmpty { promoteVolatile() }
            if heard.interrupting && Self.isStopWord(heard.finalText) {
                stop(at: at)                               // the photo goes by itself after it
                return
            }
            if !heard.visible { heard = Heard() }          // a noise or echo while it replied: not sent
        }
        submit(at: at, allowEmpty: true, answeringPhoto: true)
    }

    /// The volatile result counts as final.
    private mutating func promoteVolatile() {
        if promotedDismissed {                                 // that was no part of a turn
            promoted = sentBefore
            promotedDismissed = false
            dismissedBySound = false
            dismissedSaid = nil
            sentBefore = nil
        }
        promoted = [promoted, Self.normalized(heard.volatile)].compactMap { $0 }.joined(separator: " ")
        promotedUntil = heard.volatileUntil
        heard.finals.append(heard.volatile)
        heard.finalOthers += heard.volatileOthers
        heard.volatileOthers = []
        heard.pieces.append(SaidTurn.Piece(text: heard.volatile, audio: heard.audio))
        heard.volatile = ""
    }

    private mutating func forgetPromoted() {
        promoted = nil
        promotedUntil = nil
        promotedAdded = false
        promotedDismissed = false
        dismissedBySound = false
        dismissedSaid = nil
        sentBefore = nil
    }

    /// What was heard is your turn: sent, unless it was only a noise or echo while it replied.
    private mutating func sendTurn(at: TimeInterval, allowEmpty: Bool = false) {
        let text = heard.finalText.trimmingCharacters(in: .whitespacesAndNewlines)
        let visible = heard.visible
        lastWordAt = wordEnd.map { min($0, at) }
        let saidTurn = SaidTurn(pieces: heard.pieces, endedAt: lastWordAt ?? at, playing: timeline.played(until: at),
                                answeringSpeechEndedAt: heard.interrupting ? nil : speechEndedAt)
        heard = Heard()
        guard visible, !text.isEmpty || allowEmpty else { return }       // a noise or echo while it replied: not sent
        photoTakenAt = nil
        said = saidTurn
        let added = adding
        speechEndedAt = nil
        out.append(added && replyOpen ? .sendAddition(text: text) : .send(text: text))
        show("")
        unduck()
        endAdding(at: at)
        // Still speaking what it had: your words wait their turn at the server, the speech does not.
        setState(added && !queued.isEmpty ? .speaking : .thinking)
        promotedAdded = added && promoted != nil
        if added && replyOpen {                    // the reply under way takes them: nothing of it starts again
            additionOpen = true
            return
        }
        additionOpen = false
        replyOpen = true
        seenSinceSend = false
        dropUnseen = false
        emptyCloses = 0
        sentAt = at
        latencyFrom = nextId
        textSinceSend = false
        quietSince = at
        lastFillerAt = nil
        lastFillerText = nil
    }

    /// Discard an empty turn or words that never became a turn.
    private mutating func abandonTurn(at: TimeInterval) {
        let visible = heard.visible
        heard = Heard()
        guard visible else { return }
        show("")
        unduck()
        let added = adding
        endAdding(at: at)
        setState(added && !queued.isEmpty ? .speaking : replyOpen ? .thinking : .listening)
    }

    /// "Stop" said alone while it replied.
    private mutating func stop(at: TimeInterval) {
        goodbye = false
        cutSpeech(.stop, at: at)
        endAdding(at: at)
        endDoubt(at: at)
        queued.removeAll()
        statusIds.removeAll()
        stopServerReply()
        latencyFrom = nil
        heard = Heard()
        syncWorking(at: at)
        unduck()
        show("")
        let pendingAnnouncement = voiceAnnouncement
        voiceAnnouncement = nil
        setState(.listening)
        voiceAnnouncement = pendingAnnouncement
    }

    // MARK: - The reply

    /// The reply being followed, by its stream's `reply` id.
    private struct Reply {
        var id: String?
        var drafts = false
        var stepHasText = false
        var step = 0
        /// The step in progress was cut off by you: its text is not spoken.
        var dropStep = false
        /// Stopped by you, or left after a failure: none of it is spoken.
        var dropped = false
        var ended = false
        /// Nobody asked for it aloud (`.replyExpected`): what begins while you talk is held, not dropped.
        var outside = false
        /// Its text, when the chat had brought it before its stream: said from here if the stream fails before it speaks.
        var given: String?
        /// Something of it, and of the step in progress, was said or is about to be.
        var spoke = false
        var stepSpoke = false
        /// The last step that ended was not spoken, because you were talking.
        var missedStep = false
        var tools = 0
        var tool: String?
        var toolStartedAt: TimeInterval = 0
        var waiting = false
        var graceUntil: TimeInterval?
        var phase = ""
        var detail = ""
        var hasStatus = false

        var running: Bool { id != nil && !ended && !dropped }
    }

    private mutating func stream(_ event: ChatStreamEvent, at: TimeInterval) {
        if event.reply != reply.id {
            guard !doneReplies.contains(event.reply) else { return }
            // Given as a result before its stream came: the result is the one said, whole, in the next silence, and none of
            // the stream is. Unless it is the answer you are waiting for, which the stream says; or that you stopped
            // before it began, which nobody does.
            var given: String?
            if arrived.contains(event.reply) {
                guard !passedOver.contains(event.reply) else { return }
                let awaited = replyOpen && !seenSinceSend
                guard let waiting = arrivals.firstIndex(where: { $0.id == event.reply }),
                      dropUnseen || awaited && !talkingOver else {
                    passedOver.insert(event.reply)
                    if !awaited, !expected.isEmpty { expected.removeFirst() }      // it has begun
                    return
                }
                given = arrivals.remove(at: waiting).text
                arrived.remove(event.reply)          // talked over, it is still to be said
            }
            newReply(event.reply, at: at)
            reply.given = given
        }
        guard reply.running else { return }
        seenSinceSend = true
        switch event.type {
        case .draft:
            let text = event.text ?? ""
            guard !text.isEmpty else { return }
            reply.drafts = true
            textSinceSend = true               // the reply has started, even while its prefix is held
            quietAll()
            syncWorking(at: at)
            if talkingOver || holdsBack(at: at) {
                reply.dropStep = true
                return
            }
            guard !reply.dropStep else { return }
            let body = deliveryPrefix.feed(text)
            guard !body.isEmpty else { return }
            reply.stepHasText = true
            draftAt = at
            speakReply(chunker.feed(body), chunker.sources)
        case .stepEnd:
            reply.waiting = false
            reply.missedStep = talkingOver || reply.dropStep || holdsBack(at: at)
            if reply.missedStep {
                reply.dropStep = false
            } else {
                finishStep()
            }
            resetChunker()
            reply.step += 1
            syncWorking(at: at)
        case .status:
            reply.phase = event.phase ?? ""
            reply.detail = event.detail ?? ""
            reply.hasStatus = true
            reply.waiting = Self.saysWaiting(phase: reply.phase, detail: reply.detail)
            syncWorking(at: at)
        case .toolStart:
            reply.tools += 1
            reply.tool = event.name
            reply.toolStartedAt = at
            reply.waiting = false
            reply.graceUntil = nil
            syncWorking(at: at)
        case .toolEnd:
            reply.tools = max(0, reply.tools - 1)
            if reply.tools == 0 {
                reply.tool = nil
                reply.graceUntil = at + tuning.workingGraceS
                quietSince = max(quietSince, at)
            }
            syncWorking(at: at)
        case .answer:
            quietAll()
            syncWorking(at: at)
            // A stream with no drafts (a typed-only reply) is still spoken, from the answer the chat keeps.
            if reply.outside, reply.drafts ? reply.missedStep : mayBeTalking(at: at) {
                arrive(event.reply, event.aloud ?? event.text ?? "", own: true)
                return
            }
            guard !reply.drafts, !talkingOver else { return }
            var fresh = makeChunker()
            var prefix = SpokenDeliveryPrefix()
            var sentences = fresh.feed(prefix.feed(event.aloud ?? event.text ?? "", final: true)), sources = fresh.sources
            sentences += fresh.finish()
            sources += fresh.sources
            if sentences.contains(where: { !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }) {
                textSinceSend = true
            }
            speakReply(sentences, sources)
        case .end:
            // Not when you are saying something, or added something this reply may not have read.
            // One you did not ask for aloud does not take back the goodbye said before it.
            goodbye = event.closesTalk == true && event.failure == nil && state != .userTalking && !reply.dropStep
                && !additionOpen || goodbye && reply.outside
            finishReply(at: at, failure: event.failure, flush: event.failure == nil)
        }
    }

    /// A new `reply` id: the per-reply state starts again.
    private mutating func newReply(_ id: String, at: TimeInterval) {
        if let old = reply.id {
            doneReplies.insert(old)
            additionOpen = false
        }
        reply = Reply(id: id)
        // The next reply to begin after your turn answers you; one a card started is still to come.
        reply.outside = !expected.isEmpty && !dropUnseen && !(replyOpen && !seenSinceSend)
        if reply.outside { expected.removeFirst() }
        if !reply.outside { goodbye = false }
        resetChunker()
        if dropUnseen {
            dropUnseen = false
            reply.dropped = true
            syncWorking(at: at)
            return
        }
        // The silence of a reply you are waiting for runs from your turn's end, not from its first event; only a
        // reply nobody was waiting for starts it now.
        if !replyOpen { quietSince = at }
        replyOpen = true
        textSinceSend = false
        lastFillerText = nil
        if state == .listening { setState(.thinking) }
        syncWorking(at: at)
    }

    /// Answer text started: no tool, no wait, no grace keeps the working sound on.
    private mutating func quietAll() {
        reply.waiting = false
        reply.graceUntil = nil
        reply.tools = 0
        reply.tool = nil
    }

    private mutating func finishReply(at: TimeInterval, failure: String?, flush: Bool) {
        if flush && reply.running && !reply.dropStep && !talkingOver {
            finishStep()
        }
        if failure != "stopped by you" { sayGiven() }
        resetChunker()
        if let id = reply.id {
            reply.ended = true
            doneReplies.insert(id)
        }
        replyOpen = false
        syncWorking(at: at)
        if let failure, failure != "stopped by you" { out.append(.showStatus(failure)) }
        settle()
    }

    /// The reply is over and its stream said nothing of it: the text the chat had brought is said instead.
    private mutating func sayGiven() {
        guard reply.running, !reply.spoke, let id = reply.id, let given = reply.given else { return }
        arrive(id, given, own: true)
    }

    /// There will be no next character to resolve the held prefix.
    private mutating func finishStep() {
        let body = deliveryPrefix.feed("", final: true)
        if !body.isEmpty { speakReply(chunker.feed(body), chunker.sources) }
        speakReply(chunker.finish(), chunker.sources)
    }

    private mutating func resetChunker() {
        chunker = makeChunker()
        deliveryPrefix = SpokenDeliveryPrefix()
        reply.stepHasText = false
        reply.stepSpoke = false
        draftAt = nil
    }

    /// The send or the stream failed: say so, and leave the reply it was following.
    private mutating func fail(_ message: String, at: TimeInterval) {
        out.append(.showStatus(message))
        // With a card's reply still to come, the next to begin may be that one: better one too many than that one lost.
        if replyOpen && !seenSinceSend { dropUnseen = expected.isEmpty }
        sayGiven()
        if reply.running { reply.dropped = true }
        replyOpen = false
        latencyFrom = nil
        syncWorking(at: at)
        settle()
    }

    /// A finished sentence with nothing after it for this long is said: "Guardo il calendario." is followed by a tool
    /// call the model takes seconds to write, and it waited for all of it (2026-12-19: 5 to 8 s from the first text to
    /// the first sound).
    static let restS: TimeInterval = 0.4

    private mutating func speakWhatRests(at: TimeInterval) {
        guard let since = draftAt, at - since >= Self.restS, !holdsBack(at: at) else { return }
        draftAt = nil
        guard reply.running, reply.stepHasText, !reply.dropStep, !talkingOver, chunker.restsOnASentence else { return }
        speakReply(chunker.finish(), chunker.sources)
    }

    /// `own`: the reply being followed, which could not be said while you talked.
    private mutating func arrive(_ id: String, _ text: String, own: Bool = false) {
        guard own || id != reply.id && !doneReplies.contains(id), arrived.insert(id).inserted else { return }
        arrivals.append((id, text))
    }

    /// What arrived is said once nobody talks and no reply is open: one at a time, so you can talk between two. It
    /// was not asked for just now, so it waits for a voice whose words are still to come; not for a noise that goes on.
    private mutating func speakArrivals(at: TimeInterval) {
        guard !arrivals.isEmpty, state == .listening, heard.isEmpty, doubt == nil, photoTakenAt == nil, !replyOpen,
              queued.isEmpty else {
            arrivalsDueAt = nil
            return
        }
        let since = arrivalsDueAt ?? at
        arrivalsDueAt = since
        if !muted, let voicedUntil, at - voicedUntil < Self.wordsLateS, at - since < Self.goodbyeLongestS { return }
        arrivalsDueAt = nil
        let next = arrivals.removeFirst()
        var fresh = makeChunker(), prefix = SpokenDeliveryPrefix()
        var sentences = fresh.feed(prefix.feed(next.text, final: true)), sources = fresh.sources
        sentences += fresh.finish()
        sources += fresh.sources
        let first = nextId
        speakReply(sentences, sources, of: next.id)
        guard nextId > first else { return }               // nothing in it to say: it stays written
        saying = (next.id, next.text, first...(nextId - 1), false)
        latencyFrom = nil                                  // it answers no turn
        setState(.speaking)
    }

    /// After announcing a close for silence, this long to say something before it closes.
    static let hangUpS: TimeInterval = 4

    /// At most this long an answered card keeps Talk open: the server acting on it, then its reply beginning.
    static let cardHoldS: TimeInterval = 300
    static let replyHoldS: TimeInterval = 30

    private mutating func hangUpIfSilent(at: TimeInterval) {
        guard !held(at: at) else { silentSince = nil; return }
        guard idleS > 0 else { silentSince = nil; return }
        guard state == .listening, arrivals.isEmpty, heard.isEmpty, !replyOpen, queued.isEmpty else {
            // What says it is closing is not a sign of life; your words over it are.
            if state != .speaking || replyOpen || !heard.isEmpty { silentSince = nil; closing = false }
            return
        }
        guard let since = silentSince else { silentSince = at; return }
        if closing {
            if at - since >= Self.hangUpS { closing = false; silentSince = nil; out.append(.hangUp) }
        } else if at - since >= idleS {
            closing = true
            silentSince = nil                    // counted again once it has been said
            let minutes = (idleS / 60).formatted(.number.locale(Locale(identifier: language.localeIdentifier)))
            let duration = idleS == 60 ? (language == .en ? "a minute" : "un minuto")
                                       : (language == .en ? "\(minutes) minutes" : "\(minutes) minuti")
            speak([language == .en ? "I have not heard anything for \(duration), so I am closing the conversation."
                                   : "Non sento niente da \(duration), quindi chiudo la conversazione."], status: true)
            setState(.speaking)
        }
    }

    /// After the goodbye was heard, this long to say something more.
    static let goodbyeS: TimeInterval = 1.5
    /// A noise that goes on and brings no word does not keep the microphone open.
    static let goodbyeLongestS: TimeInterval = 8

    /// The conversation closes after this reply: no sound says that it is your turn.
    var isGoodbye: Bool { goodbye }
    /// Something waits for a silence to be said.
    var hasArrivals: Bool { !arrivals.isEmpty }

    private func held(at: TimeInterval) -> Bool {
        (expected + [sendingUntil].compactMap(\.self)).contains { at < $0 }
    }

    private mutating func closeAfterGoodbye(at: TimeInterval) {
        guard goodbye, !held(at: at), arrivals.isEmpty, state == .listening, heard.isEmpty, !replyOpen, queued.isEmpty else {
            goodbyeHeardAt = nil
            return
        }
        guard let since = goodbyeHeardAt else { goodbyeHeardAt = at; return }
        // A voice then may be you: in Italian its words can come seconds after it.
        let voice = voicedUntil.flatMap { $0 > since + Self.tailS ? $0 : nil }
        guard at - since >= Self.goodbyeLongestS
                || at - since >= Self.goodbyeS && voice.map({ at - $0 >= Self.finalWaitS }) ?? true else { return }
        goodbye = false
        goodbyeHeardAt = nil
        out.append(.hangUp)
    }

    mutating func takeUnsentText() -> String {
        guard heard.visible else { return "" }
        if !heard.volatile.isEmpty { promoteVolatile() }
        let text = heard.live
        heard.finals.removeAll()
        return text
    }

    private func isPastSpeech(_ text: String, audio: ClosedRange<TimeInterval>, endedAt: TimeInterval) -> Bool {
        guard audio.upperBound > endedAt else { return false }
        if audio.lowerBound >= endedAt { return true }
        let spoken = Set(Self.normalized(lastSpoken).split(separator: " "))
        return !Set(Self.normalized(text).split(separator: " ")).isSubset(of: spoken)
    }

    private mutating func promotePastSpeech() {
        guard !heard.visible, !heard.isEmpty, let speechEndedAt, let audio = heard.audio else { return }
        guard isPastSpeech(heard.live, audio: audio, endedAt: speechEndedAt) else {
            abandonTurn(at: speechEndedAt)
            return
        }
        if replyOpen { bargeIn(at: audio.upperBound) } else { becomeVisible() }
        show(heard.live)
    }

    /// The reply is over and nothing is left to say: listening.
    private mutating func settle() {
        if queued.isEmpty && !replyOpen && (state == .thinking || state == .speaking) {
            // The reply ended while it was held: a noise is forgotten, a word is the start of your turn.
            let yours = doubt != nil && !isTakenForNoise && speechEndedAt == nil
            if yours { endDoubt(at: lastAt) } else { goOn(at: lastAt) }
            if !heard.visible, let audio = heard.audio, let speechEndedAt,
               !isPastSpeech(heard.live, audio: audio, endedAt: speechEndedAt) {
                abandonTurn(at: speechEndedAt)
            }
            setState(.listening)
            if yours, state == .listening {
                becomeVisible()
                show(heard.live)
            }
        }
    }

    // MARK: - Working sound and fillers

    private mutating func syncWorking(at: TimeInterval) {
        let grace = reply.graceUntil.map { at < $0 } ?? false
        let on = tuning.workingSound && replyOpen && reply.running && (reply.tools > 0 || grace)
        guard on != working else { return }
        working = on
        out.append(.workingSound(on))
        if on && state == .userTalking && !ducked {
            ducked = true
            out.append(.duckWorkingSound(true))
        }
    }

    private mutating func unduck() {
        if ducked {
            ducked = false
            out.append(.duckWorkingSound(false))
        }
    }

    /// One status line in a long silence before the reply's first text.
    private mutating func fillIfQuiet(at: TimeInterval) {
        guard state == .thinking, replyOpen, !textSinceSend, queued.isEmpty else { return }
        if let lastFillerAt, at - lastFillerAt < tuning.fillerS * 3 { return }
        let line: String
        if reply.running, reply.tools > 0 {
            guard at - reply.toolStartedAt >= tuning.fillerS * 3 else { return }
            line = toolLine(reply.tool)
        } else {
            guard at - quietSince >= tuning.fillerS, let status = statusLine() else { return }
            line = status
        }
        guard line != lastFillerText else { return }
        lastFillerAt = at
        lastFillerText = line
        speak([line], status: true)
    }

    private func toolLine(_ tool: String?) -> String {
        let name = (tool ?? "").replacingOccurrences(of: "_", with: " ").trimmingCharacters(in: .whitespaces)
        switch language {
        case .en: return "\(instanceName) is using \(name.isEmpty ? "a tool" : name)"
        case .it: return "\(instanceName) sta usando \(name.isEmpty ? "uno strumento" : name)"
        }
    }

    /// The status worth reading now, or nil. A status that only says it is thinking, or that the reply waits for a
    /// cycle, is left to the waiting sound; the Italian voice reads no status (the server writes them in English).
    private func statusLine() -> String? {
        guard reply.running, reply.hasStatus, language == .en else { return nil }      // never a past reply's status
        // Judged from the status itself: a tool that started clears `reply.waiting`, not the wait's words.
        guard !Self.saysWaiting(phase: reply.phase, detail: reply.detail) else { return nil }
        let detail = reply.detail.trimmingCharacters(in: .whitespaces)
        guard !detail.isEmpty, !Self.saysOnlyThinking(detail) else { return nil }
        return "\(instanceName) is \(detail)"
    }

    /// A status that says the reply waits for a cycle ("waiting: x is pausing its cycle for you", "pausing a cycle").
    static func saysWaiting(phase: String, detail: String) -> Bool {
        let said = (phase + " " + detail).lowercased()
        return said.contains("waiting") || said.contains("pausing")
    }

    /// "thinking", "Thinking…": a status that tells nothing the waiting sound does not.
    static func saysOnlyThinking(_ detail: String) -> Bool {
        let word = detail.lowercased().trimmingCharacters(in: CharacterSet(charactersIn: " .…"))
        return word == "thinking" || word == "pensando"
    }

    /// The waiting sound plays while the reply keeps you waiting in silence: no working sound, nothing queued to
    /// speak, none of your words being heard (not even one below `bargeWords`), and either nothing of the reply heard
    /// yet with `fillerS` gone since the silence began, or the running reply waits for a cycle (at once; a stopped
    /// reply's wait is not the next turn's). `at` nil (any input but a tick): only a cycle wait turns it on.
    private mutating func syncWaiting(at: TimeInterval?) {
        let cycleWait = reply.running && reply.waiting
        let quiet = tuning.workingSound && (state == .thinking || state == .speaking) && replyOpen && !working
            && queued.isEmpty && heard.isEmpty && (!textSinceSend || cycleWait)
        let due = cycleWait || (at.map { $0 - quietSince >= tuning.fillerS } ?? false)
        let on = quiet && (waiting || due)
        guard on != waiting else { return }
        waiting = on
        out.append(.waitingSound(on))
    }

    private mutating func stopWaiting() {
        guard waiting else { return }
        waiting = false
        out.append(.waitingSound(false))
    }

    // MARK: - Small helpers

    private mutating func speak(_ sentences: [String], status: Bool) {
        if sentences.contains(where: { !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }) { stopWaiting() }
        for sentence in sentences {
            let text = sentence.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !text.isEmpty else { continue }
            let id = nextId
            nextId += 1
            queued[id] = text
            if status { statusIds.insert(id) }
            out.append(.speak(id: id, text: text, isStatus: status))
        }
    }

    /// Sentences of the reply, each with the markdown it was made of (a chunker that does not keep it: the sentence).
    private mutating func speakReply(_ sentences: [String], _ sources: [String], of arrival: String? = nil) {
        for (index, sentence) in sentences.enumerated() {
            let id = nextId
            speak([sentence], status: false)
            if nextId > id, arrival == nil { reply.spoke = true; reply.stepSpoke = true }
            guard nextId > id, let reply = arrival ?? reply.id else { continue }
            spoken.queued(id: id, reply: reply, step: arrival == nil ? self.reply.step : 0,
                          source: sources.count == sentences.count ? sources[index] : sentence + " ")
        }
    }

    private mutating func speakVoiceAnnouncement() {
        guard let line = voiceAnnouncement else { return }
        voiceAnnouncement = nil
        setState(.speaking)
        speak([line], status: true)
    }

    private mutating func setState(_ new: VoiceState) {
        if new == .listening, voiceAnnouncement != nil {
            speakVoiceAnnouncement()
            return
        }
        guard new != state else { return }
        if new == .listening { silentSince = nil }
        state = new
        out.append(.state(new))
    }

    private mutating func show(_ text: String) {
        guard text != shown else { return }
        shown = text
        out.append(.showTranscript(text))
    }

    /// Lower case, letters and digits only, words separated by one space.
    static func normalized(_ text: String) -> String {
        let mapped = String(text.lowercased().map { $0.isLetter || $0.isNumber ? $0 : " " })
        return mapped.split(separator: " ").joined(separator: " ")
    }

    /// `text` without its first `count` words as `normalized` counts them ("e.g." is two), keeping the rest as said.
    /// `wholeOnly`: one of which only a part is among them stays: "19:45" after the "19" of "19:30", "can't" after "can".
    static func dropping(_ count: Int, wordsOf text: String, wholeOnly: Bool = false) -> String {
        var left = count
        var tokens = text.split(whereSeparator: { $0.isWhitespace })[...]
        while left > 0, let token = tokens.first, !wholeOnly || wordCount(String(token)) <= left {
            left -= wordCount(String(token))
            tokens = tokens.dropFirst()
        }
        return tokens.joined(separator: " ")
    }

    /// What `text` says after the words of `sent`, a result for the same audio that may have corrected some of them.
    /// Where `sent` ends is found by its last word, near its old place; a last word that changed, by the count alone.
    static func after(_ sent: String, in text: String) -> String {
        let old = sent.split(separator: " "), new = normalized(text).split(separator: " ")
        guard let last = old.last else { return text }
        let near = new.indices.filter { new[$0] == last && abs($0 + 1 - old.count) <= 2 }
        let end = near.min { abs($0 + 1 - old.count) < abs($1 + 1 - old.count) }
        return dropping(end.map { $0 + 1 } ?? old.count, wordsOf: text)
    }

    /// The same after what was taken for a noise: only noises are left out, and before the final result also the very words
    /// dismissed. Words the transcriber found in their place are yours, and so is what its final result still says.
    static func afterNoise(_ noise: String, in text: String, final: Bool) -> String {
        if isOnlyNoise(text) { return "" }
        let old = noise.split(separator: " ").map(String.init), new = normalized(text).split(separator: " ").map(String.init)
        var count = !final && new.starts(with: old) && !old.allSatisfy({ isNoise($0) && !isHum($0) }) ? old.count : 0
        while count < new.count, isHum(new[count]) { count += 1 }
        return dropping(count, wordsOf: text)
    }

    static func wordCount(_ text: String) -> Int {
        normalized(text).split(separator: " ").count
    }

    /// "stop", "stop it", "basta", "fermati", said alone, in either language.
    static let stopWords: Set<String> = ["stop", "stop it", "basta", "fermati"]

    /// Words that interrupt when said alone, in either language: no need to wait for a second one.
    static let interrupting = SpokenNoise.interrupting

    static func isNoise(_ word: String) -> Bool { SpokenNoise.isNoise(word) }

    /// A noise that is no word at all: "e", "o", "I" are, when others follow them.
    static func isHum(_ word: String) -> Bool {
        isNoise(word) && !(word.count == 1 && word.folding(options: .diacriticInsensitive, locale: nil).contains { "aeiouy".contains($0) })
    }

    static func isOnlyNoise(_ text: String) -> Bool { normalized(text).split(separator: " ").allSatisfy { isNoise(String($0)) } }

    /// Words over the reply that begin with one of these add to it, in either language.
    static let addWords: Set<String> = ["add", "aggiungi", "aggiungo"]

    /// Whether `text` adds to the reply; nil while its only word may still become one of `addWords`.
    static func addsToReply(_ text: String) -> Bool? {
        let words = normalized(text).split(separator: " ").map(String.init)
        guard let first = words.first else { return false }
        if addWords.contains(first) { return true }
        return words.count == 1 && addWords.contains { $0.hasPrefix(first) } ? nil : false
    }

    /// Empty closes of the stream followed for one turn before its reply is given up (`.followNext`).
    static let maxEmptyCloses = 3

    static func isStopWord(_ text: String) -> Bool {
        stopWords.contains(normalized(text))
    }
}
