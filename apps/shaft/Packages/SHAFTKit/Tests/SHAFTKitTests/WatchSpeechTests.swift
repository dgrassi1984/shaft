import AVFoundation
import Foundation
import XCTest
@testable import SHAFTKit

/// Bug (2026-12-15): the watch, the iPhone and the Mac spoke the same instance in different voices. The watch cannot
/// reach the server, so a voice of the server's (Pocket, ZONOS) fell back to the watch's system voice; the iPhone's
/// voice mode gave the server 2.5 s per sentence (the Mac's read aloud 6 s), so a loaded server made it speak in an
/// Apple voice. Now the device that answers the watch sends it the server's audio, and every mode waits as long.
final class WatchSpeechTests: XCTestCase {
    private final class Failures: @unchecked Sendable {
        private let lock = NSLock()
        private var value = 0
        func add() { lock.withLock { value += 1 } }
        var count: Int { lock.withLock { value } }
    }

    private static let path = "/app/v1/speech"

    /// Half a second of a tone at 24 kHz (not silence: an encoder may squeeze silence to nothing).
    private static func audio() -> StubServer.Response {
        var samples = Data()
        for i in 0..<12_000 {
            let value = Int16(8000 * sin(Double(i) * 2 * .pi * 440 / 24_000))
            withUnsafeBytes(of: value.littleEndian) { samples.append(contentsOf: $0) }
        }
        return StubServer.Response(status: 200, headers: ["Content-Type": "audio/pcm", "X-Shaft-Sample-Rate": "24000"],
                                   body: Data(), pieces: [samples])
    }

    private func reply(_ spoken: [String], voice: String? = "server:pocket:giovanni") -> WatchReplyPayload {
        WatchReplyPayload(instance: "tundra", mid: "m-1", text: spoken.joined(separator: " "), spoken: spoken,
                          language: "it-IT", voice: voice)
    }

    func testEachSentenceBecomesAPlayableClipInOrder() async throws {
        let server = StubServer { _ in Self.audio() }
        var clips: [(Int, Data)] = []
        await WatchSpeech.clips(for: reply(["Ciao.", "Come stai?"]), client: server.client) { clips.append(($0, $1)); return true }
        XCTAssertEqual(clips.map(\.0), [0, 1])
        XCTAssertEqual(server.requests.filter { $0.path == Self.path }.map { $0.json?["text"] as? String },
                       ["Ciao.", "Come stai?"])
        for (_, clip) in clips {
            XCTAssertFalse(clip.isEmpty)
            XCTAssertLessThan(clip.count, 60_000, "a sentence fits one WatchConnectivity message")
            let player = try AVAudioPlayer(data: clip, fileTypeHint: AVFileType.m4a.rawValue)
            XCTAssertEqual(player.duration, 0.5, accuracy: 0.1, "the watch plays the server's half second")
        }
    }

    func testAVoiceOfThisDeviceMakesNoClips() async {
        let server = StubServer { _ in Self.audio() }
        var count = 0
        await WatchSpeech.clips(for: reply(["Ciao."], voice: "com.apple.voice.premium.it-IT.Federica"),
                                client: server.client) { _, _ in count += 1; return true }
        XCTAssertEqual(count, 0)
        XCTAssertTrue(server.requests.isEmpty)
    }

