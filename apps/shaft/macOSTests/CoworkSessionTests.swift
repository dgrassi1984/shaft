import AVFoundation
import Foundation
import SHAFTKit
import Testing

@MainActor
@Suite(.serialized)
struct CoworkSessionTests {
    @Test func cancelTalkDiscardsRequestsInEveryMode() async throws {
        for mode in CoworkSession.Mode.allCases {
            try await checkCancellation(mode)
        }
    }

    @Test func openingAndAnswerFinishOnlyAfterSpeech() async throws {
        try await withLiveSession { session, system, feed in
            let id = try await request(session, system: system, feed: feed)
            system.emit(.draft, text: "**[vo")
            system.emit(.draft, text: "ice]** Checking.")
            system.emit(.stepEnd, answer: false)
            try await waitUntil { system.sentences == ["Checking."] && system.sentenceWasHeard }
            system.finishSentence()
            system.emit(.toolStart)
            system.emit(.toolEnd)
            system.emit(.draft, text: "[voice] First. Second")
            try await waitUntil { system.sentences == ["Checking.", "First."] && system.sentenceWasHeard }
            feed.saved(id, body: "[voice] First. Second.")
            try await Task.sleep(for: .milliseconds(150))
            #expect(session.answers.isEmpty)
            system.finishSentence()
            try await waitUntil { system.sentences == ["Checking.", "First.", "Second."] && system.sentenceWasHeard }
            #expect(session.answers.isEmpty)
            system.finishSentence()
            try await waitUntil { session.answers.count == 1 }
            #expect(session.answers.first?.line == "First. Second.")
            #expect(session.answers.first?.route == .voice)
            #expect(system.wholeReplies.isEmpty)
        }
    }

    @Test(arguments: ["untagged", "[note]", "[done]"])
    func nonVoiceWaitsForSavedAnswer(tag: String) async throws {
        try await withLiveSession { session, system, feed in
            let id = try await request(session, system: system, feed: feed)
            let body = tag + " Saved."
            system.emit(.draft, text: body)
            system.emit(.stepEnd, answer: true)
            system.emit(.end)
            try await Task.sleep(for: .milliseconds(100))
            #expect(system.sentences.isEmpty)
            feed.saved(id, body: body)
            if tag == "[done]" {
                try await waitUntil { system.wholeReplies == ["Saved."] && system.sentenceWasHeard }
                system.finishSentence()
            }
            try await waitUntil { session.answers.count == 1 }
            #expect(session.answers.first?.route == (tag == "[done]" ? .done : .note))
            #expect(system.sentences.isEmpty)
        }
    }

    @Test func interruptionBecomesANote() async throws {
        try await withLiveSession { session, system, feed in
            let id = try await request(session, system: system, feed: feed)
            system.emit(.draft, text: "[voice] First. Second.")
            system.emit(.stepEnd, answer: true)
            try await waitUntil { system.sentences == ["First."] && system.sentenceWasHeard }
            session.hold(true)
            session.cancelTalk()
            feed.saved(id, body: "[voice] First. Second.")
            try await waitUntil { session.answers.first?.route == .note }
            #expect(system.sentences == ["First."])
            #expect(system.wholeReplies.isEmpty)
        }
    }

    @Test func failedStreamUsesTheSavedAnswer() async throws {
        try await withLiveSession { session, system, feed in
            let id = try await request(session, system: system, feed: feed)
            system.failStream()
            feed.saved(id, body: "[voice] Saved.")
            try await waitUntil { system.wholeReplies == ["Saved."] && system.sentenceWasHeard }
            system.finishSentence()
            try await waitUntil { session.answers.count == 1 }
            #expect(session.answers.first?.route == .voice)
            #expect(system.sentences.isEmpty)
        }
    }

