import CryptoKit
import Foundation
import Synchronization

/// Discardable responses from one server. A serial queue keeps file operations off the main actor.
public final class ResponseCache: Sendable {
    private struct Entry: Codable {
        let data: Data
        let etag: String?
        let checksum: Data
        let feedStamp: String?
    }

    private let invalidated = Mutex(false)
    private let directory: URL
    private static let queue = DispatchQueue(label: "SHAFT.ResponseCache", qos: .userInitiated)      // a screen waits for a read

    public init(directory: URL) {
        self.directory = directory
        Self.queue.async { self.prune() }
    }

    public static func standard(origin: URL) throws -> ResponseCache {
        let caches = try FileManager.default.url(for: .cachesDirectory, in: .userDomainMask,
                                                appropriateFor: nil, create: false)
        let build = Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String ?? "0"
        return versioned(root: caches.appending(path: folder(bundle: Bundle.main.bundleIdentifier)), build: build, origin: origin)
    }

    /// A development build (`dev.`…) keeps its own: on the Mac both share ~/Library/Caches, and each start of a test
    /// build removed what the installed app had kept, as another build's.
    static func folder(bundle: String?) -> String {
        guard let bundle, bundle.hasPrefix("dev.") else { return "SHAFT/Responses" }
        return "SHAFT/\(bundle)/Responses"
    }

    /// One folder per build of the app, the other builds' removed: a feed is kept as this build decoded it, so one an
    /// older build kept would lack what that build did not know, and the server would confirm it as unchanged.
    static func versioned(root: URL, build: String, origin: URL) -> ResponseCache {
        let mine = root.appending(path: digest(build))
        queue.async {
            let others = (try? FileManager.default.contentsOfDirectory(at: root, includingPropertiesForKeys: nil)) ?? []
            for folder in others where folder.lastPathComponent != mine.lastPathComponent {
                try? FileManager.default.removeItem(at: folder)
            }
        }
        return ResponseCache(directory: mine.appending(path: digest(LocalFiles.serverOrigin(origin))))
    }

    private static func digest(_ key: String) -> String {
        SHA256.hash(data: Data(key.utf8)).map { String(format: "%02x", $0) }.joined()
    }

    private func location(_ key: String) -> URL {
        directory.appending(path: Self.digest(key))
    }

    private func work<T: Sendable>(_ operation: @escaping @Sendable () -> T) async -> T {
        await withCheckedContinuation { continuation in
            Self.queue.async { continuation.resume(returning: operation()) }
        }
    }

    public func store(_ data: Data, etag: String?, for key: String) async {
        await store(data, etag: etag, feedStamp: nil, for: key)
    }

    /// The observed sidebar timestamps travel with the feed, so prefetch can skip unchanged rows.
    func store(_ data: Data, etag: String?, feedStamp: String?, for key: String) async {
        guard !Task.isCancelled else { return }
        await work {
            guard !self.invalidated.withLock({ $0 }) else { return }
            do {
                try FileManager.default.createDirectory(at: self.directory, withIntermediateDirectories: true)
                let entry = Entry(data: data, etag: etag, checksum: Data(SHA256.hash(data: data)), feedStamp: feedStamp)
                let bytes = try PropertyListEncoder().encode(entry)
                #if os(iOS)
                try bytes.write(to: self.location(key), options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
                #else
                try bytes.write(to: self.location(key), options: .atomic)
                #endif
            } catch {
                // A failed cache write is harmless.
            }
        }
    }

    public func load(_ key: String) async -> (data: Data, etag: String?)? {
        await work {
            guard let entry = self.read(key) else { return nil }
            return (entry.data, entry.etag)
        }
    }

    /// Decode and, on failure, remove this same entry before another write can replace it.
    func decoded<T: Decodable & Sendable>(
        _ key: String, as: T.Type
    ) async -> (value: T, etag: String?, feedStamp: String?)? {
        await work {
            guard let entry = self.read(key) else { return nil }
            do {
                return (try SHAFTJSON.decoder().decode(T.self, from: entry.data), entry.etag, entry.feedStamp)
            } catch {
                try? FileManager.default.removeItem(at: self.location(key))
                return nil
            }
        }
    }

    private func read(_ key: String) -> Entry? {
        guard !invalidated.withLock({ $0 }) else { return nil }
        let url = location(key)
        do {
            let entry = try PropertyListDecoder().decode(Entry.self, from: Data(contentsOf: url))
            guard entry.checksum == Data(SHA256.hash(data: entry.data)) else {
                throw CocoaError(.fileReadCorruptFile)
            }
            return entry
        } catch {
            try? FileManager.default.removeItem(at: url)
            return nil
        }
    }

    public func remove(_ key: String) async {
        await work {
            guard !self.invalidated.withLock({ $0 }) else { return }
            try? FileManager.default.removeItem(at: self.location(key))
        }
    }

    public func removeAll() async {
        await work {
            guard !self.invalidated.withLock({ $0 }) else { return }
            try? FileManager.default.removeItem(at: self.directory)
        }
    }

    /// End this pairing's cache lifetime, including writes from requests still finishing.
    func invalidate() {
        invalidated.withLock { $0 = true }
        Self.queue.async { try? FileManager.default.removeItem(at: self.directory) }
    }

    private func prune() {
        let manager = FileManager.default
        let keys: Set<URLResourceKey> = [.contentModificationDateKey, .fileSizeKey]
        let files = (try? manager.contentsOfDirectory(at: directory, includingPropertiesForKeys: Array(keys))) ?? []
        let cutoff = Date().addingTimeInterval(-30 * 24 * 60 * 60)
        let entries = files.compactMap { url -> (URL, Date, Int)? in
            guard let values = try? url.resourceValues(forKeys: keys),
                  let modified = values.contentModificationDate, let size = values.fileSize else { return nil }
            return (url, modified, size)
        }.sorted { $0.1 > $1.1 }
        var retained = entries.reduce(0) { $0 + $1.2 }
        for (url, modified, size) in entries.reversed() where modified < cutoff || retained > 40_000_000 {
            try? manager.removeItem(at: url)
            retained -= size
        }
    }
}
