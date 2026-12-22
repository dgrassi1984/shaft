import Foundation
import Testing
@testable import SHAFTKit

struct VoiceEmotionTests {
    static let body = #"""
        {"voices": {"en": {"identifier": "server:example", "name": "Example", "by": "operator",
          "ts": "2026-11-09T10:15:00+01:00"}, "it": null}, "proposals": [],
         "emotion": {"on": false, "available": true},
         "available": {"server": [
          {"identifier": "server:example", "name": "Example", "language": "en-US", "quality": "default", "emotion": true},
          {"identifier": "server:plain", "name": "Plain", "language": "en-US", "quality": "default"}]}}
        """#

    @Test func readsEmotionAndVoiceCapabilities() throws {
        let answer = try SHAFTJSON.decoder().decode(VoicesResponse.self, from: Data(Self.body.utf8))
        #expect(answer.emotion?.on == false)
        #expect(answer.emotion?.available == true)
        let voices = try #require(answer.available["server"])
        #expect(voices[0].emotion == true)
        #expect(voices[1].emotion == nil)
    }

    @Test func anOlderServerOmitsEmotion() throws {
        let answer = try SHAFTJSON.decoder().decode(VoicesResponse.self, from: Data(ChatStreamClientTests.voicesBody.utf8))
        #expect(answer.emotion == nil)
        let voice = try #require(answer.available["macos"]?.first)
        #expect(voice.emotion == nil)
    }

    @Test func setsOnlyEmotion() async throws {
        let server = StubServer { _ in .json(200, Self.body) }
        let answer = try await server.client.setVoiceEmotion("tundra", on: false)
        #expect(answer.emotion?.on == false)
        #expect(answer.emotion?.available == true)
        let request = try #require(server.requests.first)
        #expect(request.method == "POST")
        #expect(request.path == "/app/v1/voices/tundra")
        let json = try #require(request.json)
        #expect(Set(json.keys) == ["emotion"])
        #expect(json["emotion"] as? Bool == false)
    }
}
