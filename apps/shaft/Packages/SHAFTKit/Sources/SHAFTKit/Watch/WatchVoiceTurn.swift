import Foundation

/// A spoken conversation on the watch, turn by turn: sound levels and answers in, actions out. No audio, no network, and
/// no clock of its own: times are seconds of microphone sound since the conversation opened.
///
/// watchOS has no speech recogniser, so what was said is known only once the iPhone has had the whole utterance
/// transcribed. An interruption cannot wait for that: a voice over the reply holds the reply at once, and the held reply
/// goes on from there if it was no interruption: a cough or a laugh, however long, or its own voice (issue 543). Its own
/// voice stops when the reply is held, yours goes on: then its words are yours even if they are the reply's.
struct WatchVoiceTurn: Sendable {
    enum State: Equatable, Sendable {
        case listening
        /// You are talking.
        case hearing
        /// What you said is being transcribed.
        case understanding
        /// Your turn is sent; its reply is being written.
        case waiting
        case speaking
    }

    enum Action: Equatable, Sendable {
        /// An utterance begins: keep its sound from a moment earlier (`preRoll`), and start sending it.
        case begin
        /// It ended: have it transcribed, and answer with `heard`.
        case finish
        /// It had ended, but you go on while the iPhone does not answer: what you say now belongs to it.
        case goOn
        /// It was no speech: forget it.
        case drop
        case holdSpeech, resumeSpeech, stopSpeech
        case send(String)
        /// The instance's goodbye was heard and you said nothing more: close the conversation.
        case close
    }

    private(set) var state = State.listening
    private var meter = VoiceActivityMeter()
    /// The voice of the utterance so far, or of what may become one: when it began, was last heard, and its length.
    private var began: TimeInterval?
    private var voiced: TimeInterval = 0
    private var last: TimeInterval = 0
    private var peak: Float = 0
    /// The reply is held since then, for this utterance, and how much voice went on after it.
    private var heldAt: TimeInterval?
    private var afterHold: TimeInterval = 0
    /// The reply waits for what was said: it goes on if that was nothing.
    private var held = false
    /// The iPhone does not answer (with the wrist down watchOS may refuse the way to it). A pause then ends nothing: all
    /// you say is one utterance until it answers, as nothing is taken while one is transcribed.
    private var unanswered = false
    /// A new voice while the last utterance is transcribed: when it began and was last heard, and its length. It goes on
    /// with that one while the iPhone does not answer, and is a new utterance if the reply waited for that one and it was
    /// nothing.
    private var next: (began: TimeInterval, last: TimeInterval, voiced: TimeInterval)?
    /// It ended with the hold, so its words may be the reply's own.
    private var doubtful = false
    /// It began over the reply; and the reply ended meanwhile, so there is nothing to go on with.
    private(set) var overReply = false
    /// The reply read to its end then was a goodbye.
    private var goodbyeAt: TimeInterval?
    private var replyOver = false
    /// The reply's last sentences said aloud.
    private var spoken: [String] = []
    /// A voice over the reply must be louder than this: raised past its own voice each time that was taken for yours.
    private(set) var overSpeech: Float = 0
    /// False without echo cancellation: the microphone is then full of the reply's own voice, so nothing is taken
    /// while the reply is read, nor for a moment after it.
    var hearsOverReply = true
    /// What the microphone gives now is the reply's own voice.
    var deaf: Bool { !hearsOverReply && (state == .speaking || now < deafUntil) }
    private var now: TimeInterval = 0
    private var deafUntil = -TimeInterval.infinity

    static let frameS: TimeInterval = 0.02
    static let preRoll: TimeInterval = 0.5
    /// A voice this long begins an utterance; over the reply it takes longer, as its own voice may leak in.
    static let onset: TimeInterval = 0.12, onsetOverSpeech: TimeInterval = 0.24
    /// Voice with a gap longer than this in it, before the onset, is not one voice.
    static let gap: TimeInterval = 0.2
    /// The pause that ends your turn, as on the iPhone; and what ends a sound that stopped with the hold.
    static let endpoint: TimeInterval = 1.5
    static let doubtfulEnd: TimeInterval = 0.6
    /// The held reply still sounds this long (the way out, the room); a voice for this long after it is yours.
    static let tail: TimeInterval = 0.25
    static let yours: TimeInterval = 0.3
    /// After the goodbye, this long to say something more.
    static let goodbye: TimeInterval = 1.5
    /// The server transcribes up to two minutes: a longer turn is sent as it is here, and the rest is not taken.
    static let longest: TimeInterval = 100

