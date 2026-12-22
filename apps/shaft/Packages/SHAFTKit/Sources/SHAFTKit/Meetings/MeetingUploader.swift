import CryptoKit
import Foundation
import Observation

/// Uploads a finalized recording. If its audio changes, the new fingerprint starts a new upload.
@MainActor @Observable
public final class MeetingUploader {
    public enum State: Sendable, Equatable {
        case idle
        case creating
        case uploading(Double)
        case finishing
        case done(String)
        case failed(String)
    }

    public private(set) var state: State = .idle
    public private(set) var bytesSent = 0
    public private(set) var totalBytes = 0
    /// The last request failed and is tried again: nothing is getting through.
    public private(set) var waiting = false

    private let client: APIClient
    private let audioURL: URL
    private let transfer: MeetingTransfer?
    @ObservationIgnored var waitForDirectTimeout: @MainActor (Duration) async throws -> Void = { try await Task.sleep(for: $0) }
    /// How long a chunk may go without moving (s) before its connection counts as dead and it is sent again. On a slow
    /// network the last half megabyte waits in the system's buffers, which looks the same: so it follows how long chunks take.
    private var patience = MeetingUploader.leastPatience
    private static let leastPatience: TimeInterval = 30
    private static let mostPatience: TimeInterval = 240
    private static var activeRecordings: Set<URL> = []

    private struct UploadRecord: Codable {
        var clientId: UUID?
        var meetingId: String?
        let size: Int
        let sha256: String
        var chunkSize: Int?
        var finishedAt: Date? = nil
    }

    private enum LocalError: LocalizedError {
        case audioChanged
        case invalidChunkSize
        case invalidRecord

        var errorDescription: String? {
            switch self {
            case .audioChanged: "The audio file changed since the upload started."
            case .invalidChunkSize: "The server reported an invalid or different meeting chunk size."
            case .invalidRecord: "The saved meeting upload record is incomplete."
            }
        }
    }

    /// With `transfer` (iPhone and iPad) the chunks keep going while the app is suspended; without it they always go from here.
    public init(client: APIClient, audioURL: URL, transfer: MeetingTransfer? = nil) {
        self.client = client
        self.transfer = transfer
        self.audioURL = audioURL.standardizedFileURL
    }

    /// Cancel the task to pause. Calling upload again consults the server for the saved chunk indices.
    /// Optional raw sidecar JSON overrides the sidecar in the create request.
    public func upload(_ create: MeetingCreate, sidecarJSON: Data? = nil) async {
        guard Self.activeRecordings.insert(audioURL).inserted else { return }
        defer {
            Self.activeRecordings.remove(audioURL)
            waiting = false
        }
        do {
            var delay = 1
            for attempt in 1...3 {
                bytesSent = 0
                totalBytes = 0
                state = .creating
                do {
                    try await runUpload(create, sidecarJSON: sidecarJSON)
                    return
                } catch LocalError.audioChanged where attempt < 3 {
                    try await Self.backoff(&delay)
                }
            }
        } catch {
            if Task.isCancelled || APIError.isCancellation(error) {
                state = .idle
            } else {
                state = .failed(error.localizedDescription)
            }
        }
    }

