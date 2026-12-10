import CryptoKit
import Foundation

public struct MailboxEnvelope: Codable, Equatable, Sendable {
    public let kind: MailboxItem.Kind
    public let id: UUID
    public let keyID: String
    public let created: Date
    public let sealed: Data

    public init(kind: MailboxItem.Kind, id: UUID, keyID: String, created: Date, sealed: Data) {
        self.kind = kind
        self.id = id
        self.keyID = keyID
        self.created = created
        self.sealed = sealed
    }
}

public enum MailboxItem: Equatable, Sendable {
    public enum Kind: String, Codable, Sendable {
        case request, answer, reply, audio, recordingEnd
    }

    public enum Answer: Equatable, Sendable {
        case immediate(WatchAnswer)
        case pushed(WatchReplyPayload)
    }

    public struct AudioPiece: Equatable, Sendable {
        public let name: String
        public let index: Int
        public let bytes: Data

        public init?(name: String, index: Int, bytes: Data) {
            guard WatchMeetingTransfer.isAudioName(name), index >= 0 else { return nil }
            self.name = name
            self.index = index
            self.bytes = bytes
        }
    }

    public struct RecordingEnd: Equatable, Sendable {
        public let transfer: WatchMeetingTransfer
        public let pieceCount: Int
        public let totalSize: Int
        public let sha256: Data

        public init?(transfer: WatchMeetingTransfer, pieceCount: Int, totalSize: Int, sha256: Data) {
            guard WatchMeetingTransfer.isAudioName(transfer.name), pieceCount >= 0, totalSize >= 0,
                  sha256.count == SHA256.Digest.byteCount else { return nil }
            self.transfer = transfer
            self.pieceCount = pieceCount
            self.totalSize = totalSize
            self.sha256 = sha256
        }
    }

    case request(WatchRequest)
    case answer(requestID: UUID, Answer)
    case audio(AudioPiece)
    case recordingEnd(RecordingEnd)

    public var kind: Kind {
        switch self {
        case .request: .request
        case .answer(_, .pushed(let reply)) where reply.mid != nil && !reply.text.isEmpty: .reply
        case .answer: .answer
        case .audio: .audio
        case .recordingEnd: .recordingEnd
        }
    }

    var dictionary: [String: Any] {
        switch self {
        case .request(let request):
            return request.dictionary
        case .answer(let requestID, let answer):
            switch answer {
            case .immediate(let value): return ["requestID": requestID.uuidString, "answer": value.dictionary]
            case .pushed(let value): return ["requestID": requestID.uuidString, "reply": value.dictionary]
            }
        case .audio(let piece):
            return ["name": piece.name, "index": piece.index, "bytes": piece.bytes]
        case .recordingEnd(let end):
            return ["transfer": end.transfer.dictionary, "pieceCount": end.pieceCount,
                    "totalSize": end.totalSize, "sha256": end.sha256]
        }
    }

    init?(kind: Kind, dictionary: [String: Any]) {
        switch kind {
        case .request:
            guard let request = WatchRequest(dictionary) else { return nil }
            self = .request(request)
        case .answer, .reply:
            guard let id = dictionary["requestID"] as? String, let requestID = UUID(uuidString: id) else { return nil }
            if kind == .answer, let answer = dictionary["answer"] as? [String: Any] {
                self = .answer(requestID: requestID, .immediate(WatchAnswer(answer)))
            } else if let reply = dictionary["reply"] as? [String: Any], let payload = WatchReplyPayload(reply),
                      kind == .answer || (payload.mid != nil && !payload.text.isEmpty) {
                self = .answer(requestID: requestID, .pushed(payload))
            } else {
                return nil
            }
        case .audio:
            guard let name = dictionary["name"] as? String, let index = dictionary["index"] as? Int,
                  let bytes = dictionary["bytes"] as? Data,
                  let piece = AudioPiece(name: name, index: index, bytes: bytes) else { return nil }
            self = .audio(piece)
        case .recordingEnd:
            guard let metadata = dictionary["transfer"] as? [String: Any],
                  let transfer = WatchMeetingTransfer(metadata), let count = dictionary["pieceCount"] as? Int,
                  let size = dictionary["totalSize"] as? Int, let sha256 = dictionary["sha256"] as? Data,
                  let end = RecordingEnd(transfer: transfer, pieceCount: count, totalSize: size, sha256: sha256)
            else { return nil }
            self = .recordingEnd(end)
        }
    }
}

public struct MailboxRecordingAssembler: Sendable {
    public enum Failure: Error, Equatable {
        case invalidPiece
        case conflictingPiece
        case missingPieces
        case sizeMismatch
        case hashMismatch
    }

    private let end: MailboxItem.RecordingEnd
    private let pieces: [Int: Data]

    public init(end: MailboxItem.RecordingEnd, pieces: [MailboxItem.AudioPiece]) throws {
        var indexed: [Int: Data] = [:]
        for piece in pieces {
            guard piece.name == end.transfer.name, piece.index < end.pieceCount else { throw Failure.invalidPiece }
            if let existing = indexed[piece.index], existing != piece.bytes { throw Failure.conflictingPiece }
            indexed[piece.index] = piece.bytes
        }
        self.end = end
        self.pieces = indexed
    }

    public var missing: [Int] {
        (0..<end.pieceCount).filter { pieces[$0] == nil }
    }

    /// Writes to a new destination only after all pieces, the size and the digest have been checked.
    public func write(to destination: URL) throws {
        guard pieces.count == end.pieceCount else { throw Failure.missingPieces }
        let manager = FileManager.default
        let directory = destination.deletingLastPathComponent().appending(path: ".mailbox-\(UUID().uuidString)")
        try manager.createDirectory(at: directory, withIntermediateDirectories: false,
                                    attributes: [.posixPermissions: 0o700])
        defer { try? manager.removeItem(at: directory) }
        let temporary = directory.appending(path: "audio")
        try Data().write(to: temporary)
        let file = try FileHandle(forWritingTo: temporary)
        defer { try? file.close() }
        var hash = SHA256()
        var remaining = end.totalSize
        for index in 0..<end.pieceCount {
            guard let bytes = pieces[index] else { throw Failure.missingPieces }
            guard bytes.count <= remaining else { throw Failure.sizeMismatch }
            try file.write(contentsOf: bytes)
            remaining -= bytes.count
            hash.update(data: bytes)
        }
        guard remaining == 0 else { throw Failure.sizeMismatch }
        guard Data(hash.finalize()) == end.sha256 else { throw Failure.hashMismatch }
        try file.close()
        try manager.moveItem(at: temporary, to: destination)
    }
}
