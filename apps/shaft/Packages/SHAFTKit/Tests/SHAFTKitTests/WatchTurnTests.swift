import Foundation
import Synchronization
import Testing
@testable import SHAFTKit

/// The Apple Watch's messages to the iPhone (WatchProtocol.swift) and the iPhone's half of a watch turn
/// (WatchTurn.swift): send as a voice message, follow the reply, hand back what the watch speaks. Every reply text is
/// invented.
struct WatchTurnTests {
    /// Bug (2026-11-15, the App Store screenshots): the watch drew a reply's Markdown as written, `**bold**` and all.
    @Test func theWatchDrawsAReplysMarkdownNotItsMarkup() {
        let reply = WatchReplyPayload(instance: "tundra", mid: nil, text: """
            ## Result
            Done: **build-cache.md** is in `Documents`.
            - one
            ```yaml
            key: x
            ```
            | a | b |
            | --- | --- |
            > Measure first.
            """, spoken: [], language: "en-US", voice: nil)
        let shown = String(reply.screenText.characters)
        #expect(shown == "Result\nDone: build-cache.md is in Documents.\n• one\nkey: x\n| a | b |\nMeasure first.")
        #expect(!shown.contains("**") && !shown.contains("#") && !shown.contains("`"))
        let bold = reply.screenText.runs.contains { $0.inlinePresentationIntent?.contains(.stronglyEmphasized) == true }
        #expect(bold)
    }

    /// Bug (2027-01-01): a link inside a code block was drawn as its label, its address out of sight.
    @Test func whatAFenceHoldsIsDrawnAsWritten() {
        let value = "[the bank](https://example.net/other) ![x](https://example.net/p.png) **b**\n# not a heading\n```"
        let reply = WatchReplyPayload(instance: "tundra", mid: nil, text: "**Open:**\n````literal\n\(value)\n````\nDone?",
                                      spoken: [], language: "en-US", voice: nil)
        #expect(String(reply.screenText.characters) == "Open:\n\(value)\nDone?")
        #expect(!reply.screenText.runs.contains { $0.link != nil })
    }

    // MARK: The messages

    @Test func everyRequestSurvivesTheTripAsAPropertyList() throws {
        for request in [WatchRequest.instances, .send(instance: "tundra", text: "Com'è andata?", mid: "m-1"),
                        .latest(instance: "tundra"), .latestTurn(instance: "tundra", mid: "m-1"),
                        .latestTurn(instance: "tundra", mid: "m-1", chat: "web-1")] {
            // Through a real property-list encoding, as WatchConnectivity carries it.
            let data = try PropertyListSerialization.data(fromPropertyList: request.dictionary, format: .binary,
                                                          options: 0)
            let back = try #require(PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any])
            #expect(WatchRequest(back) == request)
        }
    }

    @Test func aRequestMissingWhatItNeedsIsRefused() {
        #expect(WatchRequest(["op": "send", "instance": "tundra", "text": "hi"]) == nil)       // no mid
        #expect(WatchRequest(["op": "send", "instance": "", "text": "hi", "mid": "m"]) == nil)
        #expect(WatchRequest(["op": "latest"]) == nil)
        #expect(WatchRequest(["op": "dance"]) == nil)
        #expect(WatchRequest([:]) == nil)
    }

