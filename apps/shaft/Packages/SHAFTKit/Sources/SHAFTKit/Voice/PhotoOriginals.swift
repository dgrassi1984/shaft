import CryptoKit
import Foundation
import os

/// Sends the original after the light photo's message is accepted. A file and its sidecar survive the app.
@MainActor
public final class PhotoOriginals: NSObject {
    nonisolated static let log = Logger(subsystem: "SHAFT", category: "PhotoOriginals")
    private static let lifetime: TimeInterval = 3 * 24 * 60 * 60
    private static let limit = 20

    private struct Entry: Codable {
        let pairing: Data
        let instance: String
        let mid: String
        let index: Int
        let length: Int
        let created: Date
        var retryAt: Date?
        var failures: Int?
    }

    private let folder: URL
    private let configuration: URLSessionConfiguration
    let holdAwake: @MainActor () -> (() -> Void)?
    private lazy var session = URLSession(configuration: configuration, delegate: self, delegateQueue: .main)
    private var client: APIClient?
    private var pairing: Data?
    private var hasContext = false
    private var scan: Task<Void, Never>?
    private var scanAgain = false
    private var retry: Task<Void, Never>?
    private var ignoredCompletions: Set<Int> = []
    private var eventsDelivered = false
    private var waitingForEvents: CheckedContinuation<Void, Never>?
    var now: () -> Date = { .now }

    public static func background(identifier: String) -> URLSessionConfiguration {
        let configuration = URLSessionConfiguration.background(withIdentifier: identifier)
        configuration.sessionSendsLaunchEvents = true
        configuration.isDiscretionary = false
        configuration.httpMaximumConnectionsPerHost = 1
        configuration.timeoutIntervalForResource = lifetime
        return configuration
    }

    public init(configuration: URLSessionConfiguration,
                folder: URL = URL.applicationSupportDirectory.appending(path: "SHAFT/PhotoOriginals", directoryHint: .isDirectory),
                holdAwake: @escaping @MainActor () -> (() -> Void)? = { nil }) {
        self.configuration = configuration
        self.folder = folder
        self.holdAwake = holdAwake
        super.init()
    }

    /// Reconcile both the disk queue and the tasks iOS already owns. Nil clears the queue on unpair.
    public func resume(client: APIClient?) {
        self.client = client
        pairing = client.map { Self.pairingKey($0.credential) }
        hasContext = true
        requestScan()
    }

    func enqueue(_ file: URL, client: APIClient, instance: String, mid: String, index: Int) {
        let key = Self.pairingKey(client.credential)
        guard key == pairing else { return }
        guard files().filter({ $0.pathExtension == "json" }).count < Self.limit else {
            Self.log.notice("Voice photo original queue is full")
            return
        }
        let id = UUID()
        do {
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            var directory = folder
            var values = URLResourceValues()
            values.isExcludedFromBackup = true
            try directory.setResourceValues(values)
            let length = try file.resourceValues(forKeys: [.fileSizeKey]).fileSize ?? 0
            let entry = Entry(pairing: key, instance: instance, mid: mid, index: index, length: length, created: now())
            try FileManager.default.moveItem(at: file, to: jpeg(id))
            try save(entry, id)
        } catch {
            drop(id)
            Self.log.error("Could not save a voice photo original for upload")
            return
        }
        requestScan()
    }

    /// Keep a pairing fingerprint on disk. The request bearer comes from the current client.
    private static func pairingKey(_ credential: ServerCredential) -> Data {
        Data(SHA256.hash(data: Data("\(credential.baseURL.absoluteString)\n\(credential.bearer)".utf8)))
    }

    nonisolated static func write(_ data: Data, to file: URL) throws {
        #if os(iOS)
        try data.write(to: file, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
        #else
        try data.write(to: file, options: .atomic)
        #endif
    }

    private func jpeg(_ id: UUID) -> URL { folder.appending(path: id.uuidString + ".jpg") }
    private func sidecar(_ id: UUID) -> URL { folder.appending(path: id.uuidString + ".json") }

    private func files() -> [URL] {
        (try? FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil)) ?? []
    }

    private func save(_ entry: Entry, _ id: UUID) throws {
        try Self.write(JSONEncoder().encode(entry), to: sidecar(id))
    }

    private func load(_ id: UUID) -> Entry? {
        guard let data = try? Data(contentsOf: sidecar(id)) else { return nil }
        return try? JSONDecoder().decode(Entry.self, from: data)
    }

    private func drop(_ id: UUID) {
        try? FileManager.default.removeItem(at: sidecar(id))
        try? FileManager.default.removeItem(at: jpeg(id))
    }

    private func requestScan() {
        guard hasContext else { return }
        scanAgain = true
        guard scan == nil else { return }
        let release = holdAwake()
        scan = Task {
            defer { release?() }
            while scanAgain {
                scanAgain = false
                reconcile(await session.allTasks)
            }
            scan = nil
        }
    }

