import Foundation
import Testing
@testable import SHAFTKit

struct MessageSurfaceTests {
    private func encode(_ surface: MessageSurface) throws -> String {
        String(decoding: try SHAFTJSON.encoder().encode(surface), as: UTF8.self)
    }

    private func form(_ request: StubServer.Request) throws -> ParsedMultipart {
        try ParsedMultipart(body: request.body, contentType: #require(request.header("Content-Type")))
    }

    private func decodedSurface(from json: [String: Any]?) throws -> MessageSurface {
        let value = try #require(json?["surface"])
        let data = try JSONSerialization.data(withJSONObject: value)
        return try SHAFTJSON.decoder().decode(MessageSurface.self, from: data)
    }

    @Test func staticsEncodeWithSortedKeysAndExpectedCapabilities() throws {
        // The Route button of the car's voice screen needs iOS 26.4 (#558).
        if #available(iOS 26.4, *) {
            #expect(try encode(.carplay) == #"{"can":["directions"],"on":"carplay"}"#)
        } else {
            #expect(try encode(.carplay) == #"{"can":[],"on":"carplay"}"#)
        }
        #expect(try encode(.watch) == #"{"can":["directions"],"on":"watch"}"#)
        #expect(try encode(.unknown) == #"{"on":"unknown"}"#)
        #expect(MessageSurface.device.can == [.cards, .documents, .directions])
        #if os(macOS)
        #expect(try encode(.device) == #"{"can":["cards","documents","directions"],"on":"mac"}"#)
        #elseif os(iOS)
        #expect(MessageSurface.device.on == .iphone || MessageSurface.device.on == .ipad)
        #endif
    }

    @Test func iosModelIdentifierSelectsIpadOrIphoneWithAllCapabilities() {
        let ipad = MessageSurface(on: .ipad, can: [.cards, .documents, .directions])
        let iphone = MessageSurface(on: .iphone, can: [.cards, .documents, .directions])
        #expect(MessageSurface.forIOSModel("iPad16,3") == ipad)
        #expect(MessageSurface.forIOSModel("iPad14,1") == ipad)
        #expect(MessageSurface.forIOSModel("iPhone17,1") == iphone)
        #expect(MessageSurface.forIOSModel("iPhone15,2") == iphone)
        #expect(MessageSurface.forIOSModel("") == iphone)
        #expect(MessageSurface.forIOSModel("arm64") == iphone)
    }

