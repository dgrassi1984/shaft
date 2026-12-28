import Foundation

/// One part of an utterance, sent after the iPhone accepts the previous part.
public struct WatchVoicePart: Sendable, Equatable {
    // Leave room for the property list around the PCM in a WatchConnectivity message.
    public static let maxBytes = 48_000
    public var instance: String
    public var utterance: UUID
    public var index: Int
    public var last: Bool
    /// 16 kHz mono PCM16, little endian.
    public var pcm: Data
    /// It began over the reply or right after it: the reply's own voice may be in it.
    public var over: Bool

    public init(instance: String, utterance: UUID, index: Int, last: Bool, pcm: Data, over: Bool = false) {
        self.instance = instance
        self.utterance = utterance
        self.index = index
        self.last = last
        self.pcm = pcm
        self.over = over
    }

    public init?(_ dictionary: [String: Any]) {
        guard dictionary["op"] as? String == "voice", let instance = dictionary["instance"] as? String,
              !instance.isEmpty, let id = dictionary["utterance"] as? String, let utterance = UUID(uuidString: id),
              let index = dictionary["index"] as? Int, let last = dictionary["last"] as? Bool,
              let pcm = dictionary["pcm"] as? Data else { return nil }
        self.init(instance: instance, utterance: utterance, index: index, last: last, pcm: pcm,
                  over: dictionary["over"] as? Bool == true)
    }

    public var dictionary: [String: Any] {
        ["op": "voice", "instance": instance, "utterance": utterance.uuidString, "index": index, "last": last, "pcm": pcm,
         "over": over]
    }
}

/// Both fields are nil while more parts are due. An empty transcript answers the last part.
public struct WatchVoiceAnswer: Sendable, Equatable {
    public var text: String?
    public var error: String?

    public init(text: String? = nil, error: String? = nil) {
        self.text = text
        self.error = error
    }

    public init(_ dictionary: [String: Any]) {
        text = dictionary["text"] as? String
        error = dictionary["error"] as? String
    }

    public var dictionary: [String: Any] {
        var out: [String: Any] = [:]
        if let text { out["text"] = text }
        if let error { out["error"] = error }
        return out
    }
}

public struct WatchVoiceClips: Sendable {
    public enum Taken: Equatable, Sendable {
        case more
        case whole(Data)
        /// The last part of an utterance that is whole already: its words did not reach the watch.
        case again
        case refused(String)
    }

    private struct Clip: Sendable {
        let instance: String
        let utterance: UUID
        var lastPart: Date
        var next = 0
        // Keep the part numbers after completion so a retry cannot launch another transcription.
        var pcm: Data? = Data()
    }

    /// A little over `WatchVoiceTurn.longest`, and under what the server transcribes at once (120 s).
    private static let maxClipBytes = 105 * 16_000 * 2
    private var clip: Clip?
    /// Utterances the watch began again under another name: a part of theirs that comes late changes nothing.
    private var replaced: [UUID] = []

    public init() {}

    public mutating func take(_ part: WatchVoicePart, at now: Date) -> Taken {
        if clip?.pcm != nil, let lastPart = clip?.lastPart, now.timeIntervalSince(lastPart) >= 60 { clip = nil }
        guard part.pcm.count.isMultiple(of: 2), part.pcm.count <= WatchVoicePart.maxBytes else {
            return refuse("The watch sent an invalid audio part.")
        }

        let sameClip = clip?.utterance == part.utterance && clip?.instance == part.instance
        if !sameClip, clip != nil, part.index != 0 || replaced.contains(part.utterance) {
            return .refused("The watch audio arrived out of order.")
        }
        if part.index == 0, !sameClip {
            if let clip { replaced = replaced.suffix(7) + [clip.utterance] }
            clip = Clip(instance: part.instance, utterance: part.utterance, lastPart: now)
        } else if !sameClip || part.index < 0 {
            return refuse("The watch audio arrived out of order.")
        }

        clip?.lastPart = now
        if let next = clip?.next, part.index < next { return clip?.pcm == nil && part.last ? .again : .more }
        guard part.index == clip?.next, let count = clip?.pcm?.count else {
            return refuse("The watch audio arrived out of order.")
        }
        guard count + part.pcm.count <= Self.maxClipBytes else {
            return refuse("The watch recording is too long.")
        }

        clip?.pcm?.append(part.pcm)
        clip?.next += 1
        guard part.last, let pcm = clip?.pcm else { return .more }
        clip?.pcm = nil
        return .whole(pcm)
    }

    private mutating func refuse(_ error: String) -> Taken {
        clip = nil
        return .refused(error)
    }
}
