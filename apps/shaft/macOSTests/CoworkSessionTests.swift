import AVFoundation
import Foundation
import SHAFTKit
import Testing

@MainActor
struct CoworkSessionTests {
    @Test func cancelTalkDiscardsRequestsInEveryMode() async throws {
        for mode in CoworkSession.Mode.allCases {
            try await checkCancellation(mode)
        }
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

        #expect(!server.requests.contains { $0.method == "POST" })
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

    private func waitUntil(_ condition: () -> Bool) async throws {
        let deadline = ContinuousClock.now + .seconds(2)
        while !condition(), ContinuousClock.now < deadline {
            try await Task.sleep(for: .milliseconds(10))
        }
        try #require(condition())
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
    func playDone(onFinish: @escaping @MainActor () -> Void) {}
    func speak(id: String, body: String, voice: String?, speed: Double, language: VoiceLanguage, client: APIClient,
               waitToPlay: @escaping @MainActor () async -> Bool, onFinish: @escaping @MainActor (Bool) -> Void) {}
    func stopOutput() {}
    func notify(id: String, target: ChatTarget, line: String) {}
}