    /// A server that refuses: an empty clip, so the watch says that sentence (and the rest) in its own voice at once.
    func testARefusingServerGivesEmptyClipsAndIsNotAskedAgain() async {
        let server = StubServer { _ in .json(503, #"{"error":{"code":"unavailable","message":"no engine"}}"#) }
        var clips: [Data] = []
        await WatchSpeech.clips(for: reply(["Uno.", "Due.", "Tre."]), client: server.client) { clips.append($1); return true }
        XCTAssertEqual(clips, [Data(), Data(), Data()])
        XCTAssertEqual(server.requests.filter { $0.path == Self.path }.count, 1)
    }

    func testTheMailboxCarriesTheClipsThatFitItsBudget() async throws {
        let server = StubServer { _ in Self.audio() }
        let full = await WatchSpeech.embedding(reply(["Uno.", "Due."]), client: server.client)
        let speech = try XCTUnwrap(full.speech)
        XCTAssertEqual(speech.count, 2)
        XCTAssertFalse(speech.contains(where: \.isEmpty))
        let tight = await WatchSpeech.embedding(reply(["Uno.", "Due."]), client: server.client,
                                                budget: speech[0].count)
        XCTAssertEqual(tight.speech?.count, 1, "past the budget the watch's own voice reads on")
        XCTAssertEqual(server.requests.filter { $0.path == Self.path }.count, 4,
                       "nothing more is made past the budget: the answer does not wait for audio it cannot carry")
        let none = StubServer { _ in .json(503, #"{"error":{"code":"unavailable","message":"no engine"}}"#) }
        let refused = await WatchSpeech.embedding(reply(["Uno."]), client: none.client)
        XCTAssertNil(refused.speech, "no clip at all: the reply goes as before")
    }

    func testTheClipsTravelWithTheReply() throws {
        var payload = reply(["Uno."])
        payload.speech = [Data([1, 2, 3])]
        payload.speechFollows = true
        let data = try PropertyListSerialization.data(fromPropertyList: payload.dictionary, format: .binary, options: 0)
        let back = try XCTUnwrap(PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any])
        XCTAssertEqual(WatchReplyPayload(back), payload)
        XCTAssertTrue(payload.hasServerVoice)
        let clip = WatchSpeechClip(instance: "tundra", mid: "m-1", index: 2, audio: Data([4]))
        XCTAssertEqual(WatchSpeechClip(clip.dictionary), clip)
        XCTAssertNil(WatchReplyPayload(clip.dictionary), "a clip is never taken for a reply")
        XCTAssertNil(WatchSpeechClip(payload.dictionary))
        XCTAssertEqual(WatchSpeechClip(metadata: clip.fileMetadata, audio: Data([4])), clip)
        XCTAssertNil(clip.fileMetadata["audio"])
    }

    /// Review (2026-12-15): a clip over WatchConnectivity's 64 KB message limit was queued as user info, which has the
    /// same limit, so it never arrived. A 1 s ZONOS clip is already past it: such a clip goes as a file.
    func testAClipTooBigForAMessageGoesAsAFile() throws {
        XCTAssertTrue(WatchSpeechClip(instance: "tundra", mid: "m-1", index: 0, audio: Data(count: 40_000)).fitsAMessage)
        XCTAssertFalse(WatchSpeechClip(instance: "tundra", mid: "m-1", index: 0, audio: Data(count: 70_000)).fitsAMessage)
        XCTAssertGreaterThan(WatchSpeechClip.wait(index: 0), .seconds(WatchSpeechClip.firstRenderSeconds),
                             "the watch never gives up on a clip the device may still be making")
        XCTAssertGreaterThan(WatchSpeechClip.wait(index: 1), .seconds(WatchSpeechClip.renderSeconds))
    }

    /// Voice mode (iPhone, CarPlay) waits for the server as long as read aloud and Co-work on the Mac do.
    func testEveryModeWaitsForTheServerAlike() async throws {
        let server = StubServer { _ in
            var answer = Self.audio()
            answer.beforePiece = { _ in try? await Task.sleep(for: .seconds(4)) }    // slower than the old 2.5 s
            return answer
        }
        let graph = VoiceAudioGraph(silent: true)
        try graph.start()
        defer { graph.stop() }
        let output = EngineSpeechOutput(graph: graph, client: server.client)
        _ = await output.prepareVoice(identifier: "server:pocket:giovanni", name: "Giovanni (Pocket)", language: .it)
        let failures = Failures()
        output.onServerFailure = { failures.add() }
        let done = expectation(description: "spoken")
        output.speak(id: 1, text: "Ciao.", onStart: { _ in }, onFinish: { _ in done.fulfill() })
        await fulfillment(of: [done], timeout: 10)
        XCTAssertEqual(failures.count, 0, "the server's voice said it, not this device's")
        XCTAssertEqual(server.requests.filter { $0.path == Self.path }.count, 1)
    }
}