    @Test func secondRequestWaitsBehindEarlierDelivery() async throws {
        try await withLiveSession { session, system, feed in
            let first = try await request(session, system: system, feed: feed)
            try await beginHeldRequest(session, system: system)
            session.hold(false)
            try await waitUntil { session.queue.active.count == 2 }
            let second = try #require(session.queue.active.last?.id)
            system.emit(.draft, text: "[voice] First.")
            system.emit(.stepEnd, answer: true)
            try await waitUntil { system.sentences == ["First."] && system.sentenceWasHeard }
            feed.saved(first, body: "[voice] First.")
            feed.saved(second, body: "[voice] Second.")
            try await Task.sleep(for: .milliseconds(150))
            #expect(system.wholeReplies.isEmpty)
            system.finishSentence()
            try await waitUntil { system.wholeReplies == ["Second."] && system.sentenceWasHeard }
            system.finishSentence()
            try await waitUntil { session.answers.map(\.id) == [first, second] }
        }
    }

    private func request(_ session: CoworkSession, system: TestCoworkSystem, feed: LiveFeedStub) async throws -> String {
        try await beginHeldRequest(session, system: system)
        session.hold(false)
        try await waitUntil { session.queue.active.count == 1 }
        let id = try #require(session.queue.active.first?.id)
        feed.running(id)
        try await waitUntil { system.stream != nil }
        return id
    }

