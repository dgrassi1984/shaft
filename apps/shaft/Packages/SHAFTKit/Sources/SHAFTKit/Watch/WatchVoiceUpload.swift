import Foundation

/// What you are saying on the watch, sent to the iPhone part by part while you say it. All of it is kept until its words
/// are back: with the wrist down watchOS may refuse the way to the iPhone, and a part that did not get there is sent
/// again (issue 557). No audio, no network and no clock of its own.
struct WatchVoiceUpload: Sendable {
    enum Outcome: Equatable, Sendable {
        /// Taken: the next part, when there is one.
        case taken
        case words(String)
        /// The iPhone did not answer. Everything is kept: ask again in a moment.
        case unanswered
        /// The iPhone lost the utterance, or could not transcribe it: it is sent once more from its beginning.
        case again
        case refused(String)
        /// An answer to a part of what is no longer being sent.
        case stale
    }

    private(set) var id = UUID()
    private(set) var pcm: Data
    /// It began over the reply or right after it.
    let over: Bool
    private(set) var ended = false
    /// The sound since it ended: part of it if you turn out to go on.
    private var after = Data()
    private var sent = 0
    private var index = 0
    private var sending = false
    private var refusals = 0

    /// As much as a turn takes, with the moment before it.
    private static let most = Int((WatchVoiceTurn.longest + WatchVoiceTurn.preRoll) * 16_000) * 2

    init(pcm: Data, over: Bool) {
        self.pcm = pcm
        self.over = over
    }

    mutating func hear(_ sound: Data) {
        if !ended {
            pcm += sound
        } else if pcm.count + after.count < Self.most {
            after += sound
        }
    }

    mutating func end() { ended = true }

    /// The conversation closes: it ends here and is sent by whoever took it over. The answer to a part on its way goes
    /// to nobody, so then all of it is sent again.
    mutating func endAtClose() {
        ended = true
        if sending { restart() }
    }

    /// It had ended, and you go on. The iPhone may already hold it as whole, so it becomes a new utterance there.
    mutating func goOn() {
        guard ended else { return }
        pcm += after
        after = Data()
        ended = false
        restart()
    }

    /// The part to send now: a full one while you talk, what is left at the end. None while one is on its way.
    mutating func next(for instance: String) -> WatchVoicePart? {
        guard !sending, ended || pcm.count - sent >= WatchVoicePart.maxBytes else { return nil }
        sending = true
        let end = min(pcm.count, sent + WatchVoicePart.maxBytes)
        return WatchVoicePart(instance: instance, utterance: id, index: index, last: ended && end == pcm.count,
                              pcm: pcm.subdata(in: sent..<end), over: over)
    }

    /// The iPhone's answer to `part`, nil when none came.
    mutating func answered(_ part: WatchVoicePart, _ answer: WatchVoiceAnswer?) -> Outcome {
        guard part.utterance == id, sending else { return .stale }
        sending = false
        guard let answer else {
            refusals = 0                    // what it refuses next may only be what it lost meanwhile
            return .unanswered
        }
        if answer.error == nil {
            if !part.last {
                sent += part.pcm.count
                index += 1
                return .taken
            }
            if let text = answer.text { return .words(text) }
        }
        // An older iPhone app answers a last part it already had with nothing: its words went missing on the way.
        guard refusals == 0 else { return .refused(answer.error ?? "Your iPhone lost what you said. Say it again.") }
        refusals += 1
        restart()
        return .again
    }

    private mutating func restart() {
        id = UUID()
        sent = 0
        index = 0
        sending = false
    }
}
