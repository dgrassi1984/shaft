import Foundation

/// One JSON data line of the reply stream (§6.1). Payload fields depend on `type` and may be null.
public struct ChatStreamEvent: Codable, Sendable, Equatable {
    public var seq: Int
    public var type: Kind
    public var reply: String
    public var text: String?
    public var answer: Bool?
    public var phase: String?
    public var detail: String?
    public var name: String?
    public var ok: Bool?
    public var failure: String?
    /// The speech for an answer whose full text includes material for the screen.
    public var aloud: String?
    /// On `end`: the instance said goodbye and the conversation aloud is over once that was heard.
    public var closesTalk: Bool?

    public enum Kind: String, Codable, Sendable, CaseIterable {
        case draft, status, answer, end
        case stepEnd = "step_end"
        case toolStart = "tool_start"
        case toolEnd = "tool_end"
    }

    private enum CodingKeys: String, CodingKey {
        case seq, type, reply, text, answer, phase, detail, name, ok, failure, aloud, closesTalk
    }

    public func encode(to encoder: any Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(seq, forKey: .seq)
        try container.encode(type, forKey: .type)
        try container.encode(reply, forKey: .reply)
        // Encode the payload for this type, including null values supplied by the server.
        switch type {
        case .draft:
            try container.encode(text, forKey: .text)
        case .answer:
            try container.encode(text, forKey: .text)
            try container.encodeIfPresent(aloud, forKey: .aloud)
        case .stepEnd:
            try container.encode(answer, forKey: .answer)
        case .status:
            try container.encode(phase, forKey: .phase)
            try container.encode(detail, forKey: .detail)
        case .toolStart:
            try container.encode(name, forKey: .name)
        case .toolEnd:
            try container.encode(name, forKey: .name)
            try container.encode(ok, forKey: .ok)
        case .end:
            try container.encode(failure, forKey: .failure)
            try container.encodeIfPresent(closesTalk, forKey: .closesTalk)
        }
    }
}

/// The instance's chosen voices, proposals and device inventories (§17).
public struct VoicesResponse: Codable, Sendable, Equatable {
    public var voices: [String: Voice?]
    public var proposals: [Proposal]
    public var available: [String: [AvailableVoice]]
    /// How fast this instance speaks on every device (§17): 1 is normal, 0.5…2. Nil from a server older than it.
    public var speed: Double?
    public var emotion: Emotion?
    /// The instance is told how the operator says things (pauses, pitch, stress). Nil from a server older than it.
    public var hearsManner: Bool?

    public struct Emotion: Codable, Sendable, Equatable {
        public var on: Bool
        public var available: Bool
    }

    public struct Voice: Codable, Sendable, Equatable {
        public var identifier: String
        public var name: String
        public var by: String
        public var ts: Date
    }

    public struct Proposal: Codable, Sendable, Equatable {
        public var id: String
        public var language: String
        public var identifier: String
        public var name: String
        public var why: String
        public var ts: Date
        public var state: String
    }

    public struct AvailableVoice: Codable, Sendable, Equatable {
        public var identifier: String
        public var name: String
        public var language: String
        public var quality: String
        public var emotion: Bool?
    }
}
