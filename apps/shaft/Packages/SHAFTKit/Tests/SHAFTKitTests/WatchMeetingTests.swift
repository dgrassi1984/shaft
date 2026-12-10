import AVFoundation
import Foundation
import Testing
@testable import SHAFTKit

struct WatchMeetingTests {
    private static let legacyJSON = Data("""
        {"duration":2,"ended":"1970-01-01T00:00:02Z","gaps":[{"end":1,"reason":"Interruption","start":1,"wall_seconds":3}],"input_device":"Microphone","mode":"inperson","problems":[],"started":"1970-01-01T00:00:00Z"}
        """.utf8)

    @Test func transferAndReceiptsRoundTripAsPropertyLists() throws {
        let transfer = WatchMeetingTransfer(name: "meeting.caf", sidecar: Self.legacyJSON)
        #expect(try WatchMeetingTransfer(roundTrip(transfer.dictionary)) == transfer)
        for error in [nil, "Out of space"] {
            let receipt = WatchMeetingReceipt(name: transfer.name, error: error)
            #expect(try WatchMeetingReceipt(roundTrip(receipt.dictionary)) == receipt)
        }
    }

    @Test(arguments: ["", ".caf", ".hidden.caf", "../meeting.caf", "room/meeting.caf", "a..b.caf",
                      "room\\meeting.caf", "meeting\0.caf", "meeting.m4a"])
    func protocolRefusesNamesThatAreNotPlainCAFNames(_ name: String) {
        #expect(WatchMeetingTransfer(WatchMeetingTransfer(name: name, sidecar: Self.legacyJSON).dictionary) == nil)
        #expect(WatchMeetingReceipt(WatchMeetingReceipt(name: name).dictionary) == nil)
    }

    @Test func legacySidecarKeepsItsJSONAndOmitsTheDevice() throws {
        try withFolder { folder in
            let file = folder.appendingPathComponent("meeting.caf")
            try Self.legacyJSON.write(to: MeetingSidecar.url(for: file))
            var sidecar = try MeetingSidecar.read(for: file)
            #expect(sidecar.device == nil)
            let encoder = JSONEncoder()
            encoder.dateEncodingStrategy = .iso8601
            encoder.outputFormatting = .sortedKeys
            #expect(try encoder.encode(sidecar) == Self.legacyJSON)
            sidecar.device = "Apple Watch"
            try sidecar.save(for: file)
            #expect(try MeetingSidecar.read(for: file) == sidecar)
        }
    }

    @Test func inboxMovesTheAudioAndDropsDuplicatesOfAudioOrUploadRecords() throws {
        try withFolder { folder in
            let source = folder.appendingPathComponent("incoming")
            let inbox = folder.appendingPathComponent("inbox")
            let audio = inbox.appendingPathComponent("meeting.caf")
            let sidecar = MeetingSidecar.url(for: audio)
            let transfer = WatchMeetingTransfer(name: audio.lastPathComponent, sidecar: Self.legacyJSON)
            let bytes = Data("recording".utf8)
            try bytes.write(to: source)
            try WatchMeetingInbox.accept(source, transfer: transfer, into: inbox)
            #expect(!FileManager.default.fileExists(atPath: source.path))
            #expect(try Data(contentsOf: audio) == bytes)
            #expect(try Data(contentsOf: sidecar) == Self.legacyJSON)

            // A retry never overwrites the accepted copy, even with different bytes.
            try Data().write(to: source)
            let retry = WatchMeetingTransfer(name: transfer.name, sidecar: Data())
            try WatchMeetingInbox.accept(source, transfer: retry, into: inbox)
            #expect(!FileManager.default.fileExists(atPath: source.path))
            #expect(try Data(contentsOf: audio) == bytes)
            #expect(try Data(contentsOf: sidecar) == Self.legacyJSON)

            try FileManager.default.removeItem(at: audio)
            try Data().write(to: audio.appendingPathExtension("shaft-upload"))
            try Data().write(to: source)
            try WatchMeetingInbox.accept(source, transfer: retry, into: inbox)
            #expect(!FileManager.default.fileExists(atPath: source.path))
            #expect(!FileManager.default.fileExists(atPath: audio.path))
        }
    }