    private func withLiveSession(_ test: (CoworkSession, TestCoworkSystem, LiveFeedStub) async throws -> Void) async throws {
        let suite = "shaft-cowork-live-\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        defaults.set("example", forKey: "cowork.instance")
        defaults.set("manual", forKey: "cowork.mode")
        defaults.set(false, forKey: VoicePreferences.refineDictationKey)
        let folder = FileManager.default.temporaryDirectory.appending(path: suite)
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = SetupStub()
        let feed = LiveFeedStub()
        server.answer { request in
            switch request.path {
            case "/app/v1/instances":
                return .init(200, """
                    {"instances":[{"name":"example","state":"idle","since":"","model":"","usd_today":0,
                    "line":"","last":null,"replying":false,"unread":false,"next_cycle":"","voice_mode":"off"}],"badge":0}
                    """)
            case "/app/v1/chat/example/cowork":
                return .init(200, #"{"chat":{"id":"daily","title":"Co-work"}}"#)
            case "/app/v1/chat/example/send":
                return .init(200, #"{"said":"queued","chat":"daily","file":null}"#)
            case "/app/v1/chat/example/daily":
                return .init(200, feed.body, hold: { try? await Task.sleep(for: .milliseconds(20)) })
            default:
                return .init(404, #"{"error":{"code":"not_found","message":"no"}}"#)
            }
        }
        let store = InstancesStore(client: APIClient(credential: server.credential, session: server.session),
                                   outbox: try Outbox(directory: folder.appending(path: "outbox")),
                                   drafts: DraftStore(directory: folder.appending(path: "drafts")))
        defer { store.stop() }
        await store.refresh()
        let system = TestCoworkSystem()
        let session = CoworkSession(defaults: defaults, system: system) { store }
        defer { session.shutdown() }
        session.setEnabled(true)
        session.startMonitoring()
        try await waitUntil { session.showsBadge }
        try await test(session, system, feed)
    }

    private func checkCancellation(_ mode: CoworkSession.Mode) async throws {
        let suite = "shaft-cowork-\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        defaults.set("example", forKey: "cowork.instance")
        defaults.set(mode.rawValue, forKey: "cowork.mode")
        defaults.set(false, forKey: VoicePreferences.refineDictationKey)

        let folder = FileManager.default.temporaryDirectory.appending(path: suite)
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = SetupStub()
        server.answer { request in
            if request.path == "/app/v1/instances" {
                return .init(200, """
                    {"instances":[{"name":"example","state":"idle","since":"","model":"","usd_today":0,
                    "line":"","last":null,"replying":false,"unread":false,"next_cycle":"","voice_mode":"off"}],"badge":0}
                    """)
            }
            return .init(404, #"{"error":{"code":"not_found","message":"no"}}"#)
        }
        let store = InstancesStore(client: APIClient(credential: server.credential, session: server.session),
                                   outbox: try Outbox(directory: folder.appending(path: "outbox")),
                                   drafts: DraftStore(directory: folder.appending(path: "drafts")))
        defer { store.stop() }
        await store.refresh()
        try #require(store.instances.first?.name == "example")

        let system = TestCoworkSystem()
        let session = CoworkSession(defaults: defaults, system: system) { store }
        defer { session.shutdown() }
        session.setEnabled(true)
        session.startMonitoring()
        if mode != .hold {
            try await waitUntil { session.showsBadge }
        }

        session.hold(true)
        session.hold(false)
        #expect(session.canCancelTalk)
        try await waitUntil { session.flash == .heard }
        let spokenAt = VoiceClock.now()
        system.transcriber.say("example cancel these words", at: spokenAt)
        try await waitUntil { session.state == .hearing("example cancel these words") }
        #expect(session.canCancelTalk)
        session.cancelTalk()
        expectCancelled(session)
        #expect(system.cues == [.heard, .ended])

        // A final result for the cancelled audio arrives on the still-open continuous stream.
        if mode != .hold {
            system.transcriber.say("example cancel these words", at: spokenAt)
            try await Task.sleep(for: .milliseconds(100))
            expectCancelled(session)
            #expect(system.cues == [.heard, .ended])
        } else {
            try await waitUntil { system.transcriber.stopped }
            #expect(IOSAudioUse.shared.owner == nil)
        }

        // The next press starts a new request. Keep the key down past the tap threshold.
        try await beginHeldRequest(session, system: system)
        session.cancelTalk()
        session.hold(false)
        expectCancelled(session)
        #expect(system.cues == [.heard, .ended, .heard, .ended])

        if mode == .hold {
            try await waitUntil { system.transcriber.stopped }
            try await beginHeldRequest(session, system: system)
            session.hold(false)
            #expect(session.canCancelTalk)   // the 700 ms release tail
            session.cancelTalk()
            try await Task.sleep(for: .milliseconds(800))
            expectCancelled(session)
            #expect(IOSAudioUse.shared.owner == nil)
        }

        #expect(!server.requests.contains { $0.path.hasSuffix("/send") })   // getting ready for the words is no request
    }

    private func beginHeldRequest(_ session: CoworkSession, system: TestCoworkSystem) async throws {
        session.hold(true)
        try await waitUntil { session.flash == .heard }
        system.transcriber.say("new request", at: VoiceClock.now())
        try await waitUntil { session.state == .hearing("new request") }
        try await Task.sleep(for: .milliseconds(350))
        #expect(session.canCancelTalk)
    }

    private func expectCancelled(_ session: CoworkSession) {
        #expect(!session.canCancelTalk)
        #expect(session.flash == nil)
        #expect(session.state == .listening)
        #expect(session.queue.active.isEmpty)
        #expect(session.queue.finished.isEmpty)
    }

    private func waitUntil(_ condition: () -> Bool, at source: SourceLocation = #_sourceLocation) async throws {
        let deadline = ContinuousClock.now + .seconds(5)
        while !condition(), ContinuousClock.now < deadline {
            try await Task.sleep(for: .milliseconds(10))
        }
        try #require(condition(), sourceLocation: source)
    }
}

private final class TestCoworkTranscriber: TranscriptSource, @unchecked Sendable {
    private let lock = NSLock()
    private var onResult: (@Sendable (TranscriptEvent) -> Void)?

    var stopped: Bool { lock.withLock { onResult == nil } }

    func start(language: VoiceLanguage, onResult: @escaping @Sendable (TranscriptEvent) -> Void) async throws {
        lock.withLock { self.onResult = onResult }
    }

    func stop() async { lock.withLock { onResult = nil } }

    func say(_ text: String, at: TimeInterval) {
        let deliver = lock.withLock { onResult }
        deliver?(TranscriptEvent(text: text, isFinal: true, at: VoiceClock.now(), audio: at...at))
    }
}

@MainActor
private final class TestCoworkSystem: CoworkSystem {
    let transcriber = TestCoworkTranscriber()
    var cues: [CoworkCue] = []
    var microphoneUser: String? { nil }
    var screenLocked: Bool { false }
    var recordingMeeting: Bool { false }

    func makeDictation(language: VoiceLanguage,
                       onAudio: (@Sendable (AVAudioPCMBuffer) -> Void)?) async throws -> (any TranscriptSource, VoiceAudioGraph) {
        (transcriber, VoiceAudioGraph(silent: true))
    }

    func acknowledge(_ cue: CoworkCue, instance: String, text: String) { cues.append(cue) }
    func endListening() { cues.append(.ended) }
    var stream: AsyncThrowingStream<ChatStreamEvent, Error>.Continuation?
    var sentences: [String] = []
    var wholeReplies: [String] = []
    var sentenceWasHeard = false
    private var playback: Task<Void, Never>?
    private var finish: (@MainActor (Bool, Bool) -> Void)?

    func followReply(client: APIClient, target: ChatTarget) -> AsyncThrowingStream<ChatStreamEvent, Error> {
        let (events, continuation) = AsyncThrowingStream<ChatStreamEvent, Error>.makeStream()
        stream = continuation
        return events
    }

    func emit(_ kind: ChatStreamEvent.Kind, text: String? = nil, answer: Bool? = nil) {
        var json: [String: Any] = ["seq": 1, "type": kind.rawValue, "reply": "reply"]
        if let text { json["text"] = text }
        if let answer { json["answer"] = answer }
        let event = try! JSONDecoder().decode(ChatStreamEvent.self, from: JSONSerialization.data(withJSONObject: json))
        stream?.yield(event)
        if kind == .end { stream?.finish() }
    }

    func failStream() { stream?.finish(throwing: URLError(.networkConnectionLost)) }

    func playDone(onFinish: @escaping @MainActor () -> Void) { onFinish() }
    func speak(id: String, body: String, voice: String?, speed: Double, language: VoiceLanguage, client: APIClient,
               waitToPlay: @escaping @MainActor () async -> Bool, onFinish: @escaping @MainActor (Bool) -> Void) {
        wholeReplies.append(body)
        begin(waitToPlay: waitToPlay) { _, finished in onFinish(finished) }
    }

    func speakSentence(id: String, body: String, voice: String?, speed: Double, language: VoiceLanguage, client: APIClient,
                       waitToPlay: @escaping @MainActor () async -> Bool,
                       onFinish: @escaping @MainActor (Bool, Bool) -> Void) {
        sentences.append(body)
        begin(waitToPlay: waitToPlay, onFinish: onFinish)
    }

    private func begin(waitToPlay: @escaping @MainActor () async -> Bool,
                       onFinish: @escaping @MainActor (Bool, Bool) -> Void) {
        sentenceWasHeard = false
        finish = onFinish
        playback = Task {
            let admitted = await waitToPlay()
            guard !Task.isCancelled else { return }
            sentenceWasHeard = admitted
            if !admitted {
                finish = nil
                onFinish(false, false)
            }
        }
    }

    func finishSentence() {
        let callback = finish
        finish = nil
        callback?(true, true)
    }

    func stopOutput() {
        playback?.cancel()
        finish = nil
    }
    func notify(id: String, target: ChatTarget, line: String) {}
}

private final class LiveFeedStub: @unchecked Sendable {
    private let lock = NSLock()
    private var reply: [String: Any]?
    private var items: [[String: Any]] = []

    func running(_ id: String) {
        lock.withLock {
            reply = ["started": "2026-12-01T10:00:00Z", "activity": [], "answer": "",
                     "watch_mids": [id]]                  // a server names no stream for a reply to the Mac
        }
    }

    func saved(_ id: String, body: String) {
        lock.withLock {
            reply = nil
            items.append(["type": "assistant", "key": "a\(items.count)", "k": items.count,
                          "ts": "2026-12-01T10:00:00Z", "content": body, "watch_mids": [id],
                          "activity": [], "incomplete": false, "docs": [], "attachments": [],
                          "answered": [], "opened": [], "last": true])
        }
    }

    var body: String {
        lock.withLock {
            let feed: [String: Any] = [
                "instance": "example", "partial": false, "version": "1", "live": "1",
                "reply": reply.map { $0 as Any } ?? NSNull(), "chat": NSNull(), "archived": false, "earlier": 0,
                "items": items, "queued": [], "last": NSNull(), "pending_feedback": [], "pending_edits": [], "mids": [], "can_stop": true, "can_end": true, "can_clear": true
            ]
            return String(decoding: try! JSONSerialization.data(withJSONObject: feed), as: UTF8.self)
        }
    }
}
