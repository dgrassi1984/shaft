import Foundation

/// A reply left in the chat when the car ended Talk.
public struct CarHandoff: Sendable {
    public struct Offer: Equatable, Sendable {
        public let key: String
        public let source: String
        public let isRest: Bool
    }

    public let instance: String
    public let cid: String?
    public let time: Date
    public var expiresAt: Date { time.addingTimeInterval(30 * 60) }
    /// When what was heard has had time to arrive: without it (the car's network was lost) the whole answer is offered.
    public var settledAt: Date { time.addingTimeInterval(5) }
    public private(set) var playedKey: String?
    private let startedAt: Date
    private let state: VoiceState
    private var dismissed = false

    public init?(instance: String, cid: String?, time: Date, startedAt: Date, state: VoiceState) {
        guard state == .thinking || state == .speaking else { return nil }
        self.instance = instance
        self.cid = cid
        self.time = time
        self.startedAt = startedAt
        self.state = state
    }

    public mutating func dismiss() { dismissed = true }
    public mutating func markPlayed(_ offer: Offer) { playedKey = offer.key }

    public func offer(instance: String, ref: ChatRef, chatID: String?, items: [FeedItem], now: Date,
                      talkOpen: Bool = false, playingKey: String? = nil) -> Offer? {
        guard !dismissed, !talkOpen, now < expiresAt, self.instance == instance, !ref.isEarlier else { return nil }
        if let cid {
            guard cid == (ref.seenID ?? chatID) else { return nil }
        } else {
            guard ref == .current || ref == .from else { return nil }
        }
        guard case .assistant(let answer)? = items.last(where: {
            if case .assistant = $0 { return true }
            return false
        }), answer.ts >= startedAt else { return nil }
        if case .user(let user)? = items.last(where: {
            if case .user = $0 { return true }
            return false
        }), user.k > answer.k || user.ts > time { return nil }

        // The server's times are whole seconds: one of the same second came after, or its state would be speaking.
        let late = answer.ts >= Date(timeIntervalSince1970: time.timeIntervalSince1970.rounded(.down))
        let offer: Offer
        if let rest = answer.unheard, state == .speaking || late {
            offer = Offer(key: answer.key + "-rest", source: rest, isRest: true)
        } else if answer.spoken == nil, state == .speaking ? now >= settledAt : late, !answer.content.isEmpty {
            offer = Offer(key: answer.key, source: answer.content, isRest: false)
        } else {
            return nil
        }
        guard playedKey == nil || (offer.key == playedKey && offer.key == playingKey) else { return nil }
        return offer
    }
}
