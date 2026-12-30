import Foundation

public struct MailPreview: Decodable, Sendable {
    public let account: String
    public let address: String
    public let thread: String
    public let url: URL
    public let subject: String
    public let target: String
    public let omitted: Int
    public let messages: [MailPreviewMessage]
}

public struct MailPreviewMessage: Decodable, Sendable, Identifiable {
    public struct Sender: Decodable, Sendable {
        public let name: String
        public let address: String
    }

    public struct Attachment: Decodable, Sendable {
        public let name: String
        public let type: String
        public let size: Int
    }

    public let id: String
    public let from: Sender
    public let to: String
    public let cc: String
    public let date: Date
    public let mine: Bool
    public let snippet: String
    public let html: String?
    public let text: String?
    public let styled: Bool
    public let remoteImages: Bool
    public let cut: Bool
    public let attachments: [Attachment]
}

extension APIError {
    public var lacksMailPreview: Bool {
        status == 405 || (status == 404 && code != "not_found")
    }
}

/// Brief previews live only here. Opening the sheet always makes a fresh request.
@MainActor
public final class MailPreviewCache {
    public static let shared = MailPreviewCache()

    private struct Key: Hashable {
        let instance: String
        let url: URL
    }

    private struct Entry {
        let preview: MailPreview
        let expires: ContinuousClock.Instant
    }

    private var entries: [Key: Entry] = [:]
    private var credential: ServerCredential?
    private var generation = UUID()

    private init() {}

    public func updatePairing(_ credential: ServerCredential?) {
        guard self.credential != credential else { return }
        entries.removeAll()
        self.credential = credential
        generation = UUID()
    }

    public func brief(_ instance: String, url: URL, client: APIClient) async throws -> MailPreview {
        try Task.checkCancellation()
        updatePairing(client.credential)
        let key = Key(instance: instance, url: url)
        let now = ContinuousClock.now
        entries = entries.filter { $0.value.expires > now }
        if let entry = entries[key] { return entry.preview }

        let generation = generation
        let preview = try await client.mailPreview(instance, url: url, brief: true)
        try Task.checkCancellation()
        guard self.generation == generation else { throw CancellationError() }
        if entries.count >= 128, let oldest = entries.min(by: { $0.value.expires < $1.value.expires }) {
            entries.removeValue(forKey: oldest.key)
        }
        entries[key] = Entry(preview: preview, expires: .now.advanced(by: .seconds(180)))
        return preview
    }
}
