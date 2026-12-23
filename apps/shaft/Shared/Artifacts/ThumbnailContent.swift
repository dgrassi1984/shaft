import SHAFTKit

enum ThumbnailContent {
    /// Keep a whole line where possible, including when a single line exceeds the limit.
    static func document(_ text: String, limit: Int = 3000) -> String {
        let body = AgentMarkdown.documentBody(text)
        let prefix = body.prefix(limit)
        guard prefix.endIndex != body.endIndex, !body[prefix.endIndex].isNewline,
              let newline = prefix.lastIndex(where: \.isNewline), newline != prefix.startIndex else {
            return String(prefix)
        }
        return String(prefix[..<newline])
    }

    /// A preview has only a reader. Even a page that asks to write gets the state as read.
    @MainActor static func state(_ request: ArtifactStateRequest, read: @MainActor () async throws -> String) async throws -> String {
        try await read()
    }
}
