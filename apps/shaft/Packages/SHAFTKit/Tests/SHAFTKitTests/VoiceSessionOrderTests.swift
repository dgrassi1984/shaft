import Foundation
import Synchronization
import Testing
@testable import SHAFTKit

// VoiceSession against a stub server whose answers the test holds: a turn talked over before its send has answered.
// The state machine alone cannot show these: they are about the order the session's requests and their answers come
// in (Codex review of the barge-in change, 2026-12-02).

/// The microphone, driven by the test.
private final class PushedTranscriber: RecoverableTranscriptSource, @unchecked Sendable {
    private let lock = NSLock()
    private var onResult: (@Sendable (TranscriptEvent) -> Void)?
    private let finalOnFinish: String?
    private let finishGate: Gate?
    private var calls: [String] = []
    private var onFailure: (@Sendable (String) -> Void)?
    private var failing = false
    var failStarts: Bool {
        get { lock.withLock { failing } }
        set { lock.withLock { failing = newValue } }
    }

    init(finalOnFinish: String? = nil, finishGate: Gate? = nil) {
        self.finalOnFinish = finalOnFinish
        self.finishGate = finishGate
    }

    var captureCalls: [String] { lock.withLock { calls } }
    var capturing: Bool { lock.withLock { onResult != nil } }

    func start(language: VoiceLanguage, onResult: @escaping @Sendable (TranscriptEvent) -> Void) async throws {
        try await start(language: language, onFailure: { _ in }, onResult: onResult)
    }

    func start(language: VoiceLanguage, onFailure: @escaping @Sendable (String) -> Void,
               onResult: @escaping @Sendable (TranscriptEvent) -> Void) async throws {
        try lock.withLock {
            calls.append("start-called")
            if failing { throw VoiceAudioError.transcriberUnavailable }
            self.onFailure = onFailure
            self.onResult = onResult
        }
    }

    func fail() { lock.withLock { onFailure }?("recognizer failed") }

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
    private let finishes: Bool
    /// As the real output does: what is stopped finishes too.
    private let finishesStopped: Bool
    private var dropped: [@Sendable () -> Void] = []
    private var stops = 0
    let position: SpeechPosition?

    init(standInName: String? = nil, finishes: Bool = true, finishesStopped: Bool = false,
         at position: SpeechPosition? = nil) {
        self.finishesStopped = finishesStopped
        self.standInName = standInName
        self.position = position
        self.finishes = finishes
    }

