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

    public init(state: String, kind: String, purpose: String? = nil, note: String = "", name: String = "",
                pageCount: Int? = nil, pages: [Int]? = nil, sha256: String? = nil, urlIndex: Int? = nil,
                returned: String? = nil, signed: Bool? = nil, said: String? = nil) {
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
    }

    private enum CodingKeys: String, CodingKey {
        case state, kind, purpose, note, name, pageCount, pages, sha256, urlIndex, returned, signed, said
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
    }
}

/// A pending camera instruction in the conversation being spoken.
public struct TalkPhotoRequest: Equatable, Sendable {
    public let file: String
    public let instruction: String

    public init?(item: FeedItem, since: Date) {
        guard case .sent(let message) = item, message.kind == "question", message.ts >= since,
              message.open, message.answer == nil, let file = message.file, !file.isEmpty,
              let request = message.fileRequest, request.kind == "photo", request.state == "pending",
              let instruction = request.purpose, !instruction.isEmpty else { return nil }
        self.file = file
        self.instruction = instruction
    }

    /// Where a talk's own requests begin, on the server's clock: with the reply already running when Talk opened, else
    /// after what the chat showed then. Nil when no feed had come yet.
    public static func start(in feed: Feed?) -> Date? {
        guard let feed, let content = feed.content else { return nil }
        return feed.reply?.started ?? content.items.compactMap(\.ts).max()?.addingTimeInterval(0.001) ?? .distantPast
    }
}
