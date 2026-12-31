import Foundation

/// Enough of a send to check its reply after the watch app has been ended.
public struct WatchWaitingTurn: Codable, Equatable, Sendable {
    public let instance: String
    public let mid: String
    public let chat: String?
    public let text: String
    public let sent: Date
    /// The server's confirmation; nil while none has come back. The message may have arrived all the same.
    public let said: String?

    public init(instance: String, mid: String, chat: String?, text: String, sent: Date, said: String? = nil) {
        self.instance = instance
        self.mid = mid
        self.chat = chat
        self.text = text
        self.sent = sent
        self.said = said
    }

    var expiresAt: Date { sent.addingTimeInterval(24 * 3600) }
    public func isCurrent(at now: Date) -> Bool { now < expiresAt }

    /// A send with no confirmation yet is checked after 10 s: its answer can be lost on the way back to the watch.
    var firstCheckAt: Date { said == nil ? sent.addingTimeInterval(10) : sent }
    public func isDue(at now: Date) -> Bool { said != nil || now >= firstCheckAt }

    /// Whether "no reply and none running" can end the turn: an unconfirmed message may still be on its way.
    public func canEnd(at now: Date) -> Bool { said != nil || now.timeIntervalSince(sent) >= 60 }
}

/// Decisions for checking one waiting turn. A timed-out check's late answer cannot settle a newer check.
/// What sending a turn from the watch does to its screen and its voice.
public struct WatchSendPlan: Equatable, Sendable {
    /// The screen follows this turn from now on. Without it the turn only goes to the chat.
    public let followed: Bool
    /// The voice reading a reply stops.
    public let stopsSpeech: Bool

    /// Typed, dictated or said now.
    public static let now = WatchSendPlan(followed: true, stopsSpeech: true)

    /// The last words of a conversation that closed at `closed`, written down since. That one's voice stopped as it
    /// closed: one that reads now belongs to what was opened after. A turn sent since stays the one followed.
    public static func lastWords(closed: Date, lastSent: Date?) -> WatchSendPlan {
        WatchSendPlan(followed: lastSent.map { $0 <= closed } ?? true, stopsSpeech: false)
    }
}

public struct WatchTurnRecovery: Sendable {
    public private(set) var outstanding: UUID?
    private var started: Date?
    private var nothingCount = 0
    private static let earlyInterval: TimeInterval = 3
    private static let timeout: TimeInterval = 20

    public init() {}

    public static func interval(sent: Date, now: Date) -> TimeInterval {
        now.timeIntervalSince(sent) < 120 ? earlyInterval : 10
    }

    /// Call after trying a check. An unreachable iPhone may leave no check started, so retry on the usual cadence.
    public func nextCheck(for turn: WatchWaitingTurn, after now: Date) -> Date {
        if !turn.isDue(at: now) { return turn.firstCheckAt }
        let next: Date
        if let started, outstanding != nil {
            next = started.addingTimeInterval(Self.timeout)
        } else if let started {
            let fast = started.addingTimeInterval(Self.earlyInterval)
            next = started.addingTimeInterval(Self.interval(sent: turn.sent, now: max(fast, now)))
        } else {
            next = now
        }
        let retry = now.addingTimeInterval(Self.interval(sent: turn.sent, now: now))
        return min(turn.expiresAt, next > now ? next : retry)
    }

    public mutating func expire(at now: Date) -> Bool {
        guard outstanding != nil, let started, now.timeIntervalSince(started) >= Self.timeout else { return false }
        outstanding = nil
        nothingCount = 0
        return true
    }

    public mutating func begin(sent: Date, now: Date, immediately: Bool = false) -> UUID? {
        guard outstanding == nil else { return nil }
        if !immediately, let started, now.timeIntervalSince(started) < Self.interval(sent: sent, now: now) {
            return nil
        }
        let id = UUID()
        outstanding = id
        started = now
        return id
    }

    public mutating func finish(_ id: UUID) -> Bool {
        guard outstanding == id else { return false }
        outstanding = nil
        return true
    }

    /// Two consecutive good answers reporting nothing are needed to settle a missing reply.
    public mutating func missing(_ answer: WatchAnswer) -> Bool {
        if answer.error != nil || answer.running || answer.reply != nil {
            nothingCount = 0
        } else {
            nothingCount += 1
        }
        return nothingCount >= 2
    }

    /// True the first time `mid` comes. `seen` keeps the latest 50, oldest first: it is saved, so it must not grow.
    public static func firstDelivery(_ mid: String?, seen: inout [String]) -> Bool {
        guard let mid else { return true }
        guard !seen.contains(mid) else { return false }
        seen = Array((seen + [mid]).suffix(50))
        return true
    }

    public static func canSpeak(sent: Date, now: Date) -> Bool {
        now.timeIntervalSince(sent) < 600
    }
}
