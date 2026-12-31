import Foundation

/// A card whose answer is a file (for example `kind: "marks"` to sign or annotate a PDF).
/// `state`, `kind` and `purpose` stay plain strings so an unknown value from a newer server decodes cleanly.
public struct FileRequest: Codable, Sendable, Equatable {
    public var state: String
    public var kind: String
    public var purpose: String?
    public var note: String
    public var name: String
    public var pageCount: Int?
    public var pages: [Int]?
    public var sha256: String?
    public var urlIndex: Int?
    public var returned: String?
    public var signed: Bool?
    public var said: String?
    /// Asked in the reply to a spoken message.
    public var aloud: Bool?

    public init(state: String, kind: String, purpose: String? = nil, note: String = "", name: String = "",
                pageCount: Int? = nil, pages: [Int]? = nil, sha256: String? = nil, urlIndex: Int? = nil,
                returned: String? = nil, signed: Bool? = nil, said: String? = nil, aloud: Bool? = nil) {
        self.state = state
        self.kind = kind
        self.purpose = purpose
        self.note = note
        self.name = name
        self.pageCount = pageCount
        self.pages = pages
        self.sha256 = sha256
        self.urlIndex = urlIndex
        self.returned = returned
        self.signed = signed
        self.said = said
        self.aloud = aloud
    }

    private enum CodingKeys: String, CodingKey {
        case state, kind, purpose, note, name, pageCount, pages, sha256, urlIndex, returned, signed, said, aloud
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        state = try c.decodeIfPresent(String.self, forKey: .state) ?? ""
        kind = try c.decodeIfPresent(String.self, forKey: .kind) ?? ""
        purpose = try c.decodeIfPresent(String.self, forKey: .purpose)
        note = try c.decodeIfPresent(String.self, forKey: .note) ?? ""
        name = try c.decodeIfPresent(String.self, forKey: .name) ?? ""
        pageCount = try c.decodeIfPresent(Int.self, forKey: .pageCount)
        pages = try c.decodeIfPresent([Int].self, forKey: .pages)
        sha256 = try c.decodeIfPresent(String.self, forKey: .sha256)
        urlIndex = try c.decodeIfPresent(Int.self, forKey: .urlIndex)
        returned = try c.decodeIfPresent(String.self, forKey: .returned)
        signed = try c.decodeIfPresent(Bool.self, forKey: .signed)
        said = try c.decodeIfPresent(String.self, forKey: .said)
        aloud = try c.decodeIfPresent(Bool.self, forKey: .aloud)
    }
}

/// A pending camera instruction from the conversation being spoken. One from a cycle, or from the reply to a typed
/// message, stays on its card.
public struct TalkPhotoRequest: Equatable, Sendable {
    public let file: String
    public let instruction: String

    public init?(item: FeedItem, since: Date) {
        guard case .sent(let message) = item, message.ts >= since, message.fileRequest?.aloud == true else { return nil }
        self.init(answerable: item)
    }

    /// Any photo request still open, wherever it was asked.
    init?(answerable item: FeedItem) {
        guard case .sent(let message) = item, message.kind == "question", message.open, message.answer == nil, let file = message.file, !file.isEmpty,
              let request = message.fileRequest, request.kind == "photo", request.state == "pending",
              let instruction = request.purpose, !instruction.isEmpty else { return nil }
        self.file = file
        self.instruction = instruction
    }

    /// Where a talk's own requests begin, on the server's clock: the newest second the chat showed when it opened. A
    /// request of that same second can be new, so the ones already there are told by their file (`shown`).
    /// Nil when no feed had come yet.
    public static func start(in feed: Feed?) -> Date? {
        guard let content = feed?.content else { return nil }
        return content.items.compactMap(\.ts).max() ?? .distantPast
    }

    public static func shown(in feed: Feed?) -> [String] {
        (feed?.content?.items ?? []).compactMap { TalkPhotoRequest(answerable: $0)?.file }
    }
}