    /// One frame of the microphone's sound (`frameS`), ending at `at`.
    mutating func level(_ level: Float, at: TimeInterval) -> [Action] {
        now = at
        meter.hear(level: level, endingAt: at)
        let voice = meter.voicedUntil == at
        switch state {
        case .understanding:
            if stuck {
                next = nil
            } else if voice {
                if let last = next?.last, at - last > Self.gap, next?.voiced ?? 0 < Self.onsetOverSpeech { next = nil }
                next = (next?.began ?? at, at, (next?.voiced ?? 0) + Self.frameS)
            }
            return goOn()
        case .waiting:
            return []
        case .listening, .speaking:
            let over = state == .speaking
            if deaf { return [] }
            guard voice, !over || level > overSpeech else {
                if began != nil, at - last > Self.gap { forget() }
                guard !over, began == nil, let goodbyeAt, at - goodbyeAt >= Self.goodbye else { return [] }
                self.goodbyeAt = nil
                return [.close]
            }
            note(level, at: at)
            guard voiced >= (over ? Self.onsetOverSpeech : Self.onset) else { return [] }
            state = .hearing
            guard over else { return [.begin] }
            heldAt = at
            held = true
            overReply = true
            return [.holdSpeech, .begin]
        case .hearing:
            if voice { note(level, at: at) }
            if let heldAt {
                if voice, at - heldAt > Self.tail { afterHold += Self.frameS }
                if afterHold >= Self.yours {
                    self.heldAt = nil                    // no longer its own voice: the longer pause ends it
                    return []
                }
                guard at - last >= Self.doubtfulEnd else { return [] }
                doubtful = true
            } else {
                guard at - last >= Self.endpoint && !unanswered || isFull else { return [] }
            }
            state = .understanding
            return [.finish]
        }
    }

    /// The conversation closes: what you were saying ends here, and its words are still yours (`heard`). So is what you
    /// had gone on to say while the iPhone was still writing the rest down.
    mutating func closed() -> [Action] {
        var actions: [Action] = []
        // Also when what the iPhone is writing down may be only a noise: this may be a word.
        if state == .understanding, !isFull, let next {
            last = next.last
            self.next = nil
            state = .hearing
            actions = [.goOn]
        }
        guard state == .hearing else { return actions }
        doubtful = heldAt != nil
        state = .understanding
        actions.append(.finish)
        return actions
    }

    /// The iPhone did not answer. False when what was said may be no speech at all: the held reply does not wait for that.
    mutating func phoneSilent() -> (kept: Bool, actions: [Action]) {
        guard state == .hearing || state == .understanding && !doubtful else { return (false, []) }
        unanswered = true
        return (true, goOn())
    }

    /// The iPhone answers again: a pause ends your turn as before.
    mutating func phoneAnswered() { unanswered = false }

    /// As long as a turn can be: it ends here, whether or not the iPhone answers, and nothing more is taken.
    private var isFull: Bool { now - (began ?? now) >= Self.longest }

    /// Nothing more of what you say is kept until the iPhone answers.
    var stuck: Bool { unanswered && state == .understanding && isFull }

    /// When your voice was last heard in the turn under way.
    var voicedAt: TimeInterval? { state == .hearing ? last : nil }

    /// The words of what did not get there are back, while you may just have begun to go on: those words are then not all.
    mutating func wordsBack() -> [Action] {
        guard let next else { return [] }
        return goOn(after: now - next.last <= Self.gap ? 0 : Self.onset)
    }

    private mutating func goOn(after onset: TimeInterval = Self.onset) -> [Action] {
        guard unanswered, state == .understanding, !doubtful, !isFull, let next, next.voiced >= onset else { return [] }
        last = next.last
        self.next = nil
        state = .hearing
        return [.goOn]
    }

    /// The iPhone refused what is being said (what was said is answered with `heard`): it is lost, and it is your turn
    /// again.
    mutating func refused() -> [Action] {
        guard state == .hearing else { return [] }
        let stop: [Action] = held ? [.stopSpeech] : []
        goodbyeAt = nil                 // you said something, though it is lost
        next = nil
        forget()
        state = .listening
        return stop + [.drop]
    }