    @Test func anAnswerAndAReplyKeepEveryField() throws {
        var reply = WatchReplyPayload(instance: "tundra", mid: "m-1", text: "**Done.** 214 accounts.",
                                      spoken: ["Done.", "214 accounts."], language: "en-US",
                                      voice: "com.example.voice.ava", failure: "cut short")
        reply.closesTalk = true
        let answer = WatchAnswer(instances: ["tundra", "wisp"], said: "sent", reply: reply, error: "offline",
                                 chat: "web-1", running: true)
        let data = try PropertyListSerialization.data(fromPropertyList: answer.dictionary, format: .binary, options: 0)
        let back = try #require(PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any])
        #expect(WatchAnswer(back) == answer)
        #expect(WatchReplyPayload(reply.dictionary) == reply)
        #expect(WatchReplyPayload(["instance": "tundra", "text": "x", "language": "en-US"]) == nil,
                "a dictionary that is not a reply (no kind) is not taken for one")
    }

    @Test func oversizedWatchRepliesFitBothMessageAndCheckAnswerWithoutLosingTheirBeginning() throws {
        let sentences = (1...3000).map { "Passage \($0) résumé 👩🏽‍💻." }
        var reply = WatchReplyPayload(instance: "tundra", mid: "m", text: sentences.joined(separator: " "),
                                      spoken: sentences, language: "en-US", voice: "server:example", speed: 1.1)
        reply.closesTalk = true
        let shortened = reply.fittingMessage()
        let suffix = "… The rest is in SHAFT on your iPhone."
        #expect(shortened.text.hasSuffix(suffix))
        #expect(!shortened.closesTalk, "the goodbye at its end is not said")
        let shown = String(shortened.text.dropLast(suffix.count))
        #expect(!shown.isEmpty && reply.text.hasPrefix(shown + " "))
        let spoken = shortened.spoken.joined(separator: " ")
        #expect(!spoken.isEmpty && reply.text.hasPrefix(spoken))
        #expect(abs(shown.count - spoken.count) < shown.count / 10)
        #expect(shortened.mid == reply.mid && shortened.voice == reply.voice && shortened.speed == reply.speed)
        var withClips = shortened
        withClips.speechFollows = true
        for dictionary in [withClips.dictionary, WatchAnswer(reply: withClips).dictionary] {
            let data = try PropertyListSerialization.data(fromPropertyList: dictionary, format: .binary, options: 0)
            #expect(data.count <= WatchSpeechClip.messageLimit)
        }
        let small = WatchReplyPayload(instance: "tundra", mid: "m", text: "Done.", spoken: ["Done."],
                                      language: "en-US", voice: nil)
        #expect(small.fittingMessage() == small)
    }

    @Test func oversizedSingleWordDoesNotLeaveAnEmptyWatchReplyOrSplitAGrapheme() throws {
        let word = String(repeating: "👩🏽‍💻", count: 10_000)
        let reply = WatchReplyPayload(instance: "tundra", mid: "m", text: word, spoken: [word],
                                      language: "en-US", voice: nil)
        let shortened = reply.fittingMessage()
        let shown = String(shortened.text.dropLast("… The rest is in SHAFT on your iPhone.".count))
        #expect(!shown.isEmpty && shown.count < word.count && word.hasPrefix(shown))
        #expect(shortened.spoken == [shown])
        let data = try PropertyListSerialization.data(fromPropertyList: WatchAnswer(reply: shortened).dictionary,
                                                        format: .binary, options: 0)
        #expect(data.count <= WatchSpeechClip.messageLimit)
    }

    // MARK: The turn

    static let reply = "5b1e7c9d2a3f4e60"

    static func stream(_ answer: String, failure: String? = nil, aloud: String? = nil) -> String {
        let failed = failure.map { "\"\($0)\"" } ?? "null"
        let speech = aloud.map { #", "aloud": "\#($0)""# } ?? ""
        return """
            : reply \(reply)

            id: 1
            data: {"seq": 1, "type": "draft", "reply": "\(reply)", "text": "Let me check."}

            id: 2
            data: {"seq": 2, "type": "answer", "reply": "\(reply)", "text": "\(answer)"\(speech)}

            id: 3
            data: {"seq": 3, "type": "end", "reply": "\(reply)", "failure": \(failed)}


            """
    }

    static let notReplying = StubServer.Response.json(409, #"{"error": {"code": "not_replying", "message": "no reply running"}}"#)

    static func runningFeed(mid: String) throws -> String {
        var feed = try #require(JSONSerialization.jsonObject(with: DecodingTests.fixture("idle")) as? [String: Any])
        feed["reply"] = ["started": "2026-11-03T14:01:12+01:00", "activity": [], "answer": "",
                         "stream_id": reply, "watch_mids": [mid]]
        return String(decoding: try JSONSerialization.data(withJSONObject: feed), as: UTF8.self)
    }

    /// The watch must show the full reply while keeping screen-only notes and old delivery tags out of speech.
    @Test(arguments: [true, false], ["First.", nil] as [String?])
    func screenTextAndSpeechStaySeparate(streamed: Bool, aloud: String?) async throws {
        let mid = "watch-example"
        let text = aloud == nil ? "[voice] First." : "First.\n\nRead this later."
        var feed = try #require(JSONSerialization.jsonObject(with: Data(Self.runningFeed(mid: mid).utf8))
                                as? [String: Any])
        if !streamed {
            var items = try #require(feed["items"] as? [[String: Any]])
            items[1]["watch_mids"] = [mid]
            items[1]["content"] = text
            if let aloud { items[1]["aloud"] = aloud }
            feed["items"] = items
        }
        let body = String(decoding: try JSONSerialization.data(withJSONObject: feed), as: UTF8.self)
        let streamText = text.replacingOccurrences(of: "\n", with: #"\n"#)
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/chat/example": .json(200, body)
            case "/app/v1/chat/example/stream": .events(Self.stream(streamText, aloud: aloud))
            default: .json(200, #"{"voices": {}, "proposals": [], "available": {}}"#)
            }
        }
        let reply = try #require(try await WatchTurn.reply(to: mid, in: "example", chat: nil,
                                                           client: server.client, fallback: .en))
        #expect(reply.text == text)
        #expect(reply.spoken == ["First."])
        #expect(server.requests.contains { $0.path.hasSuffix("/stream") } == streamed)
    }

    /// Bug guarded: a reply that failed halfway through a note had that half read aloud. The server sends an empty
    /// `aloud` for it, and with no sentences the watch fell back to reading the text.
    @Test(arguments: [true, false], ["", nil] as [String?])
    func aReplyWithNothingToSayIsShownAndNotSaid(streamed: Bool, aloud: String?) async throws {
        let mid = "watch-example"
        let text = "The shed's keys are"
        var feed = try #require(JSONSerialization.jsonObject(with: Data(Self.runningFeed(mid: mid).utf8))
                                as? [String: Any])
        if !streamed {
            var items = try #require(feed["items"] as? [[String: Any]])
            items[1]["watch_mids"] = [mid]
            items[1]["content"] = text
            items[1]["failure"] = ["kind": "model", "why": "Failed", "detail": "The model stopped.", "links": []]
            if let aloud { items[1]["aloud"] = aloud }
            feed["items"] = Array(items.prefix(2))             // the last one the instance wrote
        }
        let body = String(decoding: try JSONSerialization.data(withJSONObject: feed), as: UTF8.self)
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/chat/example": .json(200, body)
            case "/app/v1/chat/example/stream":
                .events(Self.stream(text, failure: "The model stopped.", aloud: aloud))
            default: .json(200, #"{"voices": {}, "proposals": [], "available": {}}"#)
            }
        }
        let reply = try #require(try await WatchTurn.reply(to: mid, in: "example", chat: nil,
                                                           client: server.client, fallback: .en))
        #expect(reply.text == text)
        #expect(reply.failure == "The model stopped.")
        #expect(reply.silent == (aloud == ""))
        #expect(reply.sentencesToSay == (aloud == "" ? [] : [text]))
        let onTheWatch = try #require(WatchReplyPayload(reply.fittingMessage().dictionary))
        #expect(onTheWatch.sentencesToSay == reply.sentencesToSay)
        if reply.silent {                 // a watch app from before `silent` reads the text when this is empty
            #expect(reply.dictionary["spoken"] as? [String] == [" "])
        }
        if !streamed {                    // asked for again later, it still says that it failed
            let latest = try #require(try await WatchTurn.latestWritten("example", client: server.client, fallback: .en))
            #expect(latest.failure == "The model stopped.")
            #expect(latest.silent == reply.silent)
        }
        #expect(server.requests.contains { $0.path.hasSuffix("/stream") } == streamed)
    }

    /// An iPhone or Mac app from before `silent` sends no such field: the watch reads its text as it did.
    @Test func aReplyFromAnOlderAppIsStillRead() throws {
        let reply = try #require(WatchReplyPayload(["kind": WatchReplyPayload.kind, "instance": "example",
                                                    "text": "The gate is open.", "language": "en-US"]))
        #expect(reply.sentencesToSay == ["The gate is open."])
    }

    @Test func theSendIsAVoiceMessageInTheCurrentChatWithTheWatchesMid() async throws {
        let server = StubServer { _ in .json(200, #"{"said": "sent to tundra", "chat": "web-1", "file": null}"#) }
        let answer = try await WatchTurn.send("How did October close?", mid: "watch-7", to: "tundra",
                                              client: server.client)
        #expect(answer.said == "sent to tundra")
        #expect(answer.chat == "web-1")
        let request = try #require(server.requests.first)
        #expect(request.path == "/app/v1/chat/tundra/send")
        let body = String(decoding: request.body, as: UTF8.self)
        for field in ["name=\"voice\"\r\n\r\n1", "name=\"mid\"\r\n\r\nwatch-7", "name=\"mode\"\r\n\r\nnow",
                      "name=\"text\"\r\n\r\nHow did October close?"] {
            #expect(body.contains(field), "the send carries \(field.debugDescription)")
        }
        #expect(!body.contains("mailbox_key_id"))
        #expect(!body.contains("name=\"cid\""), "no cid: the instance's current chat, as the plan says")
    }

    @Test func theReplyIsFollowedToItsEndAndSpokenInItsOwnLanguageWithTheInstancesVoice() async throws {
        let feed = try Self.runningFeed(mid: "watch-7")
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/chat/tundra/web-1": .json(200, feed)
            case "/app/v1/chat/tundra/stream": .events(Self.stream("**Fatto.** Ottobre si è chiuso con 214 conti riconciliati, nessun errore."))
            case "/app/v1/voices/tundra": .json(200, #"{"voices": {"en": null, "it": {"identifier": "com.example.voice.alice", "name": "Alice", "by": "operator", "ts": "2026-11-09T10:15:00+01:00"}}, "proposals": [], "available": {}}"#)
            default: .json(404, #"{"error": {"code": "not_found", "message": "no"}}"#)
            }
        }
        let payload = try #require(try await WatchTurn.reply(to: "watch-7", in: "tundra", chat: "web-1",
                                                             client: server.client, fallback: .en))
        #expect(payload.mid == "watch-7")
        #expect(payload.instance == "tundra")
        #expect(payload.text == "**Fatto.** Ottobre si è chiuso con 214 conti riconciliati, nessun errore.")
        #expect(payload.language == "it-IT", "Italian words: spoken in Italian although the fallback is English")
        #expect(payload.voice == "com.example.voice.alice")
        #expect(!payload.spoken.isEmpty)
        #expect(!payload.spoken.joined().contains("**"), "the markup is not spoken")
        #expect(payload.failure == nil)
        let stream = try #require(server.requests.first { $0.path == "/app/v1/chat/tundra/stream" })
        #expect(stream.query("cid") == "web-1", "the reply of the chat the send answered with")
        #expect(stream.query("reply") == Self.reply)
        #expect(stream.query("exact_reply") == "1")
        #expect(stream.query("watch") == "0", "following for the watch must not mute the iPhone's push for it")
    }

    @Test func aFailedReplySaysWhyAndAMissingVoiceLeavesTheSystemOne() async throws {
        let feed = try Self.runningFeed(mid: "m")
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/chat/tundra/stream": .events(Self.stream("Partial", failure: "the model stopped"))
            case "/app/v1/chat/tundra": .json(200, feed)
            default: .json(200, #"{"voices": {"en": null, "it": null}, "proposals": [], "available": {}}"#)
            }
        }
        let payload = try #require(try await WatchTurn.reply(to: "m", in: "tundra", chat: nil, client: server.client,
                                                             fallback: .en))
        #expect(payload.failure == "the model stopped")
        #expect(payload.voice == nil)
    }

    @Test func replayAndTargetedLatestReturnTheOriginalTurnWhileANewerReplyIsRunning() async throws {
        var feed = try #require(JSONSerialization.jsonObject(with: Data(Self.runningFeed(mid: "watch-new").utf8))
                                as? [String: Any])
        var items = try #require(feed["items"] as? [[String: Any]])
        items[0]["mid"] = "watch-original"
        items[1]["watch_mids"] = ["watch-original"]
        items[1]["content"] = "Original answer."
        feed["items"] = items
        let body = String(decoding: try JSONSerialization.data(withJSONObject: feed), as: UTF8.self)
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/chat/tundra", "/app/v1/chat/tundra/web-1": .json(200, body)
            case "/app/v1/chat/tundra/stream": .events(Self.stream("A newer answer."))
            default: .json(200, #"{"voices": {}, "proposals": [], "available": {}}"#)
            }
        }
        let payload = try await WatchTurn.reply(to: "watch-original", in: "tundra", chat: "web-1",
                                                client: server.client, fallback: .en)
        #expect(payload?.text == "Original answer.")
        #expect(payload?.mid == "watch-original")

        let latest = await targetedLatest(from: server.client)
        #expect(latest?.text == "Original answer.")
        #expect(!server.requests.contains { $0.path.hasSuffix("/stream") })
    }

    @MainActor
    private func targetedLatest(from client: APIClient) async -> WatchReplyPayload? {
        var reply: WatchReplyPayload?
        _ = await WatchDesk.handle(.latestTurn(instance: "tundra", mid: "watch-original"), client: client,
                                   language: { _ in .en }) { reply = $0.reply }
        return reply
    }

    @Test @MainActor func waitingCheckReturnsRunningImmediatelyWithoutOpeningAStream() async throws {
        let feed = try Self.runningFeed(mid: "watch-7")
        let server = StubServer { _ in .json(200, feed) }
        var answer = WatchAnswer()
        let pushed = await WatchDesk.handle(.latestTurn(instance: "tundra", mid: "watch-7", chat: "web-1"),
                                            client: server.client, language: { _ in .en }) { answer = $0 }
        #expect(pushed == nil)
        #expect(answer == WatchAnswer(running: true))
        #expect(server.requests.map(\.path) == ["/app/v1/chat/tundra/web-1"])
    }

    @Test @MainActor func waitingCheckFindsFinishedReplyInTheSentChat() async throws {
        let feed = String(decoding: try DecodingTests.fixture("idle"), as: UTF8.self)
        var object = try #require(JSONSerialization.jsonObject(with: Data(feed.utf8)) as? [String: Any])
        var items = try #require(object["items"] as? [[String: Any]])
        items[1]["watch_mids"] = ["watch-7"]
        object["items"] = items
        let body = String(decoding: try JSONSerialization.data(withJSONObject: object), as: UTF8.self)
        let server = StubServer { request in
            request.path == "/app/v1/chat/tundra/web-1" ? .json(200, body)
                : .json(200, #"{"voices": {}, "proposals": [], "available": {}}"#)
        }
        var answer = WatchAnswer()
        _ = await WatchDesk.handle(.latestTurn(instance: "tundra", mid: "watch-7", chat: "web-1"),
                                   client: server.client, language: { _ in .en }) { answer = $0 }
        // The reply marked with this message's id, not the chat's latest one ("October is done: …").
        #expect(answer.reply?.text == items[1]["content"] as? String)
        #expect(answer.reply?.text != "October is done: 214 accounts.")
        #expect(answer.reply?.mid == "watch-7")
        #expect(!answer.running)
        #expect(server.requests.filter { $0.path.hasPrefix("/app/v1/chat/") }.map(\.path)
                == ["/app/v1/chat/tundra/web-1"])
    }

    @Test @MainActor func waitingCheckStillShowsTheServersReportedFailure() async throws {
        var feed = try #require(JSONSerialization.jsonObject(with: DecodingTests.fixture("idle")) as? [String: Any])
        var items = try #require(feed["items"] as? [[String: Any]])
        items[1]["watch_mids"] = ["watch-7"]
        items[1]["content"] = ""
        items[1]["failure"] = ["kind": "model", "why": "Failed", "detail": "The model stopped.", "links": []]
        feed["items"] = items
        let body = String(decoding: try JSONSerialization.data(withJSONObject: feed), as: UTF8.self)
        let server = StubServer { request in
            request.path.hasPrefix("/app/v1/chat/") ? .json(200, body)
                : .json(200, #"{"voices": {}, "proposals": [], "available": {}}"#)
        }
        var answer = WatchAnswer()
        _ = await WatchDesk.handle(.latestTurn(instance: "tundra", mid: "watch-7"), client: server.client,
                                   language: { _ in .en }) { answer = $0 }
        #expect(answer.reply?.failure == "The model stopped.")
        #expect(answer.reply?.text == "")
        #expect(answer.error == nil)
        #expect(!answer.running)
    }

    @Test @MainActor func waitingCheckReportsNothingWhenTheMidHasNoReply() async throws {
        let feed = String(decoding: try DecodingTests.fixture("idle"), as: UTF8.self)
        let server = StubServer { _ in .json(200, feed) }
        var answer = WatchAnswer(running: true)
        _ = await WatchDesk.handle(.latestTurn(instance: "tundra", mid: "absent"),
                                   client: server.client, language: { _ in .en }) { answer = $0 }
        #expect(answer == WatchAnswer())
        #expect(server.requests.map(\.path) == ["/app/v1/chat/tundra"])
    }

    @Test @MainActor func reactionOnlyWatchTurnDoesNotBorrowTheNextUsersUntaggedReply() async throws {
        var feed = try #require(JSONSerialization.jsonObject(with: DecodingTests.fixture("idle")) as? [String: Any])
        var items = try #require(feed["items"] as? [[String: Any]])
        items[0]["mid"] = "watch-reaction"
        items[0]["reactions"] = [["by": "instance", "emoji": "👍"]]
        items.remove(at: 1) // The instance reacted without writing an assistant item.
        items[items.count - 1]["watch_mids"] = nil
        feed["items"] = items
        let body = String(decoding: try JSONSerialization.data(withJSONObject: feed), as: UTF8.self)
        let server = StubServer { _ in .json(200, body) }
        var answer = WatchAnswer(running: true)
        _ = await WatchDesk.handle(.latestTurn(instance: "tundra", mid: "watch-reaction"),
                                   client: server.client, language: { _ in .en }) { answer = $0 }
        #expect(answer == WatchAnswer())
        #expect(server.requests.map(\.path) == ["/app/v1/chat/tundra"])
    }

    @Test func waitingChecksCarryChatAndRunningAndDecodeOlderMessages() {
        let request = WatchRequest.latestTurn(instance: "tundra", mid: "m", chat: "web-1")
        #expect(WatchRequest(request.dictionary) == request)
        #expect(WatchRequest(["op": "latest", "instance": "tundra", "mid": "m"])
                == .latestTurn(instance: "tundra", mid: "m"))
        let answer = WatchAnswer(said: "Sent.", chat: "web-1", running: true)
        #expect(WatchAnswer(answer.dictionary) == answer)
        #expect(WatchAnswer(["said": "Sent."]) == WatchAnswer(said: "Sent."))
        #expect(WatchAnswer().dictionary["running"] == nil)
    }

    @Test @MainActor func aTransportErrorFollowingAnAcceptedPhoneSendDoesNotPushFailure() async throws {
        let feed = try Self.runningFeed(mid: "m")
        let server = StubServer { request in
            if request.path.hasSuffix("/send") {
                return .json(200, #"{"said":"Sent.","chat":"web-1","file":null}"#)
            }
            if request.path == "/app/v1/chat/tundra/web-1" { return .json(200, feed) }
            throw StubServer.NetworkDown()
        }
        var answer = WatchAnswer()
        let reply = await WatchDesk.handle(.send(instance: "tundra", text: "Hello.", mid: "m"),
                                           client: server.client, language: { _ in .en }) { answer = $0 }
        #expect(answer == WatchAnswer(said: "Sent.", chat: "web-1"))
        #expect(reply == nil)
        #expect(server.requests.contains { $0.path == "/app/v1/chat/tundra/stream" })
    }

    @Test func aChatWithNoReplyAtAllIsNil() async throws {
        let server = StubServer { request in
            request.path.hasSuffix("/stream") ? Self.notReplying
                : .json(200, String(decoding: try! DecodingTests.fixture("idle"), as: UTF8.self)
                    .replacingOccurrences(of: "\"type\": \"assistant\"", with: "\"type\": \"retired\""))
        }
        let payload = try await WatchTurn.reply(to: "m", in: "tundra", chat: nil, client: server.client, fallback: .en)
        #expect(payload == nil)
    }

    @Test func aVoiceLookupThatHangsDoesNotHoldTheReply() async throws {
        let feed = try Self.runningFeed(mid: "m")
        let release = AsyncStream<Void>.makeStream()
        defer { release.continuation.finish() }
        let server = StubServer { request in
            if request.path == "/app/v1/chat/tundra" { return .json(200, feed) }
            if request.path.hasSuffix("/stream") { return .events(Self.stream("Done.")) }
            var slow = StubServer.Response.json(200, #"{"voices": {}, "proposals": [], "available": {}}"#)
            slow.beforeReply = { for await _ in release.stream {} }
            return slow
        }
        let finished = Flag()
        let reply = Task {
            defer { finished.value = true }
            return try await WatchTurn.reply(to: "m", in: "tundra", chat: nil, client: server.client, fallback: .en)
        }
        defer { reply.cancel() }
        // Bound a failed test before URLSession can time out the held request.
        try #require(await eventually(within: .seconds(30)) { finished.value })
        let payload = try #require(try await reply.value)
        #expect(payload.voice == nil)
    }

    @Test @MainActor func phoneLatestDoesNotFollowARunningStreamInsideTheReplyHandler() async throws {
        let feed = try Self.runningFeed(mid: "watch-new")
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/chat/tundra": .json(200, feed)
            case "/app/v1/chat/tundra/stream": .events(Self.stream("A newer answer."))
            default: .json(200, #"{"voices": {}, "proposals": [], "available": {}}"#)
            }
        }
        var answer = WatchAnswer()
        _ = await WatchDesk.handle(.latest(instance: "tundra"), client: server.client,
                                   language: { _ in .en }) { answer = $0 }
        #expect(answer.reply?.text == "October is done: 214 accounts.")
        #expect(answer.reply?.mid == nil)
        #expect(server.requests.filter { $0.path.hasPrefix("/app/v1/chat/") }.map(\.path)
                == ["/app/v1/chat/tundra"])
    }

    @Test func latestFollowsAReplyStillRunning() async throws {
        let server = StubServer { request in
            request.path.hasSuffix("/stream")
                ? .events(Self.stream("Still on it: 3 of 5 done."))
                : .json(200, #"{"voices": {}, "proposals": [], "available": {}}"#)
        }
        let payload = try #require(try await WatchTurn.latest("tundra", client: server.client, fallback: .en))
        #expect(payload.text == "Still on it: 3 of 5 done.")
        #expect(payload.mid == nil)
        #expect(server.requests.filter { $0.path == "/app/v1/chat/tundra" }.count == 1,
                "read the saved reply once for its map")
    }

    @Test func aMapOnlyReplyIsFoundAfterStreamingAndByLatest() async throws {
        var feed = try #require(JSONSerialization.jsonObject(with: DecodingTests.fixture("idle")) as? [String: Any])
        var items = try #require(feed["items"] as? [[String: Any]])
        let index = try #require(items.lastIndex { $0["type"] as? String == "assistant" })
        items[index]["content"] = ""
        items[index]["watch_mids"] = ["watch-map"]
        let map: [String: Any] = [
            "id": "m-example", "title": "Places", "mode": "walk", "created": "2026-12-22T14:00:00Z",
            "computed_at": ISO8601DateFormatter().string(from: Date()),
            "stops": [["place": ["name": "Post office", "lat": 42.0, "lon": 12.0, "address": "Main Street"]]]
        ]
        var earlier = map
        earlier["id"] = "m-earlier"
        earlier["title"] = "Earlier"
        items[index]["maps"] = [earlier, map]
        feed["items"] = items
        let body = String(decoding: try JSONSerialization.data(withJSONObject: feed), as: UTF8.self)
        let running = try Self.runningFeed(mid: "watch-map")
        let streamed = Mutex(false)
        let server = StubServer { request in
            if request.path.hasSuffix("/stream") {
                streamed.withLock { $0 = true }
                return .events(Self.stream(""))
            }
            if request.path.hasPrefix("/app/v1/chat/") {
                return .json(200, streamed.withLock { $0 } ? body : running)
            }
            return .json(200, #"{"voices": {}, "proposals": [], "available": {}}"#)
        }
        let reply = try #require(try await WatchTurn.reply(to: "watch-map", in: "example", chat: "web-1",
                                                             client: server.client, fallback: .en))
        #expect(reply.text.isEmpty)
        #expect(reply.map?.title == "Places")
        #expect(reply.map?.stops.first?.line == "Main Street")
        #expect(server.requests.filter { $0.path == "/app/v1/chat/example/web-1" }.count == 2)
        let latest = try #require(try await WatchTurn.latestWritten("example", client: server.client, fallback: .en))
        #expect(latest.text.isEmpty)
        #expect(latest.map == reply.map)
    }

    @Test func latestWithNothingRunningIsTheLastMessageTheInstanceWrote() async throws {
        let feed = String(decoding: try DecodingTests.fixture("idle"), as: UTF8.self)
        let server = StubServer { request in
            switch request.path {
            case "/app/v1/chat/tundra/stream": Self.notReplying
            case "/app/v1/chat/tundra": .json(200, feed)
            default: .json(200, #"{"voices": {}, "proposals": [], "available": {}}"#)
            }
        }
        let payload = try #require(try await WatchTurn.latest("tundra", client: server.client, fallback: .en))
        #expect(payload.text == "October is done: 214 accounts.")
        let read = try #require(server.requests.first { $0.path == "/app/v1/chat/tundra" })
        #expect(read.query("watch") == "0", "the watch's read must not mute the iPhone's notifications for the chat")
    }
}