    private func runUpload(_ create: MeetingCreate, sidecarJSON: Data?) async throws {
        let recordURL = audioURL.appendingPathExtension(Self.recordExtension)
        let sizeAndDigest = try await Self.fingerprint(audioURL)
        totalBytes = sizeAndDigest.size

        var record: UploadRecord
        if let saved = try Self.loadRecord(at: recordURL),
           saved.size == totalBytes, saved.sha256 == sizeAndDigest.sha256 {
            record = saved
        } else {
            record = UploadRecord(clientId: Self.clientId(for: sizeAndDigest.sha256), size: totalBytes, sha256: sizeAndDigest.sha256)
            try Self.save(record, at: recordURL)
        }

        if let id = record.meetingId, record.finishedAt != nil {
            bytesSent = totalBytes
            state = .done(id)
            return
        }

        let received: [Int]
        if record.meetingId == nil {
            guard let clientId = record.clientId else { throw LocalError.invalidRecord }
            var request = create
            request.clientId = clientId
            request.expectedSize = record.size
            if let sidecarJSON {
                request.sidecar = try JSONDecoder().decode([String: MeetingJSONValue].self, from: sidecarJSON)
            }
            let created = try await retry { try await client.createMeeting(request) }
            guard created.chunkSize > 0 else { throw LocalError.invalidChunkSize }
            record.meetingId = created.id
            record.chunkSize = created.chunkSize
            try Self.save(record, at: recordURL)
            received = created.received
        } else {
            guard let id = record.meetingId, let chunkSize = record.chunkSize else { throw LocalError.invalidRecord }
            received = try await receivedChunks(id, chunkSize: chunkSize)
        }

        guard let id = record.meetingId, let chunkSize = record.chunkSize, chunkSize > 0 else {
            throw LocalError.invalidRecord
        }
        let chunkCount = record.size / chunkSize + (record.size % chunkSize == 0 ? 0 : 1)
        let finish = FinishRequest(size: record.size, sha256: record.sha256, chunks: chunkCount)
        var pendingReceipt = received
        var recoveryDelay = 1
        while true {
            try await sendChunks(id, chunkSize: chunkSize, count: chunkCount, received: Set(pendingReceipt))
            state = .finishing
            do {
                _ = try await retry { try await client.finishMeeting(id, finish) }
                record.finishedAt = Date()
                try Self.save(record, at: recordURL)
                state = .done(id)
                return
            } catch let error as APIError where error.status == 409 {
                let mismatch = error.message == "The audio SHA-256 does not match."
                    || error.message.hasPrefix("Audio size is ")
                guard mismatch || (error.message.hasPrefix("Chunk ") && error.message.hasSuffix(" is missing.")) else {
                    throw error
                }
                try await Self.backoff(&recoveryDelay)
                pendingReceipt = try await receivedChunks(id, chunkSize: chunkSize)
                if mismatch {
                    let current = try await Self.fingerprint(audioURL)
                    guard current == sizeAndDigest else { throw LocalError.audioChanged }
                    // Indices alone cannot identify a corrupt chunk.
                    pendingReceipt = []
                }
            }
        }
    }

    private func receivedChunks(_ id: String, chunkSize: Int) async throws -> [Int] {
        let status = try await retry { try await client.meetingUploadStatus(id) }
        guard status.chunkSize > 0, status.chunkSize == chunkSize else {
            throw LocalError.invalidChunkSize
        }
        return status.received
    }

    private func sendChunks(_ id: String, chunkSize: Int, count: Int, received: Set<Int>) async throws {
        bytesSent = received.lazy.filter { $0 >= 0 && $0 < count }.reduce(0) { bytes, index in
            bytes + min(chunkSize, totalBytes - index * chunkSize)
        }
        updateProgress()
        let file = try FileHandle(forReadingFrom: audioURL)
        defer { try? file.close() }
        func read(_ index: Int) throws -> Data {
            let offset = index * chunkSize
            let length = min(chunkSize, totalBytes - offset)
            try file.seek(toOffset: UInt64(offset))
            guard let data = try file.read(upToCount: length), data.count == length else {
                throw LocalError.audioChanged
            }
            return data
        }
        var missing = (0..<count).filter { !received.contains($0) }
        while let index = missing.first {
            try Task.checkCancellation()
            if let transfer, transfer.active { await transfer.cancelAll() }   // what the system still has goes from here
            if let transfer, !transfer.sendsDirectly {
                return try await transfer.send(missing, of: id, client: client, read: read) { index in
                    bytesSent += min(chunkSize, totalBytes - index * chunkSize)
                    updateProgress()
                }
            }
            let data = try read(index)
            guard try await put(id, index: index, data: data) else { continue }
            missing.removeFirst()
            bytesSent += data.count
            updateProgress()
        }
    }

    /// Send one chunk from the app. False when the system is to send it instead (`MeetingTransfer`): the request is given up.
    private func put(_ id: String, index: Int, data: Data) async throws -> Bool {
        let request = Task { try await retry { try await putOnce(id, index: index, data: data) } }
        var expired = false
        let clock = transfer.map { transfer in
            Task {
                while transfer.sendsDirectly { try await waitForDirectTimeout(transfer.directCheck) }
                expired = true
                request.cancel()
            }
        }
        defer { clock?.cancel() }
        do {
            _ = try await withTaskCancellationHandler { try await request.value } onCancel: { request.cancel() }
            return true
        } catch where expired && !Task.isCancelled {
            return false
        }
    }

