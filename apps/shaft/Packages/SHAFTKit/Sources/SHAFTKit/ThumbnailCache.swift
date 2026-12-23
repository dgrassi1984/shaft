import CryptoKit
import Foundation
import Synchronization

/// Discardable images from one server. Keep the last rendering even when its version is out of date.
public final class ThumbnailCache: Sendable {
    public static let renderRevision = 1

    private struct Entry: Codable {
        let data: Data
        let version: String
        let revision: Int
        let checksum: Data
    }

    private static let queue = DispatchQueue(label: "SHAFT.ThumbnailCache", qos: .utility)
    private let invalidated = Mutex(false)
    private let root: URL
    private let directory: URL
    private let limit: Int
    public var isValid: Bool { !invalidated.withLock { $0 } }

    public init(root: URL, origin: URL, limit: Int = 60_000_000) {
        self.root = root
        directory = root.appending(path: Self.digest(LocalFiles.serverOrigin(origin)))
        self.limit = limit
    }

    public static func standard(origin: URL) throws -> ThumbnailCache {
        let caches = try FileManager.default.url(for: .cachesDirectory, in: .userDomainMask,
                                                appropriateFor: nil, create: false)
        return ThumbnailCache(root: caches.appending(path: "SHAFT/Thumbnails"), origin: origin)
    }

    private static func digest(_ key: String) -> String {
        SHA256.hash(data: Data(key.utf8)).map { String(format: "%02x", $0) }.joined()
    }

    private func location(_ id: String, dark: Bool) -> URL {
        directory.appending(path: Self.digest("\(dark)\n\(id)"))
    }

    private func work<T: Sendable>(_ operation: @escaping @Sendable () -> T) async -> T {
        await withCheckedContinuation { continuation in
            Self.queue.async { continuation.resume(returning: operation()) }
        }
    }

    public func load(id: String, version: String, dark: Bool) async -> (data: Data, current: Bool)? {
        await work {
            guard self.isValid else { return nil }
            let url = self.location(id, dark: dark)
            do {
                let entry = try PropertyListDecoder().decode(Entry.self, from: Data(contentsOf: url))
                guard entry.checksum == Data(SHA256.hash(data: entry.data)) else {
                    throw CocoaError(.fileReadCorruptFile)
                }
                try? FileManager.default.setAttributes([.modificationDate: Date()], ofItemAtPath: url.path)
                return (entry.data, entry.version == version && entry.revision == Self.renderRevision)
            } catch {
                try? FileManager.default.removeItem(at: url)
                return nil
            }
        }
    }

    public func store(_ data: Data, id: String, version: String, dark: Bool) async {
        guard !Task.isCancelled else { return }
        await work {
            guard self.isValid else { return }
            do {
                try FileManager.default.createDirectory(at: self.directory, withIntermediateDirectories: true)
                let entry = Entry(data: data, version: version, revision: Self.renderRevision,
                                  checksum: Data(SHA256.hash(data: data)))
                let bytes = try PropertyListEncoder().encode(entry)
                #if os(iOS)
                try bytes.write(to: self.location(id, dark: dark), options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
                #else
                try bytes.write(to: self.location(id, dark: dark), options: .atomic)
                #endif
                self.prune()
            } catch {
                // A failed cache write is harmless.
            }
        }
    }

    public func removeAll() async {
        await work {
            guard self.isValid else { return }
            try? FileManager.default.removeItem(at: self.directory)
        }
    }

    /// The pairing ended; even requests still finishing cannot repopulate its cache.
    func invalidate() {
        invalidated.withLock { $0 = true }
        Self.queue.async { try? FileManager.default.removeItem(at: self.directory) }
    }

    private func prune() {
        let manager = FileManager.default
        let keys: Set<URLResourceKey> = [.contentModificationDateKey, .fileSizeKey, .isRegularFileKey]
        let files = manager.enumerator(at: root, includingPropertiesForKeys: Array(keys))?
            .compactMap { $0 as? URL } ?? []
        let entries = files.compactMap { url -> (URL, Date, Int)? in
            guard let values = try? url.resourceValues(forKeys: keys), values.isRegularFile == true,
                  let modified = values.contentModificationDate, let size = values.fileSize else { return nil }
            return (url, modified, size)
        }.sorted { $0.1 < $1.1 }
        var retained = entries.reduce(0) { $0 + $1.2 }
        for (url, _, size) in entries where retained > limit {
            if (try? manager.removeItem(at: url)) != nil { retained -= size }
        }
    }
}
