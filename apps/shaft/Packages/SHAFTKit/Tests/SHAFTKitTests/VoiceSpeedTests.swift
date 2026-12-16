import AVFoundation
import Foundation
import Testing
@testable import SHAFTKit

/// The instance's speech speed (§17, 2026-12-15: the operator asked for one instance at 1.5×): one number from the
/// server, kept on the device, and applied to every voice on every path that speaks.
struct VoiceSpeedTests {
    static let body = ChatStreamClientTests.voicesBody.replacingOccurrences(of: #""available""#,
                                                                            with: #""speed": 1.5, "available""#)

    @Test func settingsRefreshMatchesBareAndPrefixedToolNames() {
        #expect(VoiceSession.isSetMySettingTool("set_my_setting"))
        #expect(VoiceSession.isSetMySettingTool("mcp__shaft__set_my_setting"))
        #expect(VoiceSession.isSetMySettingTool("shaft.set_my_setting"))
        #expect(!VoiceSession.isSetMySettingTool("my_settings"))
        #expect(!VoiceSession.isSetMySettingTool("reset_my_setting"))
        #expect(!VoiceSession.isSetMySettingTool("shaft.set_my_setting_extra"))
        #expect(!VoiceSession.isSetMySettingTool(nil))
    }

    @Test func theSpeedIsReadKeptAndSavedForTheNextLaunch() async throws {
        let server = StubServer { _ in .json(200, Self.body) }
        let client = server.client
        let answer = try await client.voices("tundra")
        #expect(answer.speed == 1.5)
        #expect(client.cachedSpeed("tundra") == 1.5)
        #expect(client.cachedSpeed("other") == 1, "no answer for that instance: normal speed")

        let suite = "shaft.tests.voice-speed.\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let server2 = URL(string: "http://127.0.0.1:8899")!
        _ = KnownVoices(server: server2, defaults: defaults).remember(answer, for: "tundra", asked: 1)
        #expect(KnownVoices(server: server2, defaults: defaults).savedSpeed(for: "tundra") == 1.5,
                "a reopened app speaks at the speed it last heard before the server answers")
    }

    @Test func anOlderServerWithoutSpeedMeansNormal() async throws {
        let client = StubServer { _ in .json(200, ChatStreamClientTests.voicesBody) }.client
        let name = "legacy-\(UUID().uuidString)"
        let answer = try await client.voices(name)
        #expect(answer.speed == nil)
        #expect(client.cachedSpeed(name) == 1)
    }

    @Test func setSendsOnlyTheSpeedClamped() async throws {
        let server = StubServer { _ in .json(200, Self.body) }
        let answer = try await server.client.setVoiceSpeed("tundra", speed: 9)
        #expect(answer.speed == 1.5)
        let request = try #require(server.requests.first)
        #expect(request.method == "POST")
        #expect(request.path == "/app/v1/voices/tundra")
        let json = try #require(request.json)
        #expect(Set(json.keys) == ["speed"])
        #expect(json["speed"] as? Double == 2, "the app never sends a speed the server refuses")
    }

    @Test func utteranceRateIsNormalAtOneAndMonotonic() {
        #expect(VoiceSpeed.utteranceRate(1) == AVSpeechUtteranceDefaultSpeechRate)
        let rates = VoiceSpeed.steps.map(VoiceSpeed.utteranceRate)
        #expect(rates == rates.sorted() && Set(rates).count == rates.count)
        #expect(VoiceSpeed.utteranceRate(1.5) > AVSpeechUtteranceDefaultSpeechRate)
        #expect(VoiceSpeed.utteranceRate(2) <= AVSpeechUtteranceMaximumSpeechRate)
        #expect(VoiceSpeed.utteranceRate(0.5) >= AVSpeechUtteranceMinimumSpeechRate)
        #expect(VoiceSpeed.utteranceRate(.nan) == AVSpeechUtteranceDefaultSpeechRate)
        let en = Locale(identifier: "en_US")
        #expect(VoiceSpeed.label(1.5, locale: en) == "1.5×" && VoiceSpeed.label(1, locale: en) == "1×")
        #expect(VoiceSpeed.label(0.75, locale: en) == "0.75×")
        #expect(VoiceSpeed.label(1.5, locale: Locale(identifier: "it_IT")) == "1,5×")
    }

    @Test func theGraphPlaysSpeechAtTheSpeedAndBypassesAtNormal() {
        let graph = VoiceAudioGraph(silent: true)
        #expect(graph.speechRate == 1)
        #expect(graph.speechSpeed.bypass)
        graph.speechRate = 1.5
        #expect(graph.speechRate == 1.5)
        #expect(!graph.speechSpeed.bypass)
        #expect(graph.speechSpeed.pitch == 0, "faster, not higher")
        graph.speechRate = 5
        #expect(graph.speechRate == 2)
        graph.speechRate = 1
        #expect(graph.speechSpeed.bypass)
    }

    @Test func theWatchGetsTheSpeedWithTheReply() throws {
        var payload = WatchReplyPayload(instance: "tundra", mid: "m-1", text: "Ciao.", spoken: ["Ciao."],
                                        language: "it-IT", voice: "server:pocket:giovanni", speed: 1.5)
        let data = try PropertyListSerialization.data(fromPropertyList: payload.dictionary, format: .binary, options: 0)
        let back = try #require(PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any])
        #expect(WatchReplyPayload(back) == payload)
        #expect(WatchReplyPayload(back)?.playbackSpeed == 1.5)
        payload.speed = nil
        #expect(payload.dictionary["speed"] == nil)
        #expect(payload.playbackSpeed == 1, "a reply from an older iPhone or Mac plays at normal speed")
    }

    @Test func theWatchReplyCarriesTheInstancesSpeed() async throws {
        let client = StubServer { _ in .json(200, Self.body) }.client
        let reply = await WatchTurn.payload("Hello there.", failure: nil, instance: "tundra", mid: "m-1", client: client,
                                            fallback: .en)
        #expect(reply.speed == 1.5)
        let normal = StubServer { _ in .json(200, ChatStreamClientTests.voicesBody) }.client
        let plain = await WatchTurn.payload("Hello there.", failure: nil, instance: "plain-\(UUID().uuidString)",
                                            mid: "m-1", client: normal, fallback: .en)
        #expect(plain.speed == nil)
    }
}
