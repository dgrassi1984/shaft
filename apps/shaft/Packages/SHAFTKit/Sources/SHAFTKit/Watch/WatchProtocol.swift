import Foundation

// What the Apple Watch app and the iPhone app say to each other over WatchConnectivity. The watch has no network of
// its own (watchOS runs no VPN, so it can't reach the server on the tailnet) and holds no credential: it asks the
// iPhone, which talks to the server with its own pairing. This file is pure Foundation so the watch target compiles it
// as is (project.yml) while SHAFTKit's tests cover it. Every value is a property-list type, as WCSession requires.

/// A request from the watch, sent with `WCSession.sendMessage` and answered through its reply handler.
public enum WatchRequest: Equatable, Sendable {
    /// The instances to talk to.
    case instances
    /// Send `text` (dictated on the watch) to `instance` as a voice message. `mid` makes a retry answer as the first
    /// send did, never sending twice. The reply comes later as a `WatchReplyPayload`.
    case send(instance: String, text: String, mid: String)
    /// The last message `instance` wrote; through the mailbox, follow a running reply first.
    case latest(instance: String)
    case latestTurn(instance: String, mid: String, chat: String? = nil)
    case receipt(ReceiptEvent)

    public var dictionary: [String: Any] {
        switch self {
        case .instances: return ["op": "instances"]
        case .send(let instance, let text, let mid): return ["op": "send", "instance": instance, "text": text, "mid": mid]
        case .latest(let instance): return ["op": "latest", "instance": instance]
        case .latestTurn(let instance, let mid, let chat):
            var out = ["op": "latest", "instance": instance, "mid": mid]
            if let chat { out["chat"] = chat }
            return out
        case .receipt(let event):
            var out: [String: Any] = ["op": "receipt", "instance": event.instance,
                                      "state": event.state.rawValue, "at": event.at]
            switch event.target {
            case .message(let file):
                out["file"] = file
            case .chat(let cid, let k):
                out["cid"] = cid
                out["k"] = k
            }
            if let source = event.source { out["source"] = source.rawValue }
            return out
        }
    }

    public init?(_ dictionary: [String: Any]) {
        switch dictionary["op"] as? String {
        case "instances":
            self = .instances
        case "send":
            guard let instance = dictionary["instance"] as? String, let text = dictionary["text"] as? String,
                  let mid = dictionary["mid"] as? String, !instance.isEmpty, !mid.isEmpty else { return nil }
            self = .send(instance: instance, text: text, mid: mid)
        case "latest":
            guard let instance = dictionary["instance"] as? String, !instance.isEmpty else { return nil }
            if let mid = dictionary["mid"] as? String, !mid.isEmpty {
                self = .latestTurn(instance: instance, mid: mid, chat: dictionary["chat"] as? String)
            } else {
                self = .latest(instance: instance)
            }
        case "receipt":
            guard let instance = dictionary["instance"] as? String, !instance.isEmpty,
                  let raw = dictionary["state"] as? String, let state = ReceiptState(rawValue: raw),
                  let at = dictionary["at"] as? Date else { return nil }
            let target: ReceiptTarget
            if let file = dictionary["file"] as? String, !file.isEmpty {
                target = .message(file: file)
            } else if let cid = dictionary["cid"] as? String, !cid.isEmpty, let k = dictionary["k"] as? Int, k >= 0 {
                target = .chat(cid: cid, k: k)
            } else {
                return nil
            }
            let source = (dictionary["source"] as? String).flatMap(ReceiptEvent.Source.init(rawValue:))
            self = .receipt(ReceiptEvent(instance: instance, target: target, state: state, at: at, source: source))
        default:
            return nil
        }
    }
}

/// The iPhone's immediate answer to a `WatchRequest`.
public struct WatchAnswer: Equatable, Sendable {
    /// For `.instances`: their names, in the app's order.
    public var instances: [String]
    /// For `.send`: the server's one-line confirmation.
    public var said: String?
    public var chat: String?
    public var running: Bool
    /// For `.latest`: the reply, when there is one.
    public var reply: WatchReplyPayload?
    /// Why the request failed (not paired, the server refused, no connection), in words for the watch's screen.
    public var error: String?

