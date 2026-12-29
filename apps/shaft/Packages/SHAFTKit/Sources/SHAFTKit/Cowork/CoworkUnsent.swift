import Foundation
import Observation

/// The live request and requests awaiting the server's acknowledgement.
@MainActor @Observable
public final class CoworkUnsent {
    public static let cutOffLine = "[Cut off here: the microphone was interrupted. The rest may follow.]"

    public struct Item: Codable, Equatable, Identifiable, Sendable {
        public let id: String
        public var text: String
        public let instance: String
        public let language: VoiceLanguage
        public let started: Date
        private let server: String
        private let device: String

        private enum CodingKeys: String, CodingKey {
            case id = "mid"
            case text, instance, language, started, server, device
        }

        public init(text: String, instance: String, language: VoiceLanguage, credential: ServerCredential) {
            id = OutgoingMessage.newMid()
            self.text = text
            self.instance = instance
            self.language = language
            started = Date()
            server = LocalFiles.serverOrigin(credential.baseURL)
            device = credential.device
        }

        public func matches(_ credential: ServerCredential) -> Bool {
            server == LocalFiles.serverOrigin(credential.baseURL) && device == credential.device
        }
    }

    public private(set) var items: [Item] = []
    public private(set) var storageError = false
    public var needsFlushRetry: Bool { storageError && dirty && readable && file != nil }
    private let file: URL?
    private var readable = true
    private var dirty = false
    private var lastWrite: ContinuousClock.Instant?
    private var trailing: Task<Void, Never>?

    public init(file: URL?) {
        self.file = file
        guard let file else { return }
        let data: Data
        do {
            data = try Data(contentsOf: file)
        } catch let error as CocoaError where error.code == .fileReadNoSuchFile {
            // The first request creates the file.
            return
        } catch {
            readable = false
            storageError = true
            return
        }
        do {
            items = try JSONDecoder().decode([Item].self, from: data)
        } catch {
            storageError = true
            let backup = file.appendingPathExtension("corrupt-\(UUID().uuidString)")
            do {
                try FileManager.default.moveItem(at: file, to: backup)
            } catch {
                readable = false
            }
        }
    }

    public func put(_ item: Item, immediately: Bool = false) {
        if let index = items.firstIndex(where: { $0.id == item.id }) {
            if items[index] != item { items[index] = item; dirty = true }
        } else {
            items.append(item)
            dirty = true
        }
        guard dirty else { return }
        if immediately || lastWrite.map({ ContinuousClock.now - $0 >= .seconds(1) }) != false {
            flush()
        } else if trailing == nil, let lastWrite {
            trailing = Task { [weak self] in
                do { try await Task.sleep(until: lastWrite + .seconds(1), clock: ContinuousClock()) }
                catch { return }
                self?.flush()
            }
        }
    }

    public func remove(_ id: String) {
        guard items.contains(where: { $0.id == id }) else { return }
        items.removeAll { $0.id == id }
        dirty = true
        flush()
    }

    public func flush() {
        trailing?.cancel()
        trailing = nil
        guard dirty, let file, readable else { return }
        lastWrite = .now
        do {
            let manager = FileManager.default
            let folder = file.deletingLastPathComponent()
            try manager.createDirectory(at: folder, withIntermediateDirectories: true)
            let temporary = folder.appending(path: ".cowork-\(UUID().uuidString)")
            defer { try? manager.removeItem(at: temporary) }
            guard manager.createFile(atPath: temporary.path, contents: nil, attributes: [.posixPermissions: 0o600]) else {
                throw CocoaError(.fileWriteUnknown)
            }
            try JSONEncoder().encode(items).write(to: temporary)
            // Rename within the same directory: the private mode is in place before any words are written.
            guard rename(temporary.path, file.path) == 0 else {
                throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO)
            }
            dirty = false
            storageError = false
        } catch {
            storageError = true
        }
    }
}
