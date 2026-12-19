import Foundation
import Testing
@testable import SHAFTKit

// VoiceSession against a stub server whose answers the test holds: a turn talked over before its send has answered.
// The state machine alone cannot show these: they are about the order the session's requests and their answers come
// in (Codex review of the barge-in change, 2026-12-02).

/// The microphone, driven by the test.
private final class PushedTranscriber: TranscriptSource, @unchecked Sendable {
    private let lock = NSLock()
    private var onResult: (@Sendable (TranscriptEvent) -> Void)?
    private let finalOnFinish: String?
    private let finishGate: Gate?
    private var calls: [String] = []

    init(finalOnFinish: String? = nil, finishGate: Gate? = nil) {
        self.finalOnFinish = finalOnFinish
        self.finishGate = finishGate
    }

    var captureCalls: [String] { lock.withLock { calls } }

    func start(language: VoiceLanguage, onResult: @escaping @Sendable (TranscriptEvent) -> Void) async throws {
        lock.withLock {
            calls.append("start-called")
            self.onResult = onResult
        }
    }

    func stop() async { lock.withLock { onResult = nil } }

    func finish() async {
        lock.withLock { calls.append("finish-began") }
        await finishGate?.wait()
        if let finalOnFinish { say(finalOnFinish) }
        await stop()
        lock.withLock { calls.append("finish-ended") }
    }

    func say(_ text: String, isFinal: Bool = true) {
        let deliver = lock.withLock { onResult }
        deliver?(TranscriptEvent(text: text, isFinal: isFinal, at: VoiceClock.now()))
    }
}

/// Speech that "plays" each utterance at once, logging what was queued.
private final class LoggedSpeech: SpeechOutput, @unchecked Sendable {
    private let lock = NSLock()
    private var queued: [String] = []
    private var identifier: String?
    private let standInName: String?

    init(standInName: String? = nil) { self.standInName = standInName }

    var said: [String] { lock.withLock { queued } }

    var selectedIdentifier: String? { lock.withLock { identifier } }

    func useVoice(identifier: String?, name: String?, language: VoiceLanguage) -> String? {
        lock.withLock { self.identifier = identifier }
        return standInName.map { "Missing voice. \($0) speaks." }
    }

    func prepareVoice(identifier: String?, name: String?, language: VoiceLanguage) async
        -> (message: String?, standInName: String?) {
        (useVoice(identifier: identifier, name: name, language: language), standInName)
    }

    func speak(id: Int, text: String, onStart: @escaping @Sendable (Int) -> Void,
               onFinish: @escaping @Sendable (Int) -> Void) {
        lock.withLock { queued.append(text) }
        onStart(id)
        onFinish(id)
    }

    func stopAll() {}
}

private final class NoSounds: VoiceSounds, @unchecked Sendable {
    func working(_ on: Bool) {}
    func waiting(_ on: Bool) {}
    func duckWorking(_ ducked: Bool) {}
    func setWorkingVolume(_ volume: Float) {}
    func earcon(_ state: VoiceState) {}
}

/// A flag that holds a stub answer or a transcriber flush until the test releases it.
private final class Gate: @unchecked Sendable {
    private let lock = NSLock()
    private var open = false

    func release() { lock.withLock { open = true } }

    func wait() async {
        while !lock.withLock({ open }) { try? await Task.sleep(for: .milliseconds(10)) }
    }
}

private func events(_ reply: String, _ text: String) -> StubServer.Response {
    let lines = [
        #"{"seq":1,"type":"draft","reply":"\#(reply)","text":"\#(text)"}"#,
        #"{"seq":2,"type":"step_end","reply":"\#(reply)","answer":true}"#,
        #"{"seq":3,"type":"answer","reply":"\#(reply)","text":"\#(text)"}"#,
        #"{"seq":4,"type":"end","reply":"\#(reply)","failure":null}"#,
    ]
    let body = lines.enumerated().map { "id: \($0.offset + 1)\ndata: \($0.element)\n\n" }.joined()
    return .events(": reply \(reply)\n\n" + body)
}

