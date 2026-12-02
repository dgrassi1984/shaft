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

    func start(language: VoiceLanguage, onResult: @escaping @Sendable (TranscriptEvent) -> Void) async throws {
        lock.withLock { self.onResult = onResult }
    }

    func stop() async { lock.withLock { onResult = nil } }

    func say(_ text: String) {
        let deliver = lock.withLock { onResult }
        deliver?(TranscriptEvent(text: text, isFinal: true, at: VoiceClock.now()))
    }
}

/// Speech that "plays" each utterance at once, logging what was queued.
private final class LoggedSpeech: SpeechOutput, @unchecked Sendable {
    private let lock = NSLock()
    private var queued: [String] = []

    var said: [String] { lock.withLock { queued } }

    func useVoice(identifier: String?, name: String?, language: VoiceLanguage) -> String? { nil }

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

/// A flag the stub's held answer waits on.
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
private func waitFor(_ what: String, seconds: Double = 10, _ done: () -> Bool) async throws {
    let deadline = Date().addingTimeInterval(seconds)
    while !done() {
        if Date() > deadline { Issue.record("timed out waiting for \(what)"); return }
        try await Task.sleep(for: .milliseconds(20))
    }
}

@MainActor
struct VoiceSessionOrderTests {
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
            .filter { $0 != "tundra" }                           // the voices lookup
        return (speech.said, paths)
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
