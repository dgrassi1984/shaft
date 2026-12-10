import CryptoKit
import Foundation
import Testing
@testable import SHAFTKit

struct MailboxTests {
    private let created = Date(timeIntervalSince1970: 1_800_000_000)
    private let secretText = "The audio and the message stay encrypted."

    @Test func roundTripsEveryPayloadAndKeepsTheEnvelope() throws {
        let key = try MailboxKey(id: "01234567", bytes: Data(repeating: 1, count: 32))
        let requestID = UUID()
        let reply = WatchReplyPayload(instance: "wisp", mid: "m-1", text: secretText, spoken: [secretText],
                                      language: "en-US", voice: "example")
        let bytes = Data(secretText.utf8)
        let piece = try #require(MailboxItem.AudioPiece(name: "example.caf", index: 0, bytes: bytes))
        let end = try #require(MailboxItem.RecordingEnd(
            transfer: WatchMeetingTransfer(name: piece.name, sidecar: bytes), pieceCount: 1,
            totalSize: bytes.count, sha256: Data(SHA256.hash(data: bytes))))
        let examples: [(MailboxItem.Kind, MailboxItem)] = [
            (.request, .request(.instances)),
            (.request, .request(.send(instance: "wisp", text: secretText, mid: "m-1"))),
            (.request, .request(.latest(instance: "wisp"))),
            (.answer, .answer(requestID: requestID, .immediate(WatchAnswer(instances: ["wisp"], reply: reply)))),
            (.reply, .answer(requestID: requestID, .pushed(reply))),
            (.audio, .audio(piece)),
            (.recordingEnd, .recordingEnd(end)),
        ]
        for (kind, item) in examples {
            let id = UUID()
            let envelope = try MailboxCrypto.seal(item, with: key, id: id, created: created)
            let wire = try JSONEncoder().encode(envelope)
            let decoded = try JSONDecoder().decode(MailboxEnvelope.self, from: wire)
            #expect(decoded.kind == kind)
            #expect(decoded.id == id)
            #expect(decoded.keyID == "01234567")
            #expect(decoded.created == created)
            #expect(try MailboxCrypto.open(decoded, with: key) == item)
            #expect(decoded.sealed.range(of: bytes) == nil)
            #expect(decoded.sealed.range(of: Data("bplist00".utf8)) == nil)
        }
    }

    @Test func onlyCompletedDictationUsesTheAuthenticatedReplyKind() throws {
        let key = try MailboxKey(id: "01234567", bytes: Data(repeating: 1, count: 32))
        let id = UUID()
        let latest = WatchReplyPayload(instance: "wisp", mid: nil, text: "Result.", spoken: [],
                                       language: "en-US", voice: nil)
        var dictated = latest
        dictated.mid = "watch-dictated"
        let list = try MailboxCrypto.seal(.answer(requestID: id, .immediate(WatchAnswer(instances: ["wisp"]))),
                                         with: key)
        let read = try MailboxCrypto.seal(.answer(requestID: id, .immediate(WatchAnswer(reply: latest))), with: key)
        let reply = try MailboxCrypto.seal(.answer(requestID: id, .pushed(dictated)), with: key)
        #expect(list.kind == .answer)
        #expect(read.kind == .answer)
        #expect(reply.kind == .reply)
        let forged = MailboxEnvelope(kind: .reply, id: read.id, keyID: read.keyID, created: read.created,
                                     sealed: read.sealed)
        #expect(throws: MailboxCrypto.Failure.damagedItem) { try MailboxCrypto.open(forged, with: key) }
    }

    #if os(macOS)
    @Test func macCloudKitIsUnavailableWithoutItsSignedServiceEntitlement() {
        let containers = ["iCloud.example.shaft"]
        #expect(CloudMailbox.entitledCloudKitContainers(services: nil, containers: containers).isEmpty)
        #expect(CloudMailbox.entitledCloudKitContainers(services: ["CloudDocuments"], containers: containers).isEmpty)
        #expect(CloudMailbox.entitledCloudKitContainers(services: ["CloudKit"], containers: nil).isEmpty)
        #expect(CloudMailbox.entitledCloudKitContainers(services: ["CloudKit"], containers: containers) == containers)
    }
    #endif

    @Test func refusesTamperedCiphertextAndMetadata() throws {
        let key = try MailboxKey(id: "01234567", bytes: Data(repeating: 1, count: 32))
        let renamedKey = try MailboxKey(id: "89abcdef", bytes: key.bytes)
        let item = MailboxItem.request(.latest(instance: "wisp"))
        let original = try MailboxCrypto.seal(item, with: key, created: created)
        let repeated = try MailboxCrypto.seal(item, with: key, id: original.id, created: created)
        #expect(original.sealed.prefix(12) != repeated.sealed.prefix(12))
        var damagedBytes = original.sealed
        damagedBytes[damagedBytes.index(before: damagedBytes.endIndex)] ^= 1
        let damaged = [
            MailboxEnvelope(kind: .request, id: original.id, keyID: key.id, created: created, sealed: damagedBytes),
            MailboxEnvelope(kind: .answer, id: original.id, keyID: key.id, created: created, sealed: original.sealed),
            MailboxEnvelope(kind: .request, id: UUID(), keyID: key.id, created: created, sealed: original.sealed),
        ]
        for envelope in damaged {
            #expect(throws: MailboxCrypto.Failure.damagedItem) { try MailboxCrypto.open(envelope, with: key) }
        }
        #expect(throws: MailboxCrypto.Failure.keyChanged) { try MailboxCrypto.open(original, with: renamedKey) }
        let renamed = MailboxEnvelope(kind: .request, id: original.id, keyID: renamedKey.id,
                                      created: created, sealed: original.sealed)
        #expect(throws: MailboxCrypto.Failure.keyChanged) { try MailboxCrypto.open(renamed, with: key) }
        #expect(throws: MailboxCrypto.Failure.damagedItem) { try MailboxCrypto.open(renamed, with: renamedKey) }
    }

    @Test(arguments: [0, 31, 33])
    func refusesWrongKeyLengths(_ length: Int) throws {
        let key = Data(repeating: 0, count: length).base64EncodedString()
        let json = Data(#"{"id":"01234567","key":"\#(key)"}"#.utf8)
        #expect(throws: MailboxCrypto.Failure.invalidKey) { try JSONDecoder().decode(MailboxKey.self, from: json) }
    }

    @Test func fetchesTheKeyThroughThePairedAPI() async throws {
        let fixture = try DecodingTests.fixture("mailbox-key")
        let server = StubServer { _ in .json(200, String(decoding: fixture, as: UTF8.self)) }
        let key = try await server.client.mailboxKey()
        let request = try #require(server.requests.first)
        #expect(request.method == "GET")
        #expect(request.path == "/app/v1/mailbox/key")
        #expect(request.header("Authorization") == server.credential.bearer)
        #expect(key.id == "01234567")
        #expect(key.bytes == Data(repeating: 0, count: 32))
    }

    @Test func assemblesOutOfOrderAndChecksPiecesSizeAndHash() throws {
        let directory = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: false)
        defer { try? FileManager.default.removeItem(at: directory) }
        let transfer = WatchMeetingTransfer(name: "example.caf", sidecar: Data())
        let expected = Data("firstsecond".utf8)
        let digest = Data(SHA256.hash(data: expected))
        let first = try #require(MailboxItem.AudioPiece(name: transfer.name, index: 0, bytes: Data("first".utf8)))
        let second = try #require(MailboxItem.AudioPiece(name: transfer.name, index: 1, bytes: Data("second".utf8)))
        let end = try #require(MailboxItem.RecordingEnd(
            transfer: transfer, pieceCount: 2, totalSize: expected.count, sha256: digest))
        let destination = directory.appending(path: transfer.name)
        let partial = try MailboxRecordingAssembler(end: end, pieces: [second, second])
        #expect(partial.missing == [0])
        #expect(throws: MailboxRecordingAssembler.Failure.missingPieces) { try partial.write(to: destination) }

        let conflict = try #require(MailboxItem.AudioPiece(name: transfer.name, index: 0, bytes: second.bytes))
        #expect(throws: MailboxRecordingAssembler.Failure.conflictingPiece) {
            try MailboxRecordingAssembler(end: end, pieces: [first, conflict])
        }
        let wrongHash = try #require(MailboxItem.RecordingEnd(
            transfer: transfer, pieceCount: 2, totalSize: expected.count, sha256: Data(repeating: 0, count: 32)))
        let badDigest = try MailboxRecordingAssembler(end: wrongHash, pieces: [first, second])
        #expect(throws: MailboxRecordingAssembler.Failure.hashMismatch) { try badDigest.write(to: destination) }
        let wrongSize = try #require(MailboxItem.RecordingEnd(
            transfer: transfer, pieceCount: 2, totalSize: expected.count + 1, sha256: digest))
        let badSize = try MailboxRecordingAssembler(end: wrongSize, pieces: [first, second])
        #expect(throws: MailboxRecordingAssembler.Failure.sizeMismatch) { try badSize.write(to: destination) }
        #expect(try FileManager.default.contentsOfDirectory(atPath: directory.path) == [])

        let complete = try MailboxRecordingAssembler(end: end, pieces: [second, first, second])
        #expect(complete.missing.isEmpty)
        try complete.write(to: destination)
        #expect(try Data(contentsOf: destination) == expected)
    }
}