    @Test func outgoingMessageRoundTripsSurfaceAndDecodesOlderStoredJSON() throws {
        var message = OutgoingMessage(mid: "with-surface", text: "Hello", voice: true)
        message.surface = .carplay
        let outboxData = try SHAFTJSON.encoder().encode(message)
        #expect(try SHAFTJSON.decoder().decode(OutgoingMessage.self, from: outboxData) == message)
        let plainData = try JSONEncoder().encode(message)
        #expect(try JSONDecoder().decode(OutgoingMessage.self, from: plainData) == message)

        let older = Data(#"{"mid":"old","text":"Hello","mode":"now","quotes":[],"files":[],"voice":false}"#.utf8)
        let expected = OutgoingMessage(mid: "old", text: "Hello")
        #expect(try SHAFTJSON.decoder().decode(OutgoingMessage.self, from: older) == expected)
        #expect(try JSONDecoder().decode(OutgoingMessage.self, from: older) == expected)

        let unknownSurface = Data(
            #"{"mid":"old","text":"Hello","mode":"now","quotes":[],"files":[],"surface":{"on":"future"}}"#.utf8
        )
        #expect(try SHAFTJSON.decoder().decode(OutgoingMessage.self, from: unknownSurface) == expected)
    }

    @Test func sendIncludesDefaultAndOverrideSurfaceAcrossModesAndVoice() async throws {
        let server = StubServer { _ in .json(200, #"{"said":"Sent.","chat":"web-1","file":null}"#) }
        let expectedDevice = try encode(.device)

        var carplay = OutgoingMessage(mid: "m-carplay", text: "From car", mode: .now, voice: true)
        carplay.surface = .carplay
        var shortcut = OutgoingMessage(mid: "m-shortcut", text: "From shortcut", mode: .now)
        shortcut.surface = .unknown

        let messages = [
            OutgoingMessage(mid: "m-now", text: "Typed now", mode: .now),
            OutgoingMessage(mid: "m-queue", text: "Typed queued", mode: .queue),
            OutgoingMessage(mid: "m-bg", text: "Typed cycle", mode: .background),
            OutgoingMessage(mid: "m-voice", text: "Spoken", mode: .now, voice: true),
            carplay,
            shortcut,
        ]
        for message in messages {
            _ = try await server.client.send("example", message)
        }

        let requests = server.requests
        try #require(requests.count == messages.count)
        let surfaces = try requests.map { try #require(try form($0).field("surface")) }
        #expect(surfaces == [
            expectedDevice,
            expectedDevice,
            expectedDevice,
            expectedDevice,
            try encode(.carplay),
            #"{"on":"unknown"}"#,
        ])
    }

    @Test func answerSendsDeviceByDefaultAndPreservesOverride() async throws {
        let server = StubServer { _ in
            .json(200, #"{"said":"answered","answer":{"picked":[0],"ts":"2026-11-03T14:02:11+01:00"}}"#)
        }
        let defaultBody = ChoiceAnswerRequest(cid: "from", file: "q.md", picked: [0], other: nil, mid: "a-1")
        _ = try await server.client.answer("example", defaultBody)

        var overrideBody = ChoiceAnswerRequest(cid: "from", file: "q.md", picked: [1], other: nil, mid: "a-2")
        overrideBody.surface = .unknown
        _ = try await server.client.answer("example", overrideBody)

        let requests = server.requests
        try #require(requests.count == 2)
        #expect(try decodedSurface(from: requests[0].json) == .device)
        #expect(try decodedSurface(from: requests[1].json) == .unknown)
        let unknownObject = try #require(requests[1].json?["surface"] as? [String: Any])
        #expect(Set(unknownObject.keys) == ["on"])
    }

    @Test @MainActor func notificationAnswerSendsUnknownSurface() async throws {
        let server = StubServer { _ in
            .json(200, #"{"said":"answered","answer":{"picked":[0],"ts":"2026-11-03T14:02:11+01:00"}}"#)
        }
        let directory = FileManager.default.temporaryDirectory.appending(path: "surface-notif-\(UUID())")
        defer { try? FileManager.default.removeItem(at: directory) }
        let session = SHAFTSession(
            pairing: PairingStore(store: MemoryCredentialStore(server.credential)),
            outbox: try Outbox(directory: directory),
            drafts: DraftStore(directory: directory),
            session: server.session
        )
        let model = AppModel(session: session)
        let request = ChoiceAnswerRequest(cid: "from", file: "q.md", picked: [0], other: nil, mid: "notif-1")
        await model.answerNotification(request, instance: "example")

        let sent = try #require(server.requests.first { $0.path == "/app/v1/chat/example/answer" })
        #expect(try decodedSurface(from: sent.json) == .unknown)
    }

    @Test func commentReplyAndSendCommentIncludeDeviceSurface() async throws {
        let server = StubServer { _ in .json(200, #"{"said":"sent","thread":"c1"}"#) }
        _ = try await server.client.comment("example", pid: "p-0000000000000001", doc: "plan.md",
                                            anchor: nil, sha: "sha-1", text: "Check", send: "now", cid: "web-1")
        _ = try await server.client.reply("example", pid: "p-0000000000000002", thread: "c1",
                                          text: "More", send: "now", cid: nil)
        _ = try await server.client.sendComment("example", pid: "p-0000000000000003", when: "now", cid: "web-1")

        let requests = server.requests
        try #require(requests.count == 3)
        for request in requests {
            #expect(try decodedSurface(from: request.json) == .device)
        }
        #expect(requests[0].json?["cid"] as? String == "web-1")
        #expect(requests[1].json?.keys.contains("cid") == false)
        #expect(requests[2].json?["cid"] as? String == "web-1")
    }

    @Test func watchTurnSendCarriesWatchSurface() async throws {
        let server = StubServer { _ in .json(200, #"{"said":"sent","chat":"web-1","file":null}"#) }
        _ = try await WatchTurn.send("How did October close?", mid: "watch-surface-1", to: "example",
                                     client: server.client)
        let request = try #require(server.requests.first { $0.path == "/app/v1/chat/example/send" })
        let multipart = try form(request)
        #expect(multipart.field("surface") == #"{"can":["directions"],"on":"watch"}"#)
    }
}