    private func putOnce(_ id: String, index: Int, data: Data) async throws {
        let started = ContinuousClock.now
        do {
            _ = try await client.putMeetingChunk(id, index: index, data: data, timeout: patience)
            let taken = TimeInterval((ContinuousClock.now - started).components.seconds)
            patience = min(max(3 * taken, Self.leastPatience), Self.mostPatience)
        } catch let error as APIError {
            if case .transport(URLError.timedOut.rawValue, _) = error { patience = min(2 * patience, Self.mostPatience) }
            throw error
        }
    }

    private func updateProgress() {
        waiting = false
        state = .uploading(totalBytes == 0 ? 1 : Double(bytesSent) / Double(totalBytes))
    }

    private func retry<T: Sendable>(_ request: @MainActor () async throws -> T) async throws -> T {
        var delay = 1
        while true {
            try Task.checkCancellation()
            do {
                let answer = try await request()
                waiting = false
                return answer
            } catch let error as APIError where error.isRetryable || error.status == 408 {
                waiting = true
                try await Self.backoff(&delay)
            }
        }
    }

    private static func backoff(_ delay: inout Int) async throws {
        try await Task.sleep(for: .seconds(delay))
        delay = min(delay * 2, 60)
    }

    /// The same audio is the same meeting, whenever it is sent: the Apple Watch may send a recording again after this
    /// device has pruned it with its upload record, and the server answers a known id with the meeting it has.
    nonisolated static func clientId(for sha256: String) -> UUID? {
        let hex = Array(sha256.prefix(32))
        guard hex.count == 32 else { return nil }
        let groups = [0..<8, 8..<12, 12..<16, 16..<20, 20..<32].map { String(hex[$0]) }
        return UUID(uuidString: groups.joined(separator: "-"))
    }

    nonisolated private static func fingerprint(_ url: URL) async throws -> (size: Int, sha256: String) {
        try digest(of: url)
    }

    nonisolated private static func digest(of url: URL) throws -> (size: Int, sha256: String) {
        let file = try FileHandle(forReadingFrom: url)
        defer { try? file.close() }
        var hash = SHA256()
        var size = 0
        while let data = try file.read(upToCount: 1024 * 1024), !data.isEmpty {
            try Task.checkCancellation()
            size += data.count
            hash.update(data: data)
        }
        let digest = hash.finalize().map { String(format: "%02x", $0) }.joined()
        return (size, digest)
    }

    nonisolated static let recordExtension = "shaft-upload"

    private static func loadRecord(at url: URL) throws -> UploadRecord? {
        do {
            return try JSONDecoder().decode(UploadRecord.self, from: Data(contentsOf: url))
        } catch let error as CocoaError where error.code == .fileReadNoSuchFile {
            return nil
        }
    }

    private static func save(_ record: UploadRecord, at url: URL) throws {
        try JSONEncoder().encode(record).write(to: url, options: .atomic)
    }

    /// A recording whose sidecar lists problems is the one worth keeping on the device (review 2026-11-27).
    nonisolated static func hasProblems(_ audio: URL) -> Bool {
        guard let data = try? Data(contentsOf: audio.deletingPathExtension().appendingPathExtension("json")),
              let fields = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let problems = fields["problems"] as? [Any] else { return false }
        return !problems.isEmpty
    }

    /// Remove finished audio files and their upload records from this directory. The default cutoff is seven days ago.
    public static func pruneUploaded(in directory: URL,
                                     olderThan cutoff: Date = Date().addingTimeInterval(-7 * 24 * 60 * 60)) throws {
        let files = FileManager.default
        for url in try files.contentsOfDirectory(at: directory, includingPropertiesForKeys: nil)
            where url.pathExtension == recordExtension {
            let audio = url.deletingPathExtension().standardizedFileURL
            // A recording with problems is kept four times as long: it is the one worth having (review 2026-11-27).
            let keptUntil = hasProblems(audio) ? cutoff.addingTimeInterval(-21 * 24 * 60 * 60) : cutoff
            guard let record = try loadRecord(at: url),
                  let finishedAt = record.finishedAt, finishedAt < keptUntil else { continue }
            guard !activeRecordings.contains(audio) else { continue }
            do {
                let current = try digest(of: audio)
                guard current.size == record.size, current.sha256 == record.sha256 else { continue }
                try files.removeItem(at: audio)
            } catch let error as CocoaError where error.code == .fileNoSuchFile || error.code == .fileReadNoSuchFile {
                // A previous prune may already have removed the audio.
            }
            try files.removeItem(at: url)
        }
    }
}
