/// A sent file stays on the watch until the iPhone app confirms it saved the recording.
public enum WatchMeetingPending: Equatable, Sendable {
    case waiting
    case sending(Double)
    case delivered
    case failed(String)

    public init(progress: Double?, delivered: Bool, failure: String?) {
        if let failure { self = .failed(failure) }
        else if let progress { self = .sending(progress) }
        else if delivered { self = .delivered }
        else { self = .waiting }
    }

    public var shouldQueue: Bool { self == .waiting }
}