    public init(instances: [String] = [], said: String? = nil, reply: WatchReplyPayload? = nil, error: String? = nil,
                chat: String? = nil, running: Bool = false) {
        self.instances = instances
        self.said = said
        self.chat = chat
        self.running = running
        self.reply = reply
        self.error = error
    }

    public static func failed(_ error: String) -> WatchAnswer { WatchAnswer(error: error) }
    /// What an iPhone app answers to a request it does not know. Released apps say these words: keep them.
    public static let olderPhone = "This iPhone app is older than the watch app: update it."

    public var dictionary: [String: Any] {
        var out: [String: Any] = ["instances": instances]
        if let said { out["said"] = said }
        if let chat { out["chat"] = chat }
        if running { out["running"] = true }
        if let reply { out["reply"] = reply.dictionary }
        if let error { out["error"] = error }
        return out
    }

    public init(_ dictionary: [String: Any]) {
        instances = dictionary["instances"] as? [String] ?? []
        said = dictionary["said"] as? String
        chat = dictionary["chat"] as? String
        running = dictionary["running"] as? Bool ?? false
        reply = (dictionary["reply"] as? [String: Any]).flatMap(WatchReplyPayload.init)
        error = dictionary["error"] as? String
    }
}

/// A compact copy of the map in a reply. Coordinates are in [latitude, longitude] order.
public struct WatchMapPayload: Codable, Equatable, Sendable {
    public struct Stop: Codable, Equatable, Sendable {
        public let name: String
        public let coordinate: MapCoordinate?
        public let line: String
    }

    public let title: String
    public let points: [MapCoordinate]
    public let stops: [Stop]
    public let url: String

    fileprivate var dictionary: [String: Any]? {
        guard let data = try? PropertyListEncoder().encode(self) else { return nil }
        return (try? PropertyListSerialization.propertyList(from: data, format: nil)) as? [String: Any]
    }

    fileprivate static func decode(_ dictionary: [String: Any]) -> Self? {
        guard let data = try? PropertyListSerialization.data(fromPropertyList: dictionary, format: .binary, options: 0)
        else { return nil }
        return try? PropertyListDecoder().decode(Self.self, from: data)
    }
}

/// An instance's reply, as the watch shows and speaks it. Pushed by the iPhone after a `.send` (with the send's
/// `mid`), or returned by `.latest`.
public struct WatchReplyPayload: Equatable, Sendable {
    public var instance: String
    /// The `mid` of the watch's send this answers; nil for `.latest`.
    public var mid: String?
    public var cid: String? = nil
    public var k: Int? = nil
    public var isRead = false

    /// The reply as the chat keeps it (Markdown), for the screen.
    public var text: String
    /// What to speak, sentence by sentence: the markup already turned into speech (`SpeechChunker`).
    public var spoken: [String]
    /// The language of the reply (BCP 47, e.g. `en-US`) and the instance's voice for it, when it has one.
    public var language: String
    public var voice: String?
    /// How fast the instance speaks (§17), for the server's clips and the watch's own voice alike; nil is normal.
    public var speed: Double?
    /// The reply failed or was cut short: why, in words.
    public var failure: String?
    /// `spoken` already in a voice of the server's (`voice` is `server:…`), one AAC clip per sentence; an empty clip is
    /// a sentence the server could not say, which the watch says in its own voice. The watch cannot ask the server
    /// itself, so whoever answers it (the Mac through the mailbox) has the clips made and sends them with the reply.
    public var speech: [Data]?
    /// The clips come after the reply, one `WatchSpeechClip` each (the iPhone sends them as the server makes them, so
    /// the watch starts speaking after the first sentence rather than the whole reply).
    public var speechFollows: Bool
    /// Nothing of the reply is to be said, only shown: it failed or was stopped while it wrote only a note.
    public var silent = false
    /// It is a goodbye: a conversation aloud closes once it was heard. An older app leaves it out, or ignores it.
    public var closesTalk = false
    public var map: WatchMapPayload? = nil