@MainActor
private func waitFor(_ what: String, _ done: @MainActor () -> Bool) async throws {
    try #require(await eventually { done() }, "timed out waiting for \(what)")
}

@MainActor
struct VoiceSessionOrderTests {
    nonisolated private static let malcolm = "com.apple.voice.premium.en-GB.Malcolm"
    nonisolated private static let assignedVoice = """
        {"voices":{"en":{"identifier":"\(malcolm)","name":"Jamie (Premium)","by":"operator",
          "ts":"2026-12-02T10:00:00Z"},"it":null},"proposals":[],"available":{}}
        """

    @Test("CarPlay spoke en-US instead of the instance's en-GB voice (2026-12-02). A failed lookup uses the last assignment.",
          arguments: [false, true])
    func failedLookupKeepsAssignment(reopen: Bool) async throws {
        let server = StubServer { _ in .json(200, Self.assignedVoice) }
        let client = server.client
        let key = "voice.assigned.\(LocalFiles.serverOrigin(server.baseURL))/example"
        defer { UserDefaults.standard.removeObject(forKey: key) }
        _ = try await client.voices("example")
        server.setAnswer { _ in .json(503, "{}") }

        let active = reopen ? server.client : client
        if reopen { #expect(active.knownVoices("example") == nil) }
        let speech = LoggedSpeech()
        let session = VoiceSession(client: active, instance: "example", instanceName: "Example", language: .en,
                                   transcriber: PushedTranscriber(), speech: speech, sounds: NoSounds())
        session.voiceLookupTimeout = .seconds(60)
        try await session.start()
        #expect(speech.selectedIdentifier == Self.malcolm)
        let lookups = server.requests.map(\.path).filter { !$0.hasSuffix("/voice/warm") }       // sent beside the lookup
        #expect(lookups == ["/app/v1/voices/example", "/app/v1/voices/example"])
        await session.end()
    }

    @Test("CarPlay spoke en-US instead of the instance's en-GB voice (2026-12-02). The car announces a stand-in once, including after takeover.",
          arguments: [false, true], [false, true])
    func carAnnouncesOnlyAStandIn(startsInCar: Bool, hasStandIn: Bool) async throws {
        let server = StubServer { _ in .json(200, Self.assignedVoice) }
        let key = "voice.assigned.\(LocalFiles.serverOrigin(server.baseURL))/example"
        defer { UserDefaults.standard.removeObject(forKey: key) }
        let transcriber = PushedTranscriber()
        let speech = LoggedSpeech(standInName: hasStandIn ? "Daniel (Enhanced)" : nil)
        let session = VoiceSession(client: server.client, instance: "example", instanceName: "Example", language: .en,
                                   tuning: VoiceTuning(autoSend: false), transcriber: transcriber,
                                   speech: speech, sounds: NoSounds())
        session.voiceLookupTimeout = .seconds(60)
        session.shownInCar = startsInCar
        try await session.start()
        defer { Task { await session.end() } }
        try await waitFor("initial listening") { session.state == .listening }
        #expect(speech.selectedIdentifier == Self.malcolm)
        let expected = ["Jamie is not on this iPhone, so Daniel is speaking."]
        #expect(speech.said == (startsInCar && hasStandIn ? expected : []))

        session.shownInCar = true
        session.shownInCar = false
        session.shownInCar = true
        transcriber.say("Here is a new question.")
        try await waitFor("you talking") { session.state == .userTalking }
        #expect(speech.said == (hasStandIn ? expected : []))
    }

    @Test(arguments: [false, true])
    func photoGoesWithNextTurnOnlyOnce(firstFails: Bool) async throws {
        let server = StubServer { request in
            if request.path.hasSuffix("/send") {
                let body = String(decoding: request.body, as: UTF8.self)
                return .json(firstFails && body.contains("first question") ? 503 : 200,
                             #"{"said":"sent","chat":"web-1","file":null}"#)
            }
            if request.path.hasSuffix("/stream") { return events("aaaaaaaaaaaaaaaa", "Answer.") }
            return .json(404, "{}")
        }
        let transcriber = PushedTranscriber()
        let speech = LoggedSpeech()
        let session = VoiceSession(client: server.client, instance: "example", instanceName: "Example", language: .en,
                                   tuning: VoiceTuning(endpointS: 0.7), transcriber: transcriber,
                                   speech: speech, sounds: NoSounds())
        try await session.start()
        defer { Task { await session.end() } }
        transcriber.say("first question")
        try await waitFor("first words") { session.transcript == "first question" }
        try #require(session.attachPhoto(data: Data("photo bytes".utf8), name: "photo.jpg"))
        let file = try #require(session.pendingPhotos.first)
        try await waitFor("first send started") { server.requests.contains { $0.path.hasSuffix("/send") } }
        try await waitFor("first send complete") {
            firstFails ? session.pendingPhotos == [file] : !FileManager.default.fileExists(atPath: file.fileURL.path)
        }
        try await waitFor("listening again") { session.state == .listening }
        transcriber.say("second question")
        try await waitFor("second words") { session.transcript == "second question" }
        try await waitFor("two sends") { server.requests.filter { $0.path.hasSuffix("/send") }.count == 2 }
        let bodies = server.requests.filter { $0.path.hasSuffix("/send") }.map { String(decoding: $0.body, as: UTF8.self) }
        #expect(bodies[0].contains("photo bytes"))
        #expect(bodies[0].contains("filename=\"photo.jpg\""))
        #expect(bodies[1].contains("photo bytes") == firstFails)
        try await waitFor("photo deleted") { !FileManager.default.fileExists(atPath: file.fileURL.path) }
        #expect(session.pendingPhotos.isEmpty)
    }

    @Test func photoAloneWaitsForSendAndEndDropsPendingPhotos() async throws {
        let server = StubServer { request in
            if request.path.hasSuffix("/send") { return .json(200, #"{"said":"sent","chat":"web-1","file":null}"#) }
            if request.path.hasSuffix("/stream") { return events("aaaaaaaaaaaaaaaa", "Answer.") }
            return .json(404, "{}")
        }
        let session = VoiceSession(client: server.client, instance: "example", instanceName: "Example", language: .en,
                                   tuning: VoiceTuning(endpointS: 0.3), transcriber: PushedTranscriber(),
                                   speech: LoggedSpeech(), sounds: NoSounds())
        try await session.start()
        defer { Task { await session.end() } }
        try await waitFor("listening") { session.state == .listening }
        try #require(session.attachPhoto(data: Data("removed bytes".utf8), name: "removed.jpg"))
        let removed = try #require(session.pendingPhotos.first)
        session.removePhoto(removed)
        #expect(!FileManager.default.fileExists(atPath: removed.fileURL.path))
        try #require(session.attachPhoto(data: Data("photo bytes".utf8), name: "photo.jpg"))
        try await Task.sleep(for: .milliseconds(500))
        #expect(!server.requests.contains { $0.path.hasSuffix("/send") })
        session.setAutoSend(false)
        session.submit()
        try await waitFor("photo-only send") { server.requests.contains { $0.path.hasSuffix("/send") } }
        let send = try #require(server.requests.first { $0.path.hasSuffix("/send") })
        let body = String(decoding: send.body, as: UTF8.self)
        #expect(body.contains("name=\"text\"\r\n\r\n\r\n"))
        #expect(body.contains("photo bytes"))
        #expect(!body.contains("removed bytes"))
        try #require(session.attachPhoto(data: Data("unsent bytes".utf8), name: "unsent.jpg"))
        let unsent = try #require(session.pendingPhotos.first)
        await session.end()
        #expect(session.pendingPhotos.isEmpty)
        #expect(!FileManager.default.fileExists(atPath: unsent.fileURL.path))
        #expect(server.requests.filter { $0.path.hasSuffix("/send") }.count == 1)
    }

    @Test func anAdditionCarriesThePendingPhoto() async throws {
        let gate = Gate()
        let server = StubServer { request in
            if request.path.hasSuffix("/send") {
                var response = StubServer.Response.json(200, #"{"said":"sent","chat":"web-1","file":null}"#)
                if String(decoding: request.body, as: UTF8.self).contains("first question") {
                    response.beforeReply = { await gate.wait() }
                }
                return response
            }
            if request.path.hasSuffix("/stream") { return events("aaaaaaaaaaaaaaaa", "Answer.") }
            return .json(404, "{}")
        }
        let transcriber = PushedTranscriber()
        let session = VoiceSession(client: server.client, instance: "example", instanceName: "Example", language: .en,
                                   tuning: VoiceTuning(autoSend: false), transcriber: transcriber,
                                   speech: LoggedSpeech(), sounds: NoSounds())
        try await session.start()
        defer { Task { await session.end() } }
        defer { gate.release() }
        transcriber.say("first question")
        try await waitFor("first words") { session.transcript == "first question" }
        session.submit()
        try await waitFor("thinking") { session.state == .thinking }
        session.add()
        try await waitFor("adding") { session.state == .userTalking }
        try #require(session.attachPhoto(data: Data("photo bytes".utf8), name: "photo.jpg"))
        transcriber.say("look at this")
        try await waitFor("addition words") { session.transcript == "look at this" }
        session.submit()
        gate.release()
        try await waitFor("two sends") { server.requests.filter { $0.path.hasSuffix("/send") }.count == 2 }
        let bodies = server.requests.filter { $0.path.hasSuffix("/send") }.map { String(decoding: $0.body, as: UTF8.self) }
        #expect(!bodies[0].contains("photo bytes"))
        #expect(bodies[1].contains("photo bytes"))
        #expect(!server.requests.contains { $0.path.hasSuffix("/stop") })
    }

    @Test func mutingRightAfterSpeakingSendsTheFlushedFinal() async throws {
        let server = StubServer { request in
            if request.path.hasSuffix("/send") {
                return .json(200, #"{"said":"sent","chat":"web-1","file":null}"#)
            }
            return .json(404, "{}")
        }
        let transcriber = PushedTranscriber(finalOnFinish: "send this now")
        let session = VoiceSession(client: server.client, instance: "example", instanceName: "Example", language: .en,
                                   tuning: VoiceTuning(endpointS: 30), transcriber: transcriber,
                                   speech: LoggedSpeech(), sounds: NoSounds())
        try await session.start()
        defer { Task { await session.end() } }

        transcriber.say("send this", isFinal: false)
        try await waitFor("partial transcript") { session.transcript == "send this" }
        await session.setMuted(true)
        try await waitFor("send after mute") { server.requests.contains { $0.path.hasSuffix("/send") } }
        let sends = server.requests.filter { $0.path.hasSuffix("/send") }
        #expect(sends.count == 1)
        let send = try #require(sends.first)
        #expect(String(decoding: send.body, as: UTF8.self).contains("\r\n\r\nsend this now\r\n"))
    }

    @Test("Send pressed while Mute is still flushing sends the utterance once")
    func sendDuringMuteFlush() async throws {
        let server = StubServer { request in
            if request.path.hasSuffix("/send") {
                return .json(200, #"{"said":"sent","chat":"web-1","file":null}"#)
            }
            return .json(404, "{}")
        }
        let gate = Gate()
        let transcriber = PushedTranscriber(finalOnFinish: "send this now", finishGate: gate)
        let session = VoiceSession(client: server.client, instance: "example", instanceName: "Example", language: .en,
                                   tuning: VoiceTuning(autoSend: false), transcriber: transcriber,
                                   speech: LoggedSpeech(), sounds: NoSounds())
        try await session.start()
        defer { Task { await session.end() } }

        transcriber.say("send this", isFinal: false)
        try await waitFor("partial transcript") { session.transcript == "send this" }
        let mute = Task { await session.setMuted(true) }
        defer { gate.release() }
        try await waitFor("flush to begin") { transcriber.captureCalls.contains("finish-began") }
        session.submit()
        gate.release()
        await mute.value

        try await waitFor("send after flush") { server.requests.contains { $0.path.hasSuffix("/send") } }
        let sends = server.requests.filter { $0.path.hasSuffix("/send") }
        #expect(sends.count == 1)
        let send = try #require(sends.first)
        #expect(String(decoding: send.body, as: UTF8.self).contains("\r\n\r\nsend this now\r\n"))
    }

    @Test("Unmute during the flush starts the new capture only after the flush")
    func unmuteDuringMuteFlush() async throws {
        let server = StubServer { _ in .json(404, "{}") }
        let gate = Gate()
        let transcriber = PushedTranscriber(finishGate: gate)
        let session = VoiceSession(client: server.client, instance: "example", instanceName: "Example", language: .en,
                                   transcriber: transcriber, speech: LoggedSpeech(), sounds: NoSounds())
        try await session.start()
        defer { Task { await session.end() } }

        let mute = Task { await session.setMuted(true) }
        defer { gate.release() }
        try await waitFor("flush to begin") { transcriber.captureCalls.contains("finish-began") }
        let unmute = Task { await session.setMuted(false) }
        try await waitFor("unmute to begin") { !session.muted }
        #expect(transcriber.captureCalls == ["start-called", "finish-began"])
        gate.release()
        await mute.value
        await unmute.value

        #expect(transcriber.captureCalls == ["start-called", "finish-began", "finish-ended", "start-called"])
    }

    /// The stub: the first turn's send is held until `gate` opens (and fails when `firstFails`); the stream gives the
    /// first turn's reply until the second turn was sent, then the second's.
    private func run(firstFails: Bool) async throws -> (spoken: [String], paths: [String]) {
        let gate = Gate()
        let server = StubServer { _ in .json(404, "{}") }
        server.setAnswer { [weak server] request in
            let path = request.path
            let body = String(decoding: request.body, as: UTF8.self)
            if path.hasSuffix("/send") {
                if body.contains("first question") {
                    var held = StubServer.Response.json(firstFails ? 503 : 200,
                                                        #"{"said":"sent to tundra","chat":"web-1","file":null}"#)
                    held.beforeReply = { await gate.wait() }
                    return held
                }
                return .json(200, #"{"said":"tundra answers this once its reply stops","chat":"web-1","file":null}"#)
            }
            if path.hasSuffix("/stop") {
                return .json(200, #"{"said":"stopping the reply","reply":"aaaaaaaaaaaaaaaa"}"#)
            }
            if path.hasSuffix("/stream") {
                let secondSent = server?.requests.contains {
                    $0.path.hasSuffix("/send") && String(decoding: $0.body, as: UTF8.self).lowercased().contains("hold on")
                } ?? false
                return secondSent ? events("bbbbbbbbbbbbbbbb", "New words.")
                                  : events("aaaaaaaaaaaaaaaa", "Old words.")
            }
            return .json(404, #"{"error":{"code":"not_found","message":"no such route"}}"#)
        }
        let transcriber = PushedTranscriber()
        let speech = LoggedSpeech()
        let session = VoiceSession(client: server.client, instance: "tundra", instanceName: "Tundra", language: .en,
                                   tuning: VoiceTuning(endpointS: 0.3, workingSound: false),
                                   transcriber: transcriber, speech: speech, sounds: NoSounds())
        try await session.start()
        defer { Task { await session.end() } }

        transcriber.say("What is the first question?")
        try await waitFor("the first turn sent") { server.requests.contains { $0.path.hasSuffix("/send") } }
        try await waitFor("thinking") { session.state == .thinking }
        transcriber.say("Hold on, use Rome.")                   // talks over it before its send has answered
        try await waitFor("you talking") { session.state == .userTalking }
        session.submit()
        try await Task.sleep(for: .milliseconds(200))
        gate.release()
        try await waitFor("the second turn's answer spoken") { speech.said.contains("New words.") }
        try await Task.sleep(for: .milliseconds(300))
        let paths = server.requests.map { $0.path.components(separatedBy: "/").last ?? "" }
            .filter { $0 != "tundra" && $0 != "warm" }           // the voices lookup and the warm-up
        return (speech.said, paths)
    }

    /// Bug (review, 2026-12-10): something added before the first turn's send had answered left its reply unfollowed, and
    /// the reply answering the addition too.
    @Test(arguments: [false, true])
    func anAdditionBeforeTheFirstSendAnswersLeavesBothRepliesFollowed(additionFails: Bool) async throws {
        let gate = Gate()
        let server = StubServer { _ in .json(404, "{}") }
        server.setAnswer { request in
            let path = request.path, body = String(decoding: request.body, as: UTF8.self)
            if path.hasSuffix("/send") {
                let first = body.contains("first question")
                var answer = StubServer.Response.json(additionFails && !first ? 503 : 200,
                                                      #"{"said":"sent to tundra","chat":"web-1","file":null}"#)
                if first { answer.beforeReply = { await gate.wait() } }
                return answer
            }
            if path.hasSuffix("/stream") {
                // The reply after the first one, asked for with it in hand, is the addition's.
                return request.query("reply") == "aaaaaaaaaaaaaaaa" ? events("bbbbbbbbbbbbbbbb", "New words.")
                                                                  : events("aaaaaaaaaaaaaaaa", "Old words.")
            }
            return .json(404, #"{"error":{"code":"not_found","message":"no such route"}}"#)
        }
        let transcriber = PushedTranscriber(), speech = LoggedSpeech()
        let session = VoiceSession(client: server.client, instance: "tundra", instanceName: "Tundra", language: .en,
                                   tuning: VoiceTuning(endpointS: 0.3, workingSound: false),
                                   transcriber: transcriber, speech: speech, sounds: NoSounds())
        try await session.start()
        defer { Task { await session.end() } }
        transcriber.say("What is the first question?")
        try await waitFor("thinking") { session.state == .thinking }
        transcriber.say("Add that it is for Rome.")
        try await waitFor("you talking") { session.state == .userTalking }
        session.submit()
        try await Task.sleep(for: .milliseconds(200))
        gate.release()
        try await waitFor("the first reply spoken") { speech.said.contains("Old words.") }
        if additionFails {
            try await waitFor("the failure said") { speech.said.contains("I could not add that.") }
        } else {
            try await waitFor("the addition's answer spoken") { speech.said.contains("New words.") }
        }
        #expect(!server.requests.contains { $0.path.hasSuffix("/stop") })
    }

    /// Bug (2026-12-10): the first turn of a voice session waited 8 to 14 s for the instance to be made ready.
    @Test func openingVoiceModeAsksTheServerToReadyThisConversation() async throws {
        let server = StubServer { _ in .json(202, "{\"warming\":true}") }
        let session = VoiceSession(client: server.client, instance: "example", cid: "web-1", instanceName: "Example",
                                   language: .it, transcriber: PushedTranscriber(), speech: LoggedSpeech(), sounds: NoSounds())
        try await session.start()
        try await waitFor("the warm-up asked") {
            server.requests.contains { $0.path == "/app/v1/chat/example/voice/warm" }
        }
        await session.end()
    }

    /// Bug: the first turn's send answered after you had talked over it, and its completion started following the
    /// reply you had just stopped: that reply's words were spoken as the answer to your second turn.
    @Test func aSendTalkedOverBeforeItAnsweredStartsNoFollowAndItsReplyIsNeverSpoken() async throws {
        let (spoken, paths) = try await run(firstFails: false)
        #expect(!spoken.contains("Old words."), "\(spoken)")
        #expect(spoken.contains("New words."))
        #expect(paths == ["send", "stop", "send", "stream"], "\(paths)")       // in the order decided
    }

    /// Bug: the first turn's send failing after the second was sent ended the second's wait, and its reply was dropped.
    @Test func aFailedSendTalkedOverDoesNotDropTheNextTurnsReply() async throws {
        let (spoken, _) = try await run(firstFails: true)
        #expect(spoken.contains("New words."), "\(spoken)")
    }
}
