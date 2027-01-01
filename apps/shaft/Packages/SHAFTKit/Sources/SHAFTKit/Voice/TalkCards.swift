import Foundation
import Observation

/// The chat whose cards are answered while Talk is open in it.
@MainActor
public protocol TalkCardSource: AnyObject {
    /// Talk is open in this chat: what an answered card starts is heard.
    var talking: Bool { get set }
    /// A card's answer is on its way to the server.
    var sendingCards: Bool { get }
    /// Each question with choices, by file: whether its answer has started a reply.
    var cardsReplying: [String: Bool] { get }
}

/// The conversation that waits for a card's answer and speaks the reply to it.
@MainActor
public protocol TalkCardListener: AnyObject {
    func cardSending(_ on: Bool)
    func cardAnswered()
}

extension VoiceSession: TalkCardListener {}

extension ChatStore: TalkCardSource {
    public var sendingCards: Bool { questionAnswers.pending.contains { $0.value.sending } }
    public var cardsReplying: [String: Bool] { questionAnswers.replying(in: feed, main: ref == .from) }
}

/// Tells the open conversation what becomes of its chat's cards. It belongs to the conversation, not to the screen: the
/// screen can close while the car goes on with it, and the conversation can start again (another language) while an
/// answer is on its way.
@MainActor
public final class TalkCards {
    private var source: (any TalkCardSource)?
    private weak var listener: (any TalkCardListener)?
    private var watch = 0
    private var sending = false
    private var replying: [String: Bool] = [:]
    /// When each answer taken while no conversation ran started its reply.
    private var unheard: [ContinuousClock.Instant] = []

    public init() {}

    /// The chat shown with the conversation. Linked late (the car opened it, without one), it counts from now on.
    public func follow(_ source: any TalkCardSource) {
        guard self.source !== source else { return }
        self.source?.talking = false
        self.source = source
        source.talking = listener != nil
        replying = source.cardsReplying
        unheard = []                             // it was of the chat before
        watch += 1
        look(watch)
    }

    /// A conversation runs: it learns of an answer on its way, and of one taken while none was running.
    public func begin(_ listener: any TalkCardListener) {
        self.listener = listener
        source?.talking = true
        if sending { listener.cardSending(true) }
        for began in unheard where ContinuousClock.now - began < .seconds(VoiceTurn.replyHoldS) { listener.cardAnswered() }
        unheard = []
    }

    /// The conversation ended; another may begin.
    public func end() {
        listener = nil
        source?.talking = false
    }

    private func look(_ id: Int) {
        guard id == watch, let source else { return }
        let (sending, replying) = withObservationTracking {
            (source.sendingCards, source.cardsReplying)
        } onChange: { [weak self] in
            Task { @MainActor in self?.look(id) }
        }
        if sending != self.sending {
            self.sending = sending
            listener?.cardSending(sending)
        }
        let started = replying.count { $0.value && self.replying[$0.key] == false }
        self.replying = replying
        for _ in 0..<started {                   // one reply each
            if let listener { listener.cardAnswered() } else { unheard.append(.now) }
        }
    }
}
