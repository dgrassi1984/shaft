import Foundation

public enum CoworkWaitingSound {
    public static func decide(at now: TimeInterval, lastWords: [TimeInterval], lastTick: TimeInterval? = nil,
                              blocked: Bool = false) -> (tick: Bool, checkAt: TimeInterval?) {
        guard let oldest = lastWords.filter({ now < $0 + 90 }).min() else { return (false, nil) }
        let expires = oldest + 90
        let due = max(oldest + 8, (lastTick ?? -.infinity) + 4)
        if due > now { return (false, min(due, expires)) }
        if blocked { return (false, min(now + 1, expires)) }
        return (true, min(now + 4, expires))
    }
}