    @Test func inboxLeavesAudioAloneWhenTheSidecarCannotBeSaved() throws {
        try withFolder { folder in
            let source = folder.appendingPathComponent("incoming")
            let audio = folder.appendingPathComponent("meeting.caf")
            try FileManager.default.createDirectory(at: MeetingSidecar.url(for: audio), withIntermediateDirectories: false)
            let bytes = Data("recording".utf8)
            try bytes.write(to: source)
            let transfer = WatchMeetingTransfer(name: audio.lastPathComponent, sidecar: Self.legacyJSON)
            #expect(throws: (any Error).self) { try WatchMeetingInbox.accept(source, transfer: transfer, into: folder) }
            #expect(!FileManager.default.fileExists(atPath: audio.path))
            #expect(try Data(contentsOf: source) == bytes)
        }
    }

    @Test func inboxRemovesTheSidecarWhenTheAudioMoveFails() throws {
        try withFolder { folder in
            let missing = folder.appendingPathComponent("missing")
            let audio = folder.appendingPathComponent("meeting.caf")
            let transfer = WatchMeetingTransfer(name: audio.lastPathComponent, sidecar: Self.legacyJSON)
            #expect(throws: (any Error).self) { try WatchMeetingInbox.accept(missing, transfer: transfer, into: folder) }
            let left = try FileManager.default.contentsOfDirectory(atPath: folder.path)
            #expect(left.isEmpty)
        }
    }

    /// 2026-12-10: a watch recording cut short kept a CAF data chunk without a size, whose last read the server's ffmpeg
    /// (`-xerror`) refused: the whole meeting failed.
    @Test func aWatchRecordingCutShortGetsItsRealSize() throws {
        try withFolder { folder in
            let live = folder.appendingPathComponent("live.caf")
            let cut = folder.appendingPathComponent("cut.caf")
            let audio = try AVAudioFile(forWriting: live, settings: [
                AVFormatIDKey: kAudioFormatULaw, AVSampleRateKey: 16_000, AVNumberOfChannelsKey: 1
            ])
            let buffer = try #require(AVAudioPCMBuffer(pcmFormat: audio.processingFormat, frameCapacity: 16_000))
            buffer.frameLength = 16_000
            for _ in 0..<7 { try audio.write(from: buffer) }
            try FileManager.default.copyItem(at: live, to: cut)  // the bytes on disk as an ended app leaves them
            withExtendedLifetime(audio) {}
            let open = Data("data".utf8) + Data(repeating: 0xFF, count: 8)
            #expect(try Data(contentsOf: cut).range(of: open) != nil)
            try MeetingFiles.trimPartialPacket(of: cut)

            let bytes = try Data(contentsOf: cut)
            #expect(bytes.range(of: open) == nil)
            let chunk = try #require(bytes.range(of: Data("data\0\0\0\0".utf8)))
            let size = bytes[chunk.lowerBound + 4..<chunk.lowerBound + 12].reduce(0) { $0 << 8 | Int($1) }
            #expect(size == bytes.count - chunk.lowerBound - 12)
            let frames = try AVAudioFile(forReading: cut).length
            #expect(frames > 80_000)
        }
    }

    @Test func onlyAWaitingRecordingIsQueuedAgainAtActivation() {
        let waiting = WatchMeetingPending(progress: nil, delivered: false, failure: nil)
        let sending = WatchMeetingPending(progress: 0.25, delivered: false, failure: nil)
        let delivered = WatchMeetingPending(progress: nil, delivered: true, failure: nil)
        let failed = WatchMeetingPending(progress: 1, delivered: true, failure: "Out of space")
        #expect(waiting == .waiting && waiting.shouldQueue)
        #expect(sending == .sending(0.25) && !sending.shouldQueue)
        #expect(delivered == .delivered && !delivered.shouldQueue)
        #expect(failed == .failed("Out of space") && !failed.shouldQueue)
    }

    private func roundTrip(_ dictionary: [String: Any]) throws -> [String: Any] {
        let data = try PropertyListSerialization.data(fromPropertyList: dictionary, format: .binary, options: 0)
        return try #require(PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any])
    }

    private func withFolder(_ body: (URL) throws -> Void) throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        try body(folder)
    }
}