    /// What the utterance said: empty when there were no words in it, nil when it could not be transcribed.
    mutating func heard(_ text: String?) -> [Action] {
        guard state == .understanding else { return [] }
        let doubtful = doubtful, held = held, overReply = overReply, replyOver = replyOver, peak = peak
        forget()
        let words = Self.words(text ?? "")
        let noise = text != nil && words.allSatisfy(SpokenNoise.isNoise)
        let yours = doubtful ? afterOwn(words) : words
        if held, noise || doubtful && yours.isEmpty {
            // What may be its own voice raises the mark; a loud cough written down as one must not make it deaf to you.
            if doubtful, words.isEmpty || !noise { overSpeech = max(overSpeech, peak * 1.5) }
            // A voice only just begun counts too: the reply must not go on over your first word.
            if let next, next.voiced >= Self.onsetOverSpeech || now - next.last <= Self.gap {
                began = next.began
                last = next.last
                voiced = next.voiced
                self.held = true
                self.overReply = true
                self.replyOver = replyOver
                self.next = nil
                state = .hearing
                return [.begin]
            }
            next = nil
            state = replyOver ? .listening : .speaking
            return [.resumeSpeech]
        }
        next = nil
        if text == nil || !words.isEmpty { goodbyeAt = nil }          // it was no noise: you go on
        let stop: [Action] = held ? [.stopSpeech] : []
        guard let text, !words.isEmpty, !(overReply && Self.stopWords.contains(yours.joined(separator: " "))) else {
            state = .listening
            return stop
        }
        state = .waiting
        return stop + [.send(text)]
    }

    /// The reply is here and is read aloud, sentence by sentence.
    mutating func speaks(_ sentence: String) {
        if state == .waiting || state == .listening {
            forget()
            goodbyeAt = nil
            spoken = []
            state = .speaking
        }
        spoken = spoken.suffix(1) + [sentence]
    }

    /// The reply was read to its end, or there is none to read: your turn again. An utterance under way goes on. After a
    /// `goodbye` the conversation closes, unless you say something.
    mutating func speechEnded(goodbye: Bool = false) {
        goodbyeAt = goodbye ? now : nil
        switch state {
        case .waiting, .speaking:
            if state == .speaking { deafUntil = now + Self.tail }
            forget()
            state = .listening
        case .hearing, .understanding: replyOver = true
        default: break
        }
    }

    /// The sound broke off, and opens again by itself: what you said so far is kept, and what you say then goes on with
    /// it. A voice over the reply that may be the reply's own is not.
    mutating func soundBroke() -> [Action] {
        meter = VoiceActivityMeter()
        switch state {
        case .listening, .speaking: forget()
        case .understanding, .waiting: break
        case .hearing:
            guard heldAt == nil else {
                forget()
                state = .listening
                return [.stopSpeech, .drop]
            }
            last = now                      // the pause that ends it is counted in the sound that comes back
            guard held else { return [] }
            replyOver = true                // it does not come back, even if this was only a cough
            return [.stopSpeech]
        }
        return []
    }

    /// The sound was taken away (another app, a call), and the reply with it, until you resume. What you said is kept.
    mutating func soundLost() -> [Action] {
        let actions = soundBroke()
        if state == .speaking { state = .listening }
        if state == .understanding, held { replyOver = true }
        return actions
    }

    private mutating func note(_ level: Float, at: TimeInterval) {
        if began == nil { began = at }
        voiced += Self.frameS
        last = at
        if state != .hearing { peak = max(peak, level) }
    }

    /// How much of the sound so far an utterance that begins now needs from before it.
    var before: TimeInterval { Self.preRoll + min(next.map { now - $0.began } ?? 0, Self.longest) }

    private mutating func forget() {
        began = nil
        voiced = 0
        peak = 0
        heldAt = nil
        afterHold = 0
        doubtful = false
        held = false
        overReply = false
        replyOver = false
    }

    /// The words are the reply's own, in their order: one may be misheard in four or more, and the last cut short.
    private func isOwn(_ words: [String]) -> Bool {
        var rest = Self.words(spoken.joined(separator: " "))[...], missed = 0
        for (index, word) in words.enumerated() {
            let cutShort = index == words.count - 1 && !SpokenNoise.interrupting.contains(word)      // "no" is not "nobody"
            guard let found = rest.firstIndex(where: { $0 == word || cutShort && $0.hasPrefix(word) }) else {
                missed += 1
                continue
            }
            rest = rest[(found + 1)...]
        }
        return missed <= (words.count >= 4 ? 1 : 0)
    }

    /// What is left of the words once the reply's own before them, and any noise, are taken out: "domani piove, basta" is
    /// a "basta".
    private func afterOwn(_ words: [String]) -> [String] {
        let own = (0...words.count).last { isOwn(Array(words.prefix($0))) } ?? 0
        return words.dropFirst(own).filter { !SpokenNoise.isNoise($0) }
    }

    /// Said alone over the reply, they only stop it (as in VoiceTurn).
    static let stopWords: Set<String> = ["stop", "stop it", "basta", "fermati"]

    static func words(_ text: String) -> [String] {
        text.folding(options: [.caseInsensitive, .diacriticInsensitive], locale: nil)
            .split { !$0.isLetter && !$0.isNumber }.map(String.init)
    }
}