    private func reconcile(_ tasks: [URLSessionTask]) {
        retry?.cancel()
        retry = nil
        let date = now()
        var entries: [UUID: Entry] = [:]
        let ids = Set(files().compactMap { UUID(uuidString: $0.deletingPathExtension().lastPathComponent) })
        for id in ids {
            // A crash between moving the JPEG and saving its sidecar can leave a body with no destination.
            guard let entry = load(id), entry.pairing == pairing,
                  date.timeIntervalSince(entry.created) < Self.lifetime,
                  FileManager.default.fileExists(atPath: jpeg(id).path) else {
                drop(id)
                continue
            }
            entries[id] = entry
        }

        var uploading: UUID?
        for task in tasks where task.state == .running || task.state == .suspended {
            guard let label = task.taskDescription, let id = UUID(uuidString: label),
                  let request = task.originalRequest, let client,
                  client.sends(request),
                  request.url.map(LocalFiles.serverOrigin) == LocalFiles.serverOrigin(client.credential.baseURL) else {
                if let label = task.taskDescription, let id = UUID(uuidString: label) {
                    entries[id] = nil
                    drop(id)
                }
                task.cancel()
                continue
            }
            guard entries[id] != nil, uploading == nil, !Self.givesWay(id, in: entries, at: date) else {
                ignoredCompletions.insert(task.taskIdentifier)
                task.cancel()
                continue
            }
            uploading = id
            if task.state == .suspended { task.resume() }
        }

        guard uploading == nil, let client,
              let next = entries.min(by: {
                  ($0.value.retryAt ?? $0.value.created) < ($1.value.retryAt ?? $1.value.created)
              }) else { return }
        let entry = next.value
        if let retryAt = entry.retryAt, retryAt > date, configuration.identifier == nil {
            // earliestBeginDate only schedules background tasks. Test sessions use an in-process delay.
            retry = Task { [weak self] in
                do { try await Task.sleep(for: .seconds(retryAt.timeIntervalSince(date))) } catch { return }
                self?.requestScan()
            }
            return
        }
        var request = client.makeRequest("PUT", "/app/v1/chat/\(entry.instance)/photo-original", query: [
            URLQueryItem(name: "mid", value: entry.mid), URLQueryItem(name: "j", value: String(entry.index))
        ])
        request.setValue("image/jpeg", forHTTPHeaderField: "Content-Type")
        request.setValue(String(entry.length), forHTTPHeaderField: "Content-Length")
        // The system can read the file after the app exits. A body in memory would stop with the app.
        let task = session.uploadTask(with: request, fromFile: jpeg(next.key))
        task.taskDescription = next.key.uuidString
        if configuration.identifier != nil { task.earliestBeginDate = entry.retryAt }
        task.resume()
    }

    /// iOS keeps a task that waits for its next try, and that wait can be an hour: a photo that is ready goes first.
    private static func givesWay(_ id: UUID, in entries: [UUID: Entry], at date: Date) -> Bool {
        guard let retryAt = entries[id]?.retryAt, retryAt > date else { return false }
        return entries.values.contains { ($0.retryAt ?? $0.created) <= date }
    }

    private func ended(_ task: URLSessionTask, error: (any Error)?) {
        if ignoredCompletions.remove(task.taskIdentifier) != nil { return }
        guard let label = task.taskDescription, let id = UUID(uuidString: label), var entry = load(id) else { return }
        let status = (task.response as? HTTPURLResponse)?.statusCode ?? 0
        switch status {
        case 200, 404:
            drop(id)
        case 400, 409, 413:
            Self.log.notice("Voice photo original refused (HTTP \(status))")
            drop(id)
        case 0, 408, 425, 429, 500...599:
            guard scheduleRetry(&entry, id) else { return }
        case _ where error != nil:
            guard scheduleRetry(&entry, id) else { return }
        default:
            Self.log.notice("Voice photo original refused (HTTP \(status))")
            drop(id)
        }
        requestScan()
    }

    private func scheduleRetry(_ entry: inout Entry, _ id: UUID) -> Bool {
        do {
            Self.log.notice("Voice photo original upload will retry")
            // Each try sends the whole photo again, so wait longer each time: a minute, two, four, up to an hour.
            let failures = entry.failures ?? 0
            entry.failures = failures + 1
            entry.retryAt = now().addingTimeInterval(min(60 * pow(2, Double(min(failures, 6))), 60 * 60))
            try save(entry, id)
            return true
        } catch {
            Self.log.error("Could not save the voice photo original retry")
            return false
        }
    }

    /// Reattach under the same identifier and finish handling the delivered events before UIKit suspends the app.
    public func deliverEvents() async {
        _ = session
        if !eventsDelivered {
            await withCheckedContinuation { waitingForEvents = $0 }
        }
        eventsDelivered = false
        await scan?.value
    }
}

// URLSession calls these on its main delegate queue. Reporting body progress can stop background uploads on suspension.
extension PhotoOriginals: URLSessionTaskDelegate {
    public nonisolated func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: (any Error)?) {
        MainActor.assumeIsolated { ended(task, error: error) }
    }

    public nonisolated func urlSessionDidFinishEvents(forBackgroundURLSession session: URLSession) {
        MainActor.assumeIsolated {
            eventsDelivered = true
            waitingForEvents?.resume()
            waitingForEvents = nil
        }
    }
}