    var stopCount: Int { lock.withLock { stops } }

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
        if finishes { onFinish(id) } else { lock.withLock { dropped.append { onFinish(id) } } }
    }

    func stopAll() {
        let finished = lock.withLock {
            stops += 1
            defer { dropped.removeAll() }
            return finishesStopped ? dropped : []
        }
        finished.forEach { $0() }
    }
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

    @Test func recognizerFailureKeepsWordsAndRetries() async throws {
        let server = StubServer { _ in .json(404, "{}") }
        let source = PushedTranscriber(), speech = LoggedSpeech()
        let session = VoiceSession(client: server.client, instance: "example", instanceName: "Example", language: .en,
                                   tuning: VoiceTuning(autoSend: false), transcriber: source,
                                   speech: speech, sounds: NoSounds())
        try await session.start()
        source.say("first words", isFinal: false)
        try await waitFor("words") { session.transcript == "first words" }
        source.fail()
        try await waitFor("restart") { source.captureCalls.filter { $0 == "start-called" }.count == 2 }
        source.say("next words")
        try await waitFor("both phrases") { session.transcript == "first words next words" }
        source.failStarts = true
        source.fail()
        try await waitFor("microphone lost") { session.muted && !speech.said.isEmpty }
        #expect(session.transcript == "first words next words")
        await session.end()
    }

    @Test func repeatedCaptureLossAfterSuccessfulRestartsMutes() async throws {
        let server = StubServer { _ in .json(404, "{}") }
        let source = PushedTranscriber(), speech = LoggedSpeech()
        let session = VoiceSession(client: server.client, instance: "example", instanceName: "Example", language: .en,
                                   transcriber: source, speech: speech, sounds: NoSounds())
        try await session.start()
        defer { Task { await session.end() } }
        for count in 2...4 {
            source.fail()
            try await waitFor("restart") { source.captureCalls.filter { $0 == "start-called" }.count == count }
        }
        try await Task.sleep(for: .milliseconds(3200))
        source.fail()
        try await waitFor("muted or restarted") {
            session.muted || source.captureCalls.filter { $0 == "start-called" }.count == 5
        }
        #expect(session.muted)
        try await waitFor("notice or restart") { !speech.said.isEmpty || !session.muted }
        #expect(speech.said.contains("I cannot hear you. Unmute to try again."))
    }

    @Test func failedUnmuteStaysMuted() async throws {
        let server = StubServer { _ in .json(404, "{}") }
        let source = PushedTranscriber()
        let session = VoiceSession(client: server.client, instance: "example", instanceName: "Example", language: .en,
                                   transcriber: source, speech: LoggedSpeech(), sounds: NoSounds())
        try await session.start()
        await session.setMuted(true)
        source.failStarts = true
        await session.setMuted(false)
        #expect(session.muted)
        await session.end()
    }

    @Test(arguments: [false, true], [false, true])
    func failedSendRetriesAndAppendsToDraft(endsFirst: Bool, accepted: Bool) async throws {
        let gate = Gate()
        let server = StubServer { request in
            guard request.path.hasSuffix("/send") else { return .json(404, "{}") }
            var response = accepted ? StubServer.Response.json(200, #"{"said":"sent","chat":"web-1","file":null}"#)
                : .json(503, "{}")
            response.beforeReply = { await gate.wait() }
            return response
        }
        defer { gate.release() }
        let folder = try temporaryFolder("voice-send-draft")
        defer { try? FileManager.default.removeItem(at: folder) }
        let owner = InstancesStore(client: server.client, outbox: try Outbox(directory: folder.appending(path: "o")),
                                   drafts: DraftStore(directory: folder.appending(path: "d")))
        let chat = owner.chat("example", .thread("web-1"))
        chat.draft.text = "existing"
        let source = PushedTranscriber(), speech = LoggedSpeech()
        let session = VoiceSession(client: server.client, instance: "example", cid: "web-1", instanceName: "Example",
                                   language: .en, tuning: VoiceTuning(autoSend: false), transcriber: source,
                                   speech: speech, sounds: NoSounds())
        session.draftOwner = owner
        let audioUse = IOSAudioUse()
        try #require(audioUse.claim(.voice))
        session.takeAudioClaim(audioUse)
        try await session.start()
        source.say("unsent words")
        try await waitFor("words") { session.transcript == "unsent words" }
        session.submit()
        try await waitFor("send began") { server.requests.contains { $0.path.hasSuffix("/send") } }
        if endsFirst {
            await session.end()
            #expect(audioUse.owner == nil)
        }
        gate.release()
        await session.waitForPendingSends()
        #expect(chat.draft.text == (accepted ? "existing" : "existing\n\nunsent words"))
        let sends = server.requests.filter { $0.path.hasSuffix("/send") }
        #expect(sends.count == (accepted ? 1 : 3))
        let mids = try sends.map { request in
            try ParsedMultipart(body: request.body, contentType: try #require(request.header("Content-Type"))).field("mid")
        }
        let mid = try #require(mids.first ?? nil)
        #expect(mids.allSatisfy { $0 == mid })
        if !accepted {
            try await waitFor("spoken failure") { speech.said.contains("I could not send that. It is in the message box.") }
        }
        await session.end()
        await session.waitForPendingSends()
        #expect(audioUse.owner == nil)
        #expect(try owner.drafts.load("example", cid: "web-1").text == chat.draft.text)
    }

    @Test func quitPreservesSendBeforeServerAnswers() async throws {
        let gate = Gate()
        let server = StubServer { request in
            guard request.path.hasSuffix("/send") else { return .json(404, "{}") }
            var response = StubServer.Response.json(200, #"{"said":"sent","chat":"web-1","file":null}"#)
            response.beforeReply = { await gate.wait() }
            return response
        }
        defer { gate.release() }
        let folder = try temporaryFolder("voice-quit-draft")
        defer { try? FileManager.default.removeItem(at: folder) }
        let owner = InstancesStore(client: server.client, outbox: try Outbox(directory: folder.appending(path: "o")),
                                   drafts: DraftStore(directory: folder.appending(path: "d")))
        let chat = owner.chat("example", .thread("web-1"))
        let source = PushedTranscriber()
        let session = VoiceSession(client: server.client, instance: "example", cid: "web-1", instanceName: "Example",
                                   language: .en, tuning: VoiceTuning(autoSend: false), transcriber: source,
                                   speech: LoggedSpeech(), sounds: NoSounds())
        session.draftOwner = owner
        try await session.start()
        source.say("unanswered words")
        try await waitFor("words") { session.transcript == "unanswered words" }
        session.submit()
        try await waitFor("send began") { server.requests.contains { $0.path.hasSuffix("/send") } }
        let releaseIfStalled = Task {
            do { try await Task.sleep(for: .seconds(180)) } catch { return }
            Issue.record("Quit did not finish while the send was held.")
            gate.release()
        }
        defer { releaseIfStalled.cancel() }
        await VoiceSession.waitForQuit(timeout: .milliseconds(100), closing: {
            await session.end()
            await session.waitForPendingSends()
        }, onTimeout: {
            session.preservePendingSendsForQuit()
        })
        #expect(chat.draft.text == "unanswered words")
        #expect(try owner.drafts.load("example", cid: "web-1").text == chat.draft.text)
        gate.release()
        await session.waitForPendingSends()
        #expect(chat.draft.text == "unanswered words")
    }

    @Test(arguments: [false, true])
    func quitDuringEndFlushSavesUnsentWordsOnce(volatile: Bool) async throws {
        let gate = Gate()
        let server = StubServer { _ in .json(404, "{}") }
        let folder = try temporaryFolder("voice-quit-flush-draft")
        defer { try? FileManager.default.removeItem(at: folder) }
        let owner = InstancesStore(client: server.client, outbox: try Outbox(directory: folder.appending(path: "o")),
                                   drafts: DraftStore(directory: folder.appending(path: "d")))
        let chat = owner.chat("example", .thread("web-1"))
        let source = PushedTranscriber(finalOnFinish: volatile ? "unsent words" : nil, finishGate: gate)
        let session = VoiceSession(client: server.client, instance: "example", cid: "web-1", instanceName: "Example",
                                   language: .en, tuning: VoiceTuning(autoSend: false), transcriber: source,
                                   speech: LoggedSpeech(), sounds: NoSounds())
        session.draftOwner = owner
        try await session.start()
        source.say("unsent words", isFinal: !volatile)
        try await waitFor("words") { session.transcript == "unsent words" }
        let ending = Task { await session.end() }
        defer { gate.release() }
        try await waitFor("flush began") { source.captureCalls.contains("finish-began") }
        session.preservePendingSendsForQuit()
        #expect(chat.draft.text == "unsent words")
        gate.release()
        await ending.value
        #expect(chat.draft.text == "unsent words")
        #expect(try owner.drafts.load("example", cid: "web-1").text == chat.draft.text)
    }

    @Test func closingNoticeWithoutCompletionStopsSpeech() async throws {
        let server = StubServer { _ in .json(400, "{}") }
        let source = PushedTranscriber()
        let speech = LoggedSpeech(finishes: false)
        let session = VoiceSession(client: server.client, instance: "example", instanceName: "Example",
                                   language: .en, tuning: VoiceTuning(autoSend: false), transcriber: source,
                                   speech: speech, sounds: NoSounds())
        let audioUse = IOSAudioUse()
        try #require(audioUse.claim(.voice))
        session.takeAudioClaim(audioUse)
        session.closingSpeechTimeout = .milliseconds(50)
        try await session.start()
        source.say("words to keep")
        try await waitFor("words") { session.transcript == "words to keep" }
        await session.end()
        #expect(audioUse.owner == .voice)
        #expect(!audioUse.claim(.dictation))
        let stops = speech.stopCount
        try await waitFor("notice stopped") { speech.stopCount > stops }
        await session.waitForPendingSends()
        #expect(audioUse.claim(.dictation))
        session.preservePendingSendsForQuit()
        #expect(audioUse.owner == .dictation)
    }

    @Test func endingFlushesWordsIntoVisibleDraft() async throws {
        let server = StubServer { _ in .json(404, "{}") }
        let folder = try temporaryFolder("voice-end-draft")
        defer { try? FileManager.default.removeItem(at: folder) }
        let owner = InstancesStore(client: server.client, outbox: try Outbox(directory: folder.appending(path: "o")),
                                   drafts: DraftStore(directory: folder.appending(path: "d")))
        let chat = owner.chat("example", .thread("web-1"))
        chat.draft.text = "existing"
        let source = PushedTranscriber(finalOnFinish: "last words complete")
        let session = VoiceSession(client: server.client, instance: "example", cid: "web-1", instanceName: "Example",
                                   language: .en, tuning: VoiceTuning(autoSend: false), transcriber: source,
                                   speech: LoggedSpeech(), sounds: NoSounds())
        session.draftOwner = owner
        try await session.start()
        source.say("last words", isFinal: false)
        try await waitFor("words") { session.transcript == "last words" }
        await session.end()
        #expect(chat.draft.text == "existing\n\nlast words complete")
        #expect(try owner.drafts.load("example", cid: "web-1").text == chat.draft.text)
        #expect(!server.requests.contains { $0.path.hasSuffix("/send") })
    }

    private func closingSession(_ server: StubServer, _ source: PushedTranscriber, _ speech: LoggedSpeech = LoggedSpeech(),
                                _ sounds: any VoiceSounds = NoSounds()) -> VoiceSession {
        VoiceSession(client: server.client, instance: "example", cid: "web-1", instanceName: "Example", language: .en,
                     tuning: VoiceTuning(endpointS: 30), transcriber: source, speech: speech, sounds: sounds)
    }

    /// Bug (#663): End pressed before the final transcript put the last words in the message box: nobody answered them.
    @Test func endBeforeTheFinalTranscriptSendsTheTurnOnceThenSaysItIsOver() async throws {
        let server = StubServer { request in
            request.path.hasSuffix("/send") ? .json(200, #"{"said":"sent","chat":"web-1","file":null}"#)
                : .json(202, #"{"warming":false}"#)
        }
        let source = PushedTranscriber(finalOnFinish: "send it tomorrow morning"), speech = LoggedSpeech()
        let session = closingSession(server, source, speech)
        try await session.start()
        source.say("send it tomorrow", isFinal: false)
        try await waitFor("words") { session.transcript == "send it tomorrow" }
        async let first: Void = session.end()
        async let second: Void = session.end()               // End twice, or End and the screen closing
        _ = await (first, second)
        await session.waitUntilClosed()
        let sends = server.requests.filter { $0.path.hasSuffix("/send") }
        try #require(sends.count == 1)
        let form = try ParsedMultipart(body: sends[0].body, contentType: try #require(sends[0].header("Content-Type")))
        #expect(form.field("text") == "send it tomorrow morning")
        #expect(form.field("cid") == "web-1")
        #expect(form.field("voice") == "1")
        // Written, not said: the reply is not followed, nothing is stopped, and "over" comes after the turn.
        #expect(!server.requests.contains { $0.path.hasSuffix("/stream") || $0.path.hasSuffix("/stop") })
        #expect(speech.said.isEmpty)
        let sent = try #require(server.requests.firstIndex { $0.path.hasSuffix("/send") })
        let over = try #require(server.requests.firstIndex {
            $0.path.hasSuffix("/voice/warm") && String(decoding: $0.body, as: UTF8.self).contains("\"over\"")
        })
        #expect(sent < over)
        #expect(session.state == .ended)
    }

    @Test func endWhileTheReplyIsThoughtOfOrReadStopsOnlyTheVoice() async throws {
        for reading in [false, true] {
            let gate = Gate()
            let server = StubServer { request in
                if request.path.hasSuffix("/send") { return .json(200, #"{"said":"sent","chat":"web-1","file":null}"#) }
                if request.path.hasSuffix("/stream") {
                    var answer = events("aaaaaaaaaaaaaaaa", "A long answer.")
                    if !reading { answer.beforeReply = { await gate.wait() } }
                    return answer
                }
                return .json(404, "{}")
            }
            defer { gate.release() }
            let source = PushedTranscriber(), speech = LoggedSpeech(finishes: false)
            let session = closingSession(server, source, speech)
            try await session.start()
            source.say("what is the plan")
            try await waitFor("words") { session.transcript == "what is the plan" }
            session.submit()
            try await waitFor("the reply") { server.requests.contains { $0.path.hasSuffix("/stream") } }
            if reading { try await waitFor("speech") { session.state == .speaking } }
            await session.end()
            await session.waitUntilClosed()
            #expect(server.requests.filter { $0.path.hasSuffix("/send") }.count == 1)
            #expect(!server.requests.contains { $0.path.hasSuffix("/stop") })
            #expect(speech.stopCount > 0)
        }
    }

    /// Bug (Codex review of #663): the final words come while End drains the microphone and a reply is on its way.
    @Test func lastWordsDuringAReplyJoinItAndDoNotStopIt() async throws {
        let gate = Gate()
        let server = StubServer { request in
            if request.path.hasSuffix("/send") { return .json(200, #"{"said":"sent","chat":"web-1","file":null}"#) }
            if request.path.hasSuffix("/stream") {
                var answer = events("aaaaaaaaaaaaaaaa", "A long answer.")
                answer.beforeReply = { await gate.wait() }
                return answer
            }
            return .json(404, "{}")
        }
        defer { gate.release() }
        let source = PushedTranscriber(finalOnFinish: "and bring the red folder")
        let session = closingSession(server, source)
        try await session.start()
        source.say("what is the plan")
        try await waitFor("words") { session.transcript == "what is the plan" }
        session.submit()
        try await waitFor("the reply") { server.requests.contains { $0.path.hasSuffix("/stream") } }
        await session.end()
        await session.waitUntilClosed()
        let texts = try server.requests.filter { $0.path.hasSuffix("/send") }.map {
            try ParsedMultipart(body: $0.body, contentType: $0.header("Content-Type") ?? "").field("text")
        }
        #expect(texts == ["what is the plan", "and bring the red folder"])
        #expect(!server.requests.contains { $0.path.hasSuffix("/stop") })
    }

    @Test("Send automatically switched off, or Send pressed, right before End", arguments: [false, true])
    func theLastTapBeforeEndCounts(send: Bool) async throws {
        let server = StubServer { request in
            request.path.hasSuffix("/send") ? .json(200, #"{"said":"sent","chat":"web-1","file":null}"#) : .json(404, "{}")
        }
        let source = PushedTranscriber()
        let session = closingSession(server, source)
        try await session.start()
        source.say("send it tomorrow")
        try await waitFor("words") { session.transcript == "send it tomorrow" }
        session.setAutoSend(false)
        if send { session.submit() }
        await session.end()
        await session.waitUntilClosed()
        #expect(server.requests.filter { $0.path.hasSuffix("/send") }.count == (send ? 1 : 0))
    }

    @Test func endStopsCaptureWithNoSilenceLimit() async throws {
        let server = StubServer { _ in .json(404, "{}") }
        let source = PushedTranscriber()
        let session = closingSession(server, source)
        try await session.start()
        #expect(source.capturing)
        session.setIdleLimit(0)
        await session.end()
        await session.waitUntilClosed()
        #expect(!source.capturing)
        #expect(session.state == .ended)
    }

    /// A language switch closes the session too, but it is no End: half a sentence is kept, not sent.
    @Test func closingWithoutSendingKeepsTheWordsInTheDraft() async throws {
        let server = StubServer { _ in .json(404, "{}") }
        let folder = try temporaryFolder("voice-switch-draft")
        defer { try? FileManager.default.removeItem(at: folder) }
        let owner = InstancesStore(client: server.client, outbox: try Outbox(directory: folder.appending(path: "o")),
                                   drafts: DraftStore(directory: folder.appending(path: "d")))
        let source = PushedTranscriber()
        let session = closingSession(server, source)
        session.draftOwner = owner
        try await session.start()
        source.say("half a sentence")
        try await waitFor("words") { session.transcript == "half a sentence" }
        await session.end(sending: false)
        #expect(owner.chat("example", .thread("web-1")).draft.text == "half a sentence")
        #expect(!server.requests.contains { $0.path.hasSuffix("/send") })
    }

    @Test("The instance's goodbye closes the conversation once it was said (#664)", arguments: [false, true])
    func goodbyeHangsUp(closes: Bool) async throws {
        let server = StubServer { request in
            if request.path.hasSuffix("/send") { return .json(200, #"{"said":"sent","chat":"web-1","file":null}"#) }
            if request.path.hasSuffix("/stream") {
                let mark = closes ? #","closes_talk":true"# : ""
                return .events("""
                    id: 1
                    data: {"seq":1,"type":"draft","reply":"aaaaaaaaaaaaaaaa","text":"Good night."}

                    id: 2
                    data: {"seq":2,"type":"step_end","reply":"aaaaaaaaaaaaaaaa","answer":true}

                    id: 3
                    data: {"seq":3,"type":"end","reply":"aaaaaaaaaaaaaaaa","failure":null\(mark)}


                    """)
            }
            return .json(404, "{}")
        }
        let source = PushedTranscriber(), speech = LoggedSpeech()
        let session = closingSession(server, source, speech)
        var hungUp = 0
        session.onHangUp = { hungUp += 1 }
        try await session.start()
        source.say("all right bye good night")
        try await waitFor("words") { !session.transcript.isEmpty }
        session.submit()
        try await waitFor("the goodbye") { speech.said == ["Good night."] }
        if closes { try await waitFor("hang up") { hungUp == 1 } } else { try await Task.sleep(for: .seconds(2)) }
        #expect(hungUp == (closes ? 1 : 0))
        await session.end()
    }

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
        let lookups = server.requests.map(\.path).filter { !$0.contains("/chat/") }       // sent beside the lookup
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

    @Test func voiceSessionSurfaceFollowsShownInCarPerTurn() async throws {
        let server = StubServer { request in
            if request.path.hasSuffix("/send") { return .json(200, #"{"said":"sent","chat":"web-1","file":null}"#) }
            if request.path.hasSuffix("/stream") { return events("aaaaaaaaaaaaaaaa", "Answer.") }
            return .json(404, "{}")
        }
        let transcriber = PushedTranscriber()
        let session = VoiceSession(client: server.client, instance: "example", instanceName: "Example", language: .en,
                                   tuning: VoiceTuning(autoSend: false), transcriber: transcriber,
                                   speech: LoggedSpeech(), sounds: NoSounds())
        try await session.start()
        defer { Task { await session.end() } }
        try await waitFor("initial listening") { session.state == .listening }

        func sendTurn(_ words: String, count: Int) async throws {
            transcriber.say(words)
            try await waitFor("transcript \(count)") { session.transcript == words }
            session.submit()
            try await waitFor("send \(count)") { server.requests.filter { $0.path.hasSuffix("/send") }.count == count }
            try await waitFor("listening after \(count)") { session.state == .listening }
        }

        try await sendTurn("first question", count: 1)
        session.shownInCar = true
        try await sendTurn("second question", count: 2)
        session.shownInCar = false
        try await sendTurn("third question", count: 3)

        let sends = server.requests.filter { $0.path.hasSuffix("/send") }
        let surfaces = try sends.map { request -> MessageSurface in
            let form = try ParsedMultipart(body: request.body, contentType: try #require(request.header("Content-Type")))
            let field = try #require(form.field("surface"))
            return try SHAFTJSON.decoder().decode(MessageSurface.self, from: Data(field.utf8))
        }
        #expect(surfaces == [.device, .carplay, .device])
        #if os(macOS)
        #expect(surfaces[0].on == .mac)
        #elseif os(iOS)
        #expect(surfaces[0].on == .iphone || surfaces[0].on == .ipad)
        #endif
    }

    @Test(arguments: [false, true])
    func photoGoesWithNextTurnOnlyOnce(firstFails: Bool) async throws {
        let server = StubServer { request in
            if request.path.hasSuffix("/photo-original") { return .json(200, "{}") }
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
        let client = server.client
        let folder = try temporaryFolder("voice-originals")
        defer { try? FileManager.default.removeItem(at: folder) }
        let queue = PhotoOriginalsTests.queue(in: folder)
        queue.resume(client: client)
        let session = VoiceSession(client: client, instance: "example", instanceName: "Example", language: .en,
                                   tuning: VoiceTuning(autoSend: false), transcriber: transcriber,
                                   speech: speech, sounds: NoSounds())
        session.photoOriginals = queue
        try await session.start()
        defer { Task { await session.end() } }
        transcriber.say("first question")
        try await waitFor("first words") { session.transcript == "first question" }
        let original = Data("the first original photo".utf8)
        let attached1 = session.attachPhoto(data: Data("photo bytes".utf8), name: "photo.jpg", original: { original })
        try #require(attached1)
        let file = try #require(session.pendingPhotos.first)
        let staged = file.fileURL.appendingPathExtension("original")
        try await waitFor("original staged") { FileManager.default.fileExists(atPath: staged.path) }
        session.submit()
        try await waitFor("first send started") { server.requests.contains { $0.path.hasSuffix("/send") } }
        try await waitFor("first send complete") {
            firstFails ? session.pendingPhotos == [file] : !FileManager.default.fileExists(atPath: file.fileURL.path)
        }
        if firstFails {
            #expect(FileManager.default.fileExists(atPath: staged.path))
            #expect(!server.requests.contains { $0.method == "PUT" })
        }
        try await waitFor("listening again") { session.state == .listening }
        transcriber.say("second question")
        try await waitFor("second words") { session.transcript == "second question" }
        let second = Data("the second original photo".utf8)
        let attached2 = session.attachPhoto(data: Data("second light".utf8), name: "second.jpg", original: { second })
        try #require(attached2)
        session.submit()
        try await waitFor("second turn sent") { server.requests.filter { $0.path.hasSuffix("/send") }.count == (firstFails ? 4 : 2) }
        let bodies = server.requests.filter { $0.path.hasSuffix("/send") }.map { String(decoding: $0.body, as: UTF8.self) }
        #expect(bodies[0].contains("photo bytes"))
        #expect(bodies[0].contains("filename=\"photo.jpg\""))
        #expect(bodies.last?.contains("photo bytes") == firstFails)
        try await waitFor("photo deleted") { !FileManager.default.fileExists(atPath: file.fileURL.path) }
        #expect(session.pendingPhotos.isEmpty)
        try await waitFor("both originals") { server.requests.filter { $0.method == "PUT" }.count == 2 }
        let sends = server.requests.filter { $0.path.hasSuffix("/send") }
        let mids = try sends.map { request in
            let contentType = try #require(request.header("Content-Type"))
            let form = try ParsedMultipart(body: request.body, contentType: contentType)
            return try #require(form.field("mid"))
        }
        #expect(mids.first != mids.last)
        let firstUpload = try #require(server.requests.first { $0.method == "PUT" && $0.body == original })
        let secondUpload = try #require(server.requests.first { $0.method == "PUT" && $0.body == second })
        #expect(firstUpload.query("mid") == mids[firstFails ? mids.count - 1 : 0])
        #expect(firstUpload.query("j") == "0")
        #expect(secondUpload.query("mid") == mids[mids.count - 1])
        #expect(secondUpload.query("j") == (firstFails ? "1" : "0"))
    }

    @Test(arguments: [false, true])
    func requestedPhotoGoesWithItsWordsAndKeepsItsTargetOnFailure(firstFails: Bool) async throws {
        let server = StubServer { request in
            if request.path.hasSuffix("/send") {
                let body = String(decoding: request.body, as: UTF8.self)
                return .json(firstFails && !body.contains("next words") ? 400 : 200,
                             #"{"said":"sent","chat":"web-1","file":null}"#)
            }
            if request.path.hasSuffix("/stream") { return events("aaaaaaaaaaaaaaaa", "Answer.") }
            return .json(404, "{}")
        }
        let transcriber = PushedTranscriber()
        let session = VoiceSession(client: server.client, instance: "example", instanceName: "Example", language: .en,
                                   tuning: VoiceTuning(autoSend: false), transcriber: transcriber,
                                   speech: LoggedSpeech(), sounds: NoSounds())
        session.readPhotoCodes = { _ in [] }
        try await session.start()
        defer { Task { await session.end(sending: false) } }
        if firstFails {
            transcriber.say("what I see")
            try await waitFor("words before shutter") { session.transcript == "what I see" }
        }
        let bytes = Data("camera bytes".utf8)
        let attached = session.answerPhotoRequest("photo-request.md", data: bytes, name: "photo.jpg", shot: bytes,
                                                  original: { nil })
        try #require(attached)
        try await waitFor("immediate send") { server.requests.contains { $0.path.hasSuffix("/send") } }
        let first = server.requests.first { $0.path.hasSuffix("/send") }
        let request = try #require(first)
        let form = try ParsedMultipart(body: request.body, contentType: #require(request.header("Content-Type")))
        #expect(form.field("in_reply_to") == "photo-request.md")
        #expect(form.field("voice") == "1")
        #expect(form.field("text") == (firstFails ? "what I see" : ""))
        let sentPhoto = form.parts.first { $0.filename == "photo.jpg" }
        #expect(sentPhoto?.data == bytes)

        if firstFails {
            try await waitFor("failed turn") { session.state == .listening && !session.pendingPhotos.isEmpty }
            transcriber.say("next words")
            try await waitFor("next turn") { session.transcript == "next words" }
            session.submit()
            try await waitFor("next send") { server.requests.filter { $0.path.hasSuffix("/send") }.count == 2 }
            let last = server.requests.last { $0.path.hasSuffix("/send") }
            let retry = try #require(last)
            let retried = try ParsedMultipart(body: retry.body, contentType: #require(retry.header("Content-Type")))
            #expect(retried.field("in_reply_to") == "photo-request.md")
            #expect(retried.field("voice") == "1")
            let sentAgain = retried.parts.first { $0.filename == "photo.jpg" }
            #expect(sentAgain?.data == bytes)
        }
    }

    /// Bug (2026-12-31): with no network, a photo went with the conversation when it was closed.
    @Test(arguments: ["request", "words", "in flight", "quit"])
    func aPhotoNotSentAtTheCloseWaitsInTheChat(when: String) async throws {
        let gate = Gate()
        let held = when == "in flight" || when == "quit"
        let server = StubServer { request in
            guard request.path.hasSuffix("/send") else { return .json(404, "{}") }
            var response = StubServer.Response.json(400, #"{"error":{"code":"bad_request","message":"not now"}}"#)
            if held { response.beforeReply = { await gate.wait() } }
            return response
        }
        defer { gate.release() }
        let folder = try temporaryFolder("voice-photo-kept")
        defer { try? FileManager.default.removeItem(at: folder) }
        let owner = InstancesStore(client: server.client, outbox: try Outbox(directory: folder.appending(path: "o")),
                                   drafts: DraftStore(directory: folder.appending(path: "d")))
        let chat = owner.chat("example", .thread("web-1"))
        let source = PushedTranscriber()
        let session = VoiceSession(client: server.client, instance: "example", cid: "web-1", instanceName: "Example",
                                   language: .en, tuning: VoiceTuning(autoSend: false), transcriber: source,
                                   speech: LoggedSpeech(), sounds: NoSounds())
        session.draftOwner = owner
        session.readPhotoCodes = { _ in [] }
        try await session.start()
        let bytes = Data("camera bytes".utf8)
        if when == "request" {
            let taken = session.answerPhotoRequest("q.md", data: bytes, name: "photo.jpg", shot: bytes, original: { nil })
            try #require(taken)
        } else {
            source.say("what I see")
            try await waitFor("words") { session.transcript == "what I see" }
            let taken = session.attachPhoto(data: bytes, name: "photo.jpg")
            try #require(taken)
            session.submit()
        }
        try await waitFor("send") { server.requests.contains { $0.path.hasSuffix("/send") } }
        if held {
            if when == "quit" { session.preservePendingSendsForQuit() } else { await session.end() }
            gate.release()
        } else {
            try await waitFor("send failed") { !session.pendingPhotos.isEmpty }
            await session.end()
        }
        await session.waitForPendingSends()

        let entry = try #require(chat.unsent.first)
        #expect(chat.unsent.count == 1)
        #expect(entry.state == .notSent && entry.replyTarget == (when == "request" ? "q.md" : nil))
        #expect(entry.text == (held ? "what I see" : ""))
        #expect(chat.draft.text == (when == "words" ? "what I see" : ""))
        let file = try #require(entry.files.first)
        #expect(entry.files.count == 1)
        #expect(try Data(contentsOf: owner.outbox.fileURL(of: file, in: entry)) == bytes)
        for send in server.requests.filter({ $0.path.hasSuffix("/send") }) {     // one id: the server takes it once
            let form = try ParsedMultipart(body: send.body, contentType: #require(send.header("Content-Type")))
            #expect(form.field("mid") == entry.mid)
        }
        if when == "quit" { await session.end(sending: false) }
    }

    /// Bug (review): a photo tried again under its id took along one that failed meanwhile. A server that had the first
    /// answers that it has it, and the second was deleted without ever arriving.
    @Test func aPhotoTriedAgainUnderItsIdTakesNoOther() async throws {
        let gate = Gate()
        let server = StubServer { request in
            guard request.path.hasSuffix("/send") else { return .json(404, "{}") }
            let body = String(decoding: request.body, as: UTF8.self)
            var response = StubServer.Response.json(400, #"{"error":{"code":"bad_request","message":"not now"}}"#)
            if body.contains("first bytes") { response.beforeReply = { await gate.wait() } }
            return response
        }
        defer { gate.release() }
        let session = VoiceSession(client: server.client, instance: "example", instanceName: "Example", language: .en,
                                   tuning: VoiceTuning(autoSend: false), transcriber: PushedTranscriber(),
                                   speech: LoggedSpeech(), sounds: NoSounds())
        session.readPhotoCodes = { _ in try? await Task.sleep(for: .seconds(5)); return [] }
        try await session.start()
        defer { Task { await session.end(sending: false) } }
        func sends() -> [StubServer.Request] { server.requests.filter { $0.path.hasSuffix("/send") } }
        try #require(session.attachPhoto(data: Data("first bytes".utf8), name: "first.jpg"))
        session.submit()
        try await waitFor("first send") { sends().count == 1 }
        // The second waits for its codes while the first fails and is sent again.
        let shot = Data("second bytes".utf8)
        let taken = session.attachPhoto(data: shot, name: "second.jpg", shot: shot, original: { nil })
        try #require(taken)
        session.submit()
        try await waitFor("second queued") { session.pendingPhotos.isEmpty }
        gate.release()
        try await waitFor("first failed") { session.pendingPhotos.map(\.name) == ["first.jpg"] }
        session.submit()
        try await waitFor("all sent") { sends().count == 3 }
        let forms = try sends().map {
            try ParsedMultipart(body: $0.body, contentType: #require($0.header("Content-Type")))
        }
        #expect(forms.map { $0.parts.compactMap(\.filename) } == [["first.jpg"], ["second.jpg"], ["first.jpg"]])
        #expect(forms[2].field("mid") == forms[0].field("mid"))
        try await waitFor("both kept") { Set(session.pendingPhotos.map(\.name)) == ["first.jpg", "second.jpg"] }
    }

    /// Bug (2026-12-31): on the Mac the words went at a pause while the chosen photo was still being read.
    @Test(arguments: [false, true])
    func wordsWaitForTheChosenPhoto(slow: Bool) async throws {
        let server = StubServer { request in
            request.path.hasSuffix("/send") ? .json(200, #"{"said":"sent","chat":"web-1","file":null}"#) : .json(404, "{}")
        }
        let source = PushedTranscriber()
        let session = VoiceSession(client: server.client, instance: "example", instanceName: "Example", language: .en,
                                   tuning: VoiceTuning(endpointS: 0.3), transcriber: source,
                                   speech: LoggedSpeech(), sounds: NoSounds())
        session.readPhotoCodes = { _ in [] }
        try await session.start()
        defer { Task { await session.end(sending: false) } }
        func sends() -> Int { server.requests.filter { $0.path.hasSuffix("/send") }.count }
        source.say("this label")
        let bytes = Data("chosen bytes".utf8)
        await session.holdingTurn(upTo: slow ? .milliseconds(100) : .seconds(60)) {
            if slow {
                let wordsWent = await eventually { sends() == 1 }
                #expect(wordsWent)                                   // too long: they go first
            } else {
                try? await Task.sleep(for: .milliseconds(900))
                #expect(sends() == 0)
            }
            let taken = session.answerPhotoRequest("q.md", data: bytes, name: "photo.jpg", shot: bytes, original: { nil })
            #expect(taken)
        }
        try await waitFor("photo sent") { sends() == (slow ? 2 : 1) }
        let send = try #require(server.requests.last { $0.path.hasSuffix("/send") })
        let form = try ParsedMultipart(body: send.body, contentType: #require(send.header("Content-Type")))
        #expect(form.field("text") == (slow ? "" : "this label"))
        #expect(form.parts.contains { $0.filename == "photo.jpg" && $0.data == bytes })
    }

    @Test(arguments: [false, true])
    func photoCodeReaderUsesTheShotAndHasASendDeadline(slow: Bool) async throws {
        let server = StubServer { request in
            if request.path.hasSuffix("/send") { return .json(200, #"{"said":"sent","chat":"web-1","file":null}"#) }
            if request.path.hasSuffix("/stream") { return events("aaaaaaaaaaaaaaaa", "Answer.") }
            return .json(404, "{}")
        }
        let session = VoiceSession(client: server.client, instance: "example", instanceName: "Example", language: .en,
                                   tuning: VoiceTuning(autoSend: false), transcriber: PushedTranscriber(),
                                   speech: LoggedSpeech(), sounds: NoSounds())
        let shot = Data("camera original".utf8)
        let gate = Gate()
        session.readPhotoCodes = { data in
            if slow { await Task.detached { await gate.wait() }.value }
            return data == shot ? [PhotoCode(type: "QR", value: "from the original")] : []
        }
        try await session.start()
        defer {
            gate.release()
            Task { await session.end() }
        }
        let started = ContinuousClock.now
        let attached = session.attachPhoto(data: Data("light copy".utf8), name: "photo.jpg", shot: shot,
                                           original: { shot })
        try #require(attached)
        #expect(session.takingPhoto)
        session.submit()
        try await waitFor("photo send") { server.requests.contains { $0.path.hasSuffix("/send") } }
        let elapsed = started.duration(to: .now)
        #expect(elapsed < .seconds(1))
        let request = try #require(server.requests.first { $0.path.hasSuffix("/send") })
        let form = try ParsedMultipart(body: request.body, contentType: try #require(request.header("Content-Type")))
        #expect(form.field("in_reply_to") == nil)
        let sentPhoto = form.parts.first { $0.filename == "photo.jpg" }
        #expect(sentPhoto?.data == Data("light copy".utf8))
        if slow {
            #expect(elapsed >= .milliseconds(500))
            #expect(form.field("codes") == nil)
        } else {
            #expect(form.field("codes")?.contains("from the original") == true)
        }
    }

    @Test func photoAloneWaitsForSendAndEndDropsPendingPhotos() async throws {
        let server = StubServer { request in
            if request.path.hasSuffix("/send") { return .json(200, #"{"said":"sent","chat":"web-1","file":null}"#) }
            if request.path.hasSuffix("/stream") { return events("aaaaaaaaaaaaaaaa", "Answer.") }
            return .json(404, "{}")
        }
        let client = server.client
        let folder = try temporaryFolder("voice-originals-remove")
        defer { try? FileManager.default.removeItem(at: folder) }
        let queue = PhotoOriginalsTests.queue(in: folder)
        queue.resume(client: client)
        let session = VoiceSession(client: client, instance: "example", instanceName: "Example", language: .en,
                                   tuning: VoiceTuning(endpointS: 0.3), transcriber: PushedTranscriber(),
                                   speech: LoggedSpeech(), sounds: NoSounds())
        session.photoOriginals = queue
        try await session.start()
        defer { Task { await session.end() } }
        try await waitFor("listening") { session.state == .listening }
        let attached3 = session.attachPhoto(data: Data("removed bytes".utf8), name: "removed.jpg",
                                            original: { Data("removed original bytes".utf8) })
        try #require(attached3)
        let removed = try #require(session.pendingPhotos.first)
        let staged = removed.fileURL.appendingPathExtension("original")
        try await waitFor("removed photo staged") { FileManager.default.fileExists(atPath: staged.path) }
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
        let attached4 = session.attachPhoto(data: Data("unsent bytes".utf8), name: "unsent.jpg",
                                            original: { Data("unsent original bytes".utf8) })
        try #require(attached4)
        let unsent = try #require(session.pendingPhotos.first)
        let unsentOriginal = unsent.fileURL.appendingPathExtension("original")
        try await waitFor("unsent photo staged") { FileManager.default.fileExists(atPath: unsentOriginal.path) }
        await session.end()
        #expect(session.pendingPhotos.isEmpty)
        #expect(!FileManager.default.fileExists(atPath: unsent.fileURL.path))
        try await waitFor("discarded originals deleted") {
            !FileManager.default.fileExists(atPath: staged.path) && !FileManager.default.fileExists(atPath: unsentOriginal.path)
        }
        #expect(server.requests.filter { $0.path.hasSuffix("/send") }.count == 1)
        #expect(!server.requests.contains { $0.method == "PUT" })
    }

    @Test func originalCanBecomeReadyAfterTheLightSend() async throws {
        let server = StubServer { request in
            if request.path.hasSuffix("/send") { return .json(200, #"{"said":"sent","chat":"web-1","file":null}"#) }
            if request.path.hasSuffix("/photo-original") { return .json(200, "{}") }
            return .json(404, "{}")
        }
        let client = server.client
        let folder = try temporaryFolder("voice-original-late")
        defer { try? FileManager.default.removeItem(at: folder) }
        let queue = PhotoOriginalsTests.queue(in: folder)
        queue.resume(client: client)
        let session = VoiceSession(client: client, instance: "example", instanceName: "Example", language: .en,
                                   tuning: VoiceTuning(autoSend: false), transcriber: PushedTranscriber(),
                                   speech: LoggedSpeech(), sounds: NoSounds())
        session.photoOriginals = queue
        try await session.start()
        defer { Task { await session.end() } }
        try await waitFor("listening") { session.state == .listening }
        let gate = Gate()
        defer { gate.release() }
        let original = Data("late original bytes".utf8)
        let attached5 = session.attachPhoto(data: Data("light".utf8), name: "photo.jpg", original: {
            await gate.wait()
            return original
        })
        try #require(attached5)
        let light = try #require(session.pendingPhotos.first?.fileURL)
        session.submit()
        try await waitFor("light send accepted") { !FileManager.default.fileExists(atPath: light.path) }
        #expect(!server.requests.contains { $0.method == "PUT" })
        await session.end(sending: false)
        gate.release()
        try await waitFor("late original uploaded") { server.requests.contains { $0.method == "PUT" } }
        let send = try #require(server.requests.first { $0.path.hasSuffix("/send") })
        let contentType = try #require(send.header("Content-Type"))
        let form = try ParsedMultipart(body: send.body, contentType: contentType)
        let upload = try #require(server.requests.first { $0.method == "PUT" })
        #expect(upload.query("mid") == form.field("mid"))
        #expect(upload.query("j") == "0")
        #expect(upload.body == original)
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
        try await waitFor("second turn sent") { server.requests.filter { $0.path.hasSuffix("/send") }.count == 2 }
        let bodies = server.requests.filter { $0.path.hasSuffix("/send") }.map { String(decoding: $0.body, as: UTF8.self) }
        #expect(!bodies[0].contains("photo bytes"))
        #expect(bodies[1].contains("photo bytes"))
        #expect(!server.requests.contains { $0.path.hasSuffix("/stop") })
    }

    /// #689: the card answered by tap starts a reply the session did not send for. It is followed and said, once.
    @Test func aCardAnsweredByTapIsSpokenOnce() async throws {
        let server = StubServer { request in
            request.path.hasSuffix("/stream") ? events("aaaaaaaaaaaaaaaa", "It is in the cart.") : .json(404, "{}")
        }
        let speech = LoggedSpeech()
        let session = VoiceSession(client: server.client, instance: "example", instanceName: "Example", language: .en,
                                   transcriber: PushedTranscriber(), speech: speech, sounds: NoSounds())
        try await session.start()
        defer { Task { await session.end() } }
        session.cardSending(true)
        try await Task.sleep(for: .milliseconds(200))
        #expect(!server.requests.contains { $0.path.hasSuffix("/stream") })
        session.cardSending(false)
        session.cardAnswered()
        try await waitFor("the result") { speech.said == ["It is in the cart."] }
        session.deliver(id: "aaaaaaaaaaaaaaaa", text: "It is in the cart.")
        session.deliver(id: "other", text: "The battery fits.")
        try await waitFor("the other result") { speech.said.count == 2 }
        try await Task.sleep(for: .milliseconds(400))
        #expect(speech.said == ["It is in the cart.", "The battery fits."])
        #expect(!server.requests.contains { $0.path.hasSuffix("/send") || $0.path.hasSuffix("/stop") })
    }

    /// #686: a cycle's result is said once though the server names it until it knows, and closing tells what was said.
    @Test func aCyclesResultIsSaidOnceAndConfirmed() async throws {
        let server = StubServer { request in
            guard request.path.hasSuffix("/voice/results") else { return .json(404, "{}") }
            let over = String(decoding: request.body, as: UTF8.self).contains(#""over":true"#)
            return .json(200, over ? #"{"results":[]}"# : #"{"results":[{"file":"r.md","text":"The battery fits."}]}"#)
        }
        func asked() -> [String] {
            server.requests.filter { $0.path.hasSuffix("/voice/results") }.map { String(decoding: $0.body, as: UTF8.self) }
        }
        let speech = LoggedSpeech()
        let session = VoiceSession(client: server.client, instance: "example", cid: "web-1", instanceName: "Example",
                                   language: .en, transcriber: PushedTranscriber(), speech: speech, sounds: NoSounds())
        session.resultsEvery = .milliseconds(50)
        try await session.start()
        try await waitFor("the confirmation") { asked().contains { $0.contains(#""said":["r.md"]"#) } }
        #expect(speech.said == ["The battery fits."])
        await session.end()
        await session.waitUntilClosed()
        let last = try #require(asked().last)
        #expect(last.contains(#""over":true"#))
        #expect(speech.said == ["The battery fits."])
    }

    /// Given while you talk, a result waits. It is said only if the server still offers it: another device may have said
    /// it, or the Mac slept and it was notified.
    @Test(arguments: ["offered", "gone", "silent"])
    func aWaitingResultIsSaidOnlyWhileTheServerOffersIt(then: String) async throws {
        let step = Mutex("nothing")
        let server = StubServer { request in
            guard request.path.hasSuffix("/voice/results") else { return .json(404, "{}") }
            let now = step.withLock { $0 }
            var reply = StubServer.Response.json(200, now == "offered"
                ? #"{"results":[{"file":"r.md","text":"The battery fits."}]}"# : #"{"results":[]}"#)
            if now == "silent" { reply.beforeReply = { try? await Task.sleep(for: .seconds(60)) } }
            return reply
        }
        func asked() -> Int { server.requests.count { $0.path.hasSuffix("/voice/results") } }
        let speech = LoggedSpeech(), transcriber = PushedTranscriber()
        let session = VoiceSession(client: server.client, instance: "example", cid: "web-1", instanceName: "Example",
                                   language: .en, tuning: VoiceTuning(endpointS: 0.2), transcriber: transcriber,
                                   speech: speech, sounds: NoSounds())
        session.resultsEvery = .milliseconds(50)
        if then == "silent" { session.resultsStaleAfter = .milliseconds(500) }
        try await session.start()
        defer { Task { await session.end() } }
        transcriber.say("so I was thinking", isFinal: false)
        try await waitFor("your words") { session.transcript == "so I was thinking" }
        step.withLock { $0 = "offered" }
        var before = asked()
        try await waitFor("the result to be given") { asked() >= before + 3 }
        #expect(speech.said.isEmpty)
        step.withLock { $0 = then }
        before = asked()
        try await waitFor("the next asking") { asked() >= before + (then == "silent" ? 1 : 3) }
        if then == "silent" { try await Task.sleep(for: .milliseconds(800)) }
        transcriber.say("So I was thinking.", isFinal: true)
        if then == "offered" {
            try await waitFor("the result") { speech.said.contains("The battery fits.") }
        } else {
            try await Task.sleep(for: .seconds(3))
            #expect(!speech.said.contains("The battery fits."))
        }
    }

    /// Closed before it was said whole: the last word to the server does not claim it, so it is notified.
    @Test func aResultCutByEndIsNotConfirmed() async throws {
        let server = StubServer { request in
            request.path.hasSuffix("/voice/results")
                ? .json(200, #"{"results":[{"file":"r.md","text":"The battery fits."}]}"#) : .json(404, "{}")
        }
        let speech = LoggedSpeech(finishes: false, finishesStopped: true)
        let session = VoiceSession(client: server.client, instance: "example", cid: "web-1", instanceName: "Example",
                                   language: .en, transcriber: PushedTranscriber(), speech: speech, sounds: NoSounds())
        session.resultsEvery = .milliseconds(50)
        try await session.start()
        try await waitFor("the result") { !speech.said.isEmpty }
        await session.end()
        await session.waitUntilClosed()
        let asked = server.requests.filter { $0.path.hasSuffix("/voice/results") }.map { String(decoding: $0.body, as: UTF8.self) }
        #expect(asked.allSatisfy { $0.contains(#""said":[]"#) })
        #expect(asked.last?.contains(#""over":true"#) == true)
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

    /// Bug (Codex review of #663): Send, then End, both while Mute was still flushing: the words went to the message box.
    @Test func sendThenEndDuringMuteFlush() async throws {
        let server = StubServer { request in
            request.path.hasSuffix("/send") ? .json(200, #"{"said":"sent","chat":"web-1","file":null}"#) : .json(404, "{}")
        }
        let gate = Gate()
        defer { gate.release() }
        let transcriber = PushedTranscriber(finalOnFinish: "send this now", finishGate: gate)
        let session = VoiceSession(client: server.client, instance: "example", instanceName: "Example", language: .en,
                                   tuning: VoiceTuning(autoSend: false), transcriber: transcriber,
                                   speech: LoggedSpeech(), sounds: NoSounds())
        try await session.start()
        transcriber.say("send this", isFinal: false)
        try await waitFor("partial transcript") { session.transcript == "send this" }
        let mute = Task { await session.setMuted(true) }
        try await waitFor("flush to begin") { transcriber.captureCalls.contains("finish-began") }
        session.submit()
        let end = Task { await session.end() }
        try await Task.sleep(for: .milliseconds(50))
        gate.release()
        await mute.value
        await end.value
        await session.waitUntilClosed()
        #expect(server.requests.filter { $0.path.hasSuffix("/send") }.count == 1)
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
        try await Task.sleep(for: .milliseconds(50))
        #expect(session.muted)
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
        defer { gate.release() }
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
        session.setAutoSend(false)
        transcriber.say("Hold on, use Rome.")                   // talks over it before its send has answered
        try await waitFor("you talking") { session.state == .userTalking }
        session.submit()
        try await waitFor("the second turn decided") { session.state == .thinking }
        gate.release()
        try await waitFor("the second turn's answer spoken") { speech.said.contains("New words.") }
        try await Task.sleep(for: .milliseconds(300))
        let paths = server.requests.map { $0.path.components(separatedBy: "/").last ?? "" }
            .filter { !["tundra", "warm", "results"].contains($0) }   // the voices lookup, the warm-up, what cycles sent
        return (speech.said, paths)
    }

    /// Bug (review, 2026-12-10): something added before the first turn's send had answered left its reply unfollowed, and
    /// the reply answering the addition too.
    @Test(arguments: [false, true])
    func anAdditionBeforeTheFirstSendAnswersLeavesBothRepliesFollowed(additionFails: Bool) async throws {
        let gate = Gate()
        defer { gate.release() }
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
        let folder = try temporaryFolder("voice-addition-draft")
        defer { try? FileManager.default.removeItem(at: folder) }
        session.draftOwner = InstancesStore(client: server.client, outbox: try Outbox(directory: folder.appending(path: "o")),
                                            drafts: DraftStore(directory: folder.appending(path: "d")))
        try await session.start()
        defer { Task { await session.end() } }
        transcriber.say("What is the first question?")
        try await waitFor("the first turn sent") { server.requests.contains { $0.path.hasSuffix("/send") } }
        try await waitFor("thinking") { session.state == .thinking }
        session.setAutoSend(false)
        transcriber.say("Add that it is for Rome.")
        try await waitFor("you talking") { session.state == .userTalking }
        session.submit()
        try await waitFor("the addition decided") { session.state == .thinking }
        gate.release()
        try await waitFor("the first reply spoken") { speech.said.contains("Old words.") }
        if additionFails {
            try await waitFor("the failure said") { speech.said.contains("I could not send that. It is in the message box.") }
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
        // In the order decided; nothing of the stopped reply was heard, which the server knows before the next turn.
        #expect(paths == ["send", "stop", "position", "send", "stream"], "\(paths)")
    }

    /// Bug: the first turn's send failing after the second was sent ended the second's wait, and its reply was dropped.
    @Test func aFailedSendTalkedOverDoesNotDropTheNextTurnsReply() async throws {
        let (spoken, _) = try await run(firstFails: true)
        #expect(spoken.contains("New words."), "\(spoken)")
    }

    @Test func issue558ReplyEndNotifiesWhileTheConversationContinues() async throws {
        let server = StubServer { request in
            if request.path.hasSuffix("/send") { return .json(200, #"{"said":"sent","chat":"web-1","file":null}"#) }
            if request.path.hasSuffix("/stream") { return events("aaaaaaaaaaaaaaaa", "Here is the route.") }
            return .json(404, "{}")
        }
        let transcriber = PushedTranscriber(), speech = LoggedSpeech()
        let session = VoiceSession(client: server.client, instance: "example", cid: "web-1", instanceName: "Example",
                                   language: .en, tuning: VoiceTuning(endpointS: 0.3), transcriber: transcriber,
                                   speech: speech, sounds: NoSounds())
        var endedReplies = 0
        session.onReplyEnd = { endedReplies += 1 }
        try await session.start()
        defer { Task { await session.end() } }
        #expect(endedReplies == 0)
        transcriber.say("Show me the route.")
        try await waitFor("the reply to end and the session to listen again") {
            endedReplies > 0 && speech.said.contains("Here is the route.") && session.state == .listening
        }
        #expect(endedReplies == 1)
    }

    /// Issue 417: a reply already written whole was talked over, and the server was never told: the instance's next
    /// answer took its last paragraph as heard. Told once, before your next turn; the same when you close the
    /// conversation over it.
    @Test(arguments: [false, true])
    func whatWasHeardOfAFinishedReplyGoesBeforeYourNextTurn(closing: Bool) async throws {
        let server = StubServer { request in
            let path = request.path
            if path.hasSuffix("/send") { return .json(200, #"{"said":"sent","chat":"web-1","file":null}"#) }
            if path.hasSuffix("/stream") { return events("aaaaaaaaaaaaaaaa", "First point. Second point. The end.") }
            if path.hasSuffix("/position") { return .json(200, #"{"kept":true}"#) }
            return .json(404, #"{"error":{"code":"not_found","message":"no such route"}}"#)
        }
        let transcriber = PushedTranscriber(), speech = LoggedSpeech(finishes: false, at: SpeechPosition(id: 2, fraction: 0.6))
        let session = VoiceSession(client: server.client, instance: "tundra", instanceName: "Tundra", language: .en,
                                   tuning: VoiceTuning(endpointS: 0.3, workingSound: false),
                                   transcriber: transcriber, speech: speech, sounds: NoSounds())
        try await session.start()
        transcriber.say("What is the first question?")
        try await waitFor("the reply spoken") { speech.said.contains("The end.") }
        try await Task.sleep(for: .milliseconds(200))               // its stream has ended
        if closing {
            await session.end()
        } else {
            transcriber.say("Why is that so?")
            try await waitFor("the next turn") { server.requests.filter { $0.path.hasSuffix("/send") }.count == 2 }
            await session.end()
        }
        await session.waitForPendingSends()
        let calls = server.requests.filter { ["send", "stop", "position"].contains($0.path.components(separatedBy: "/").last) }
        #expect(calls.map { $0.path.components(separatedBy: "/").last } == (closing ? ["send", "position"] : ["send", "position", "send"]))
        let told = try #require(calls.first { $0.path.hasSuffix("/position") })
        let body = try #require(try JSONSerialization.jsonObject(with: told.body) as? [String: String])
        #expect(body == ["cid": "web-1", "reply": "aaaaaaaaaaaaaaaa", "before": "", "heard": "First point.",
                         "cut": " Second point.", "cut_heard": " Second", "why": closing ? "end" : "speech"])
    }
}
