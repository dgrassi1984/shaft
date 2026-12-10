import AVFoundation
import Foundation
import XCTest
@testable import SHAFTKit

/// Speaking in a voice the server generates, on a silent engine: the server's audio when it comes, this device's voice
/// when it does not, and never a session waiting for a sentence that will not be spoken.
final class ServerSpeechTests: XCTestCase {
    private final class Events: @unchecked Sendable {
        private let lock = NSLock()
        private var all: [String] = []
        func add(_ what: String) { lock.withLock { all.append(what) } }
        var values: [String] { lock.withLock { all } }
    }

    private static let path = "/app/v1/speech"

    /// Half a second of quiet samples at 24 kHz, in five pieces.
    private static func audio(holding: (@Sendable (Int) async -> Void)? = nil) -> StubServer.Response {
        StubServer.Response(status: 200, headers: ["Content-Type": "audio/pcm", "X-Shaft-Sample-Rate": "24000"],
                            body: Data(), pieces: Array(repeating: Data(repeating: 0, count: 4800), count: 5),
                            beforePiece: holding)
    }

    private func output(_ server: StubServer, patience: TimeInterval = 2.5) async throws -> (EngineSpeechOutput, VoiceAudioGraph) {
        let graph = VoiceAudioGraph(silent: true)
        try graph.start()
        let output = EngineSpeechOutput(graph: graph, client: server.client, serverPatience: patience)
        let chosen = await output.prepareVoice(identifier: "server:pocket:giovanni", name: "Giovanni (Pocket)", language: .en)
        XCTAssertNil(chosen.message, "a voice of the server's is not missing from this device")
        return (output, graph)
    }

    private func speak(_ output: EngineSpeechOutput, _ id: Int, _ text: String, _ events: Events) {
        output.speak(id: id, text: text, onStart: { events.add("start \($0)") }, onFinish: { events.add("finish \($0)") })
    }

    private func wait(_ seconds: TimeInterval, _ done: () -> Bool) async throws {
        let deadline = Date().addingTimeInterval(seconds)
        while !done() && Date() < deadline { try await Task.sleep(for: .milliseconds(20)) }
    }

    func testEachSentenceIsAskedForAndPlayedInOrder() async throws {
        let server = StubServer { _ in Self.audio() }
        let (output, graph) = try await output(server)
        defer { graph.stop() }
        let events = Events(), from = Date()
        speak(output, 1, "Ciao.", events)
        speak(output, 2, "Come stai?", events)
        try await wait(10) { events.values.count == 4 }
        XCTAssertEqual(events.values, ["start 1", "finish 1", "start 2", "finish 2"])
        XCTAssertGreaterThan(Date().timeIntervalSince(from), 0.9, "two half seconds were played, not skipped")
        let asked = server.requests.filter { $0.path == Self.path }.map(\.json)
        XCTAssertEqual(asked.map { $0?["text"] as? String }, ["Ciao.", "Come stai?"])
        XCTAssertEqual(asked.first??["voice"] as? String, "server:pocket:giovanni")
    }

    func testPlayingBeginsBeforeTheServerHasFinished() async throws {
        let events = Events()
        let server = StubServer { _ in
            Self.audio(holding: { index in
                if index == 4 { while !events.values.contains("start 1") { try? await Task.sleep(for: .milliseconds(10)) } }
            })
        }
        let (output, graph) = try await output(server)
        defer { graph.stop() }
        speak(output, 1, "Ciao.", events)
        try await wait(10) { events.values.contains("finish 1") }
        XCTAssertEqual(events.values, ["start 1", "finish 1"])
    }

    /// A server that refuses, or says nothing in time: this device says the sentence, and after two in a row it is not
    /// asked again for a while, so no sentence waits for it.
    func testThisDeviceSpeaksWhenTheServerCannot() async throws {
        for slow in [false, true] {
            let server = StubServer { _ in
                var answer = StubServer.Response.json(503, #"{"error":{"code":"unavailable","message":"no engine"}}"#)
                if slow { answer.beforeReply = { try? await Task.sleep(for: .seconds(20)) } }
                return answer
            }
            let (output, graph) = try await output(server, patience: 0.3)
            defer { graph.stop() }
            let events = Events()
            for id in 1...3 { speak(output, id, "One.", events) }
            try await wait(30) { events.values.count == 6 }
            XCTAssertEqual(events.values, ["start 1", "finish 1", "start 2", "finish 2", "start 3", "finish 3"], "slow: \(slow)")
            XCTAssertEqual(server.requests.filter { $0.path == Self.path }.count, 2, "slow: \(slow)")
        }
    }

    func testAnAudioCutShortEndsTheSentenceAndTheNextIsSpoken() async throws {
        let events = Events()
        let server = StubServer { request in
            guard (request.json?["text"] as? String) == "Ciao." else { return Self.audio() }
            var cut = Self.audio()
            cut.pieces = [Data(repeating: 0, count: 4800)]
            cut.dropsAtEnd = true
            return cut
        }
        let (output, graph) = try await output(server)
        defer { graph.stop() }
        speak(output, 1, "Ciao.", events)
        speak(output, 2, "Come stai?", events)
        try await wait(15) { events.values.count == 4 }
        XCTAssertEqual(events.values, ["start 1", "finish 1", "start 2", "finish 2"])
    }

    func testStopDropsWhatTheServerIsStillMakingAndTheNextSentencePlays() async throws {
        let server = StubServer { request in
            guard (request.json?["text"] as? String) == "Lungo." else { return Self.audio() }
            return Self.audio(holding: { if $0 == 2 { try? await Task.sleep(for: .seconds(20)) } })
        }
        let (output, graph) = try await output(server)
        defer { graph.stop() }
        let events = Events()
        speak(output, 1, "Lungo.", events)
        try await wait(10) { events.values.contains("start 1") }
        output.stopAll()
        speak(output, 2, "Ciao.", events)
        try await wait(10) { events.values.contains("finish 2") }
        XCTAssertEqual(events.values, ["start 1", "finish 1", "start 2", "finish 2"])
    }

    func testSamplesAreLittleEndianSixteenBit() throws {
        let buffer = try XCTUnwrap(ServerSpeech.Piece(samples: Data([0x00, 0x40, 0x00, 0xC0]), sampleRate: 24_000).buffer)
        XCTAssertEqual(buffer.frameLength, 2)
        XCTAssertEqual(buffer.floatChannelData?[0][0], 0.5)
        XCTAssertEqual(buffer.floatChannelData?[0][1], -0.5)
        XCTAssertNil(ServerSpeech.Piece(samples: Data(), sampleRate: 24_000).buffer)
    }

    func testOnlyTheServersVoicesGoToTheServer() {
        let client = StubServer { _ in .json(404, "{}") }.client
        XCTAssertNotNil(ServerSpeech(client: client, voice: "server:zonos:ginevra"))
        XCTAssertNil(ServerSpeech(client: client, voice: "com.apple.voice.premium.it-IT.Federica"))
        XCTAssertNil(ServerSpeech(client: nil, voice: "server:zonos:ginevra"))
    }
}
