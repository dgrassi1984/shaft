import Foundation

public struct DocEdit: Codable, Sendable, Equatable {
    public var state: String
    public var account: String
    public var title: String
    public var note: String
    public var url: URL
    public var changes: [Change]
    public var applied: String?
    public var said: String?

    public struct Change: Codable, Sendable, Equatable {
        public var tab: String
        public var before: String
        public var after: String
    }
}

public struct GoogleDocumentsState: Codable, Sendable, Equatable {
    public var state: String
    public var granted: [AccessResponse.DocGrant]?
    public var refused: [String]?
    public var error: String?
}