    public init(instance: String, mid: String?, text: String, spoken: [String], language: String, voice: String?,
                speed: Double? = nil, failure: String? = nil, speech: [Data]? = nil, speechFollows: Bool = false) {
        self.instance = instance
        self.mid = mid
        self.text = text
        self.spoken = spoken
        self.language = language
        self.voice = voice
        self.speed = speed
        self.failure = failure
        self.speech = speech
        self.speechFollows = speechFollows
    }

    public var receiptTarget: ReceiptTarget? {
        guard let cid, !cid.isEmpty, let k, k >= 0 else { return nil }
        return .chat(cid: cid, k: k)
    }

    /// What the watch says, in order: the text itself when no sentences came with it, nothing when it is `silent`.
    public var sentencesToSay: [String] {
        guard !silent else { return [] }
        return (spoken.isEmpty ? [text] : spoken)
            .filter { !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
    }

    /// Whether the instance's voice is one of the server's, which the watch can only play as clips.
    public var hasServerVoice: Bool { voice?.hasPrefix("server:") == true }

    /// The speed to play at, kept within `VoiceSpeed.range` (a payload from an older app has none: normal).
    public var playbackSpeed: Double { VoiceSpeed.clamped(speed) }

    /// `text` as the watch draws it: its Markdown's emphasis, links and code rendered, its block markup reduced to plain
    /// lines (a heading's `#`, a list's `-` as •, code fences and table rules dropped). A watch has no room for blocks.
    /// What a fence holds stays as written: a link in it shows its address.
    public var screenText: AttributedString {
        var out = AttributedString()
        var first = true
        var prose: [String] = []
        var fence: (mark: Character, length: Int)?
        func add(_ piece: AttributedString) {
            if !first { out += AttributedString("\n") }
            first = false
            out += piece
        }
        func flush() {
            if !prose.isEmpty { add(Self.inline(prose)) }
            prose = []
        }
        for line in text.components(separatedBy: "\n") {
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            let mark = trimmed.first
            let length = trimmed.prefix { $0 == mark }.count
            if let open = fence {
                if mark == open.mark, length >= open.length, length == trimmed.count { fence = nil }
                else { add(AttributedString(line)) }
            } else if let mark, mark == "`" || mark == "~", length >= 3,
                      mark == "~" || !trimmed.dropFirst(length).contains("`") {
                flush()
                fence = (mark, length)
            } else {
                prose.append(line)
            }
        }
        flush()
        return out
    }

    private static func inline(_ source: [String]) -> AttributedString {
        let lines = source.compactMap { line -> String? in
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            if trimmed.hasPrefix("|"), trimmed.allSatisfy({ "|-: ".contains($0) }) { return nil }
            if let heading = trimmed.firstRange(of: /^#{1,6}\s+/) { return String(trimmed[heading.upperBound...]) }
            if let bullet = trimmed.firstRange(of: /^[-*+]\s+/) { return "• " + trimmed[bullet.upperBound...] }
            if trimmed.hasPrefix(">") { return String(trimmed.dropFirst()).trimmingCharacters(in: .whitespaces) }
            return line
        }
        let plain = lines.joined(separator: "\n")
        let options = AttributedString.MarkdownParsingOptions(interpretedSyntax: .inlineOnlyPreservingWhitespace)
        return (try? AttributedString(markdown: plain, options: options)) ?? AttributedString(plain)
    }

    /// Marks a pushed payload (`WCSession.sendMessage` / `transferUserInfo`) apart from other user info.
    public static let kind = "shaft.watch.reply"

    public var dictionary: [String: Any] {
        // A watch app from before `silent` reads the text when `spoken` is empty, and skips a blank sentence.
        var out: [String: Any] = ["kind": Self.kind, "instance": instance, "text": text,
                                  "spoken": silent ? [" "] : spoken, "language": language]
        if let mid { out["mid"] = mid }
        if let cid { out["cid"] = cid }
        if let k { out["k"] = k }
        if isRead { out["read"] = true }
        if let voice { out["voice"] = voice }
        if let speed { out["speed"] = speed }
        if let failure { out["failure"] = failure }
        if let speech { out["speech"] = speech }
        if speechFollows { out["speechFollows"] = true }
        if silent { out["silent"] = true }
        if closesTalk { out["closesTalk"] = true }
        if let map { out["map"] = map.dictionary }
        return out
    }

    /// Fit both a pushed reply and the larger check answer, including the flag for clips that follow.
    /// Keep similar proportions of the displayed and spoken reply, which can differ because of Markdown.
    public func fittingMessage() -> WatchReplyPayload {
        func fits(_ reply: WatchReplyPayload) -> Bool {
            var sized = reply
            if sized.hasServerVoice && !sized.spoken.isEmpty { sized.speechFollows = true }
            let size = (try? PropertyListSerialization.data(fromPropertyList: WatchAnswer(reply: sized).dictionary,
                                                             format: .binary, options: 0))?.count
            return (size ?? .max) <= WatchSpeechClip.messageLimit
        }
        guard !fits(self) else { return self }
        if map != nil {
            var withoutMap = self
            withoutMap.map = nil
            if withoutMap.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                withoutMap.text = "There is a map in SHAFT on your iPhone."
            }
            return withoutMap.fittingMessage()
        }

        let suffix = "… The rest is in SHAFT on your iPhone."
        let textCount = text.count
        let sentenceCounts = spoken.map(\.count)
        let spokenCount = sentenceCounts.reduce(0, +)
        let length = max(textCount, spokenCount)
        // Search by character count, so even a single very long word or sentence can be shortened safely.
        var lower = 0
        var upper = length
        var best = self
        best.text = suffix
        best.spoken = []
        best.closesTalk = false                 // its goodbye is not among what is said
        best.speech = nil // Embedded clips may no longer match the shortened sentences.
        while lower <= upper {
            let count = lower + (upper - lower) / 2
            let fraction = length == 0 ? 0 : Double(count) / Double(length)
            var candidate = self
            candidate.text = Self.wordPrefix(text, count: Int(Double(textCount) * fraction)) + suffix
            candidate.spoken = []
            candidate.closesTalk = false
            candidate.speech = nil
            var remaining = Int(Double(spokenCount) * fraction)
            for (sentence, size) in zip(spoken, sentenceCounts) {
                guard remaining > 0 else { break }
                if size <= remaining {
                    candidate.spoken.append(sentence)
                    remaining -= size
                } else {
                    let prefix = Self.wordPrefix(sentence, count: remaining)
                    if !prefix.isEmpty { candidate.spoken.append(prefix) }
                    break
                }
            }
            if fits(candidate) {
                best = candidate
                lower = count + 1
            } else {
                upper = count - 1
            }
        }
        return best
    }

    private static func wordPrefix(_ text: String, count: Int) -> String {
        let prefix = text.prefix(count)
        if prefix.endIndex != text.endIndex, !text[prefix.endIndex].isWhitespace,
           let boundary = prefix.lastIndex(where: \.isWhitespace), boundary != prefix.startIndex {
            return prefix[..<boundary].trimmingCharacters(in: .whitespacesAndNewlines)
        }
        return prefix.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    public init?(_ dictionary: [String: Any]) {
        guard dictionary["kind"] as? String == Self.kind, let instance = dictionary["instance"] as? String,
              let text = dictionary["text"] as? String, let language = dictionary["language"] as? String
        else { return nil }
        self.instance = instance
        mid = dictionary["mid"] as? String
        cid = dictionary["cid"] as? String
        k = dictionary["k"] as? Int
        isRead = dictionary["read"] as? Bool ?? false
        self.text = text
        spoken = dictionary["spoken"] as? [String] ?? []
        self.language = language
        voice = dictionary["voice"] as? String
        speed = dictionary["speed"] as? Double
        failure = dictionary["failure"] as? String
        speech = dictionary["speech"] as? [Data]
        speechFollows = dictionary["speechFollows"] as? Bool ?? false
        silent = dictionary["silent"] as? Bool ?? false
        closesTalk = dictionary["closesTalk"] as? Bool ?? false
        map = (dictionary["map"] as? [String: Any]).flatMap(WatchMapPayload.decode)
    }
}

/// One sentence of a reply in the instance's server voice, pushed by the iPhone after the reply it belongs to
/// (`WatchReplyPayload.speechFollows`). An empty `audio` is a sentence the server could not say.
public struct WatchSpeechClip: Equatable, Sendable {
    public static let kind = "shaft.watch.speech"
    /// How long the answering device lets the server make one sentence (the first may wait for an engine to load).
    public static let firstRenderSeconds = 45
    public static let renderSeconds = 20
    /// How long the watch waits for a clip: the device's time to make it, and slack to carry it over.
    public static func wait(index: Int) -> Duration {
        .seconds((index == 0 ? firstRenderSeconds : renderSeconds) + 10)
    }
    /// Above this a clip's dictionary goes as a file (`transferFile`, `metadata` without `audio`): WatchConnectivity
    /// refuses larger messages and user info.
    public static let messageLimit = 60_000
    public var instance: String
    public var mid: String?
    public var index: Int
    /// AAC in an MPEG-4 container (`.m4a`).
    public var audio: Data

    public init(instance: String, mid: String?, index: Int, audio: Data) {
        self.instance = instance
        self.mid = mid
        self.index = index
        self.audio = audio
    }

    public var dictionary: [String: Any] {
        var out: [String: Any] = ["kind": Self.kind, "instance": instance, "index": index, "audio": audio]
        if let mid { out["mid"] = mid }
        return out
    }

    public init?(_ dictionary: [String: Any]) {
        guard dictionary["kind"] as? String == Self.kind, let instance = dictionary["instance"] as? String,
              let index = dictionary["index"] as? Int, index >= 0, let audio = dictionary["audio"] as? Data
        else { return nil }
        self.init(instance: instance, mid: dictionary["mid"] as? String, index: index, audio: audio)
    }

    /// The metadata of a clip sent as a file: everything but the audio, which is the file.
    public var fileMetadata: [String: Any] {
        var out = dictionary
        out["audio"] = nil
        return out
    }

    /// A clip sent as a file, from its metadata and the file's bytes.
    public init?(metadata: [String: Any], audio: Data) {
        var dictionary = metadata
        dictionary["audio"] = audio
        self.init(dictionary)
    }

    /// Whether the clip goes as a message or user info (else as a file).
    public var fitsAMessage: Bool {
        let size = (try? PropertyListSerialization.data(fromPropertyList: dictionary, format: .binary, options: 0))?.count
        return (size ?? .max) <= Self.messageLimit
    }
}

/// Metadata on the audio file the watch sends to the iPhone with `WCSession.transferFile`.
public struct WatchMeetingTransfer: Equatable, Sendable {
    public static let kind = "shaft.watch.meeting"
    public let name: String
    public let sidecar: Data

    public init(name: String, sidecar: Data) {
        self.name = name
        self.sidecar = sidecar
    }

    public var dictionary: [String: Any] {
        ["kind": Self.kind, "name": name, "sidecar": sidecar]
    }

    public init?(_ dictionary: [String: Any]) {
        guard dictionary["kind"] as? String == Self.kind, let name = dictionary["name"] as? String,
              Self.isAudioName(name), let sidecar = dictionary["sidecar"] as? Data else { return nil }
        self.init(name: name, sidecar: sidecar)
    }

    static func isAudioName(_ name: String) -> Bool {
        name.hasSuffix(".caf") && !name.hasPrefix(".") && !name.contains("..")
            && !name.contains("/") && !name.contains("\\") && !name.utf8.contains(0)
    }
}

/// The iPhone app saved the recording locally, or says why it could not. Only success releases the watch's copy.
public struct WatchMeetingReceipt: Equatable, Sendable {
    public static let kind = "shaft.watch.meeting.receipt"
    public let name: String
    public let error: String?

    public init(name: String, error: String? = nil) {
        self.name = name
        self.error = error
    }

    public var dictionary: [String: Any] {
        var out: [String: Any] = ["kind": Self.kind, "name": name]
        if let error { out["error"] = error }
        return out
    }

    public init?(_ dictionary: [String: Any]) {
        guard dictionary["kind"] as? String == Self.kind, let name = dictionary["name"] as? String,
              WatchMeetingTransfer.isAudioName(name) else { return nil }
        let error = dictionary["error"] as? String
        guard dictionary["error"] == nil || error != nil else { return nil }
        self.init(name: name, error: error)
    }
}
