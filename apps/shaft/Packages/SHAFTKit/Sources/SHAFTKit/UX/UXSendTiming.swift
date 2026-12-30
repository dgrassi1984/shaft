import Foundation

/// Correlation lives in memory. Only the elapsed time reaches a row.
struct UXSendTiming {
    let instance: String
    let started: TimeInterval
    let expectsReply: Bool
    let surface: UXSurface?
    var wasAway: Bool
    var accepted = false
    var firstText = false
    var ended = false
    var streamID: String?
}

struct UXStreamTiming {
    var firstText: TimeInterval?
    var ended: TimeInterval?
}

extension Feed {
    /// Prefer the reply's explicit correlation. For ordinary chat turns, the feed also identifies the user turn by mid.
    func uxReply(to mid: String) -> (live: Reply?, final: AssistantItem?) {
        let items = content?.items ?? []
        let replies = items.compactMap { item -> AssistantItem? in
            if case .assistant(let reply) = item { return reply }
            return nil
        }
        if let final = replies.first(where: { $0.watchMids?.contains(mid) == true }) { return (nil, final) }
        if reply?.watchMids?.contains(mid) == true { return (reply, nil) }
        let turns = items.compactMap { item -> UserItem? in
            if case .user(let user) = item { return user }
            return nil
        }
        guard let turn = turns.first(where: {
            $0.mid == mid || $0.mids?.contains(mid) == true || $0.watchMids?.contains(mid) == true
        }), !turn.interjected || turn.after != nil else { return (nil, nil) }

        let combined = turn.mids?.contains(mid) == true && turn.watchMids?.contains(mid) != true
        let next = turns.first { $0.k > turn.k && !$0.interjected }?.k
        if let final = replies.first(where: { $0.k > (turn.after ?? turn.k) && $0.k < (next ?? .max) }) {
            return final.watchMids == nil || combined ? (nil, final) : (nil, nil)
        }
        if let reply, next == nil, reply.watchMids == nil || combined, turn.ts <= reply.started,
           content?.queued.contains(where: { $0.mid == mid }) == false {
            return (reply, nil)
        }
        return (nil, nil)
    }
}
