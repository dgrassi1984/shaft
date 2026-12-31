#if os(macOS)
import Foundation
import XCTest
@testable import SHAFTKit

// Voice M2's end-to-end check: a whole voice turn through VoiceSession against the fixture server
// (apps/shaft/DevServer/fixture_server.py: the real /app/v1, web_chat relay and stream over fake instances), with a
// recorded-speech file standing in for the microphone (FileTranscriber), real speech rendered on a silent engine and
// the generated working sound. Nothing is heard, no microphone is used, nothing takes focus. Test speech is made
// with `/usr/bin/say -o` into a temporary file.
//
// What it does not prove: echo cancellation (the file goes straight to the transcriber, and the output is silent),
// the live end-of-turn delay with a real voice, or the audio on the iPhone — M3, with the microphone and speakers.

/// The fixture server, started for one test on a free port over a temporary folder.
private final class FixtureServer {
    let process = Process()
    let dir = FileManager.default.temporaryDirectory.appendingPathComponent("shaft-fx-\(UUID().uuidString)")
    let port = Int.random(in: 20_000..<40_000)
    private(set) var link = ""

    init() throws {
        let python = URL(fileURLWithPath: "/opt/homebrew/opt/python@3.12/bin/python3.12")
        guard FileManager.default.isExecutableFile(atPath: python.path) else {
            throw XCTSkip("the fixture server needs python3.12 at \(python.path)")
        }
        let repo = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent()                    // Tests/SHAFTKitTests/<file> → the repository
        let script = repo.appendingPathComponent("apps/shaft/DevServer/fixture_server.py")
        process.executableURL = python
        process.arguments = [script.path, "serve", "--dir", dir.path, "--port", String(port)]
        var env = ProcessInfo.processInfo.environment
        env.removeValue(forKey: "VIRTUAL_ENV")
        env["PATH"] = "/opt/homebrew/bin:/usr/bin:/bin"
        process.environment = env
        let out = Pipe()
        process.standardOutput = out
        process.standardError = out
        try process.run()
        var text = ""
        let deadline = Date().addingTimeInterval(30)
        while Date() < deadline {
            let data = out.fileHandleForReading.availableData
            if data.isEmpty, !process.isRunning { break }
            text += String(decoding: data, as: UTF8.self)
            if let line = text.split(separator: "\n").first(where: { $0.hasPrefix("pair: ") }) {
                link = String(line.dropFirst(6))
                return
            }
        }
        stop()
        throw NotStarted(output: String(text.suffix(600)))      // a failure, never a skip: it hides a broken setup
    }

    struct NotStarted: Error { let output: String }

    func stop() {
        if process.isRunning { process.terminate(); process.waitUntilExit() }
        try? FileManager.default.removeItem(at: dir)
    }
}

/// What happened, with VoiceClock times, from every thread.
private final class Log: @unchecked Sendable {
    private let lock = NSLock()
    private var entries: [(at: TimeInterval, what: String)] = []

    func add(_ what: String) { lock.withLock { entries.append((VoiceClock.now(), what)) } }
    var all: [(at: TimeInterval, what: String)] { lock.withLock { entries } }
    func times(_ what: String) -> [TimeInterval] { all.filter { $0.what == what }.map(\.at) }
    func first(_ prefix: String) -> TimeInterval? { all.first { $0.what.hasPrefix(prefix) }?.at }
}

/// The real speech output, its calls and callbacks logged.
private final class RecordingSpeech: SpeechOutput, @unchecked Sendable {
    let inner: EngineSpeechOutput
    let log: Log
    private let lock = NSLock()
    private var texts: [Int: String] = [:]

    init(_ inner: EngineSpeechOutput, _ log: Log) { self.inner = inner; self.log = log }

    func useVoice(identifier: String?, name: String?, language: VoiceLanguage) -> String? {
        inner.useVoice(identifier: identifier, name: name, language: language)
    }

    func prepareVoice(identifier: String?, name: String?, language: VoiceLanguage) async
        -> (message: String?, standInName: String?) {
        await inner.prepareVoice(identifier: identifier, name: name, language: language)
    }

    func speak(id: Int, text: String, onStart: @escaping @Sendable (Int) -> Void,
               onFinish: @escaping @Sendable (Int) -> Void) {
        lock.withLock { texts[id] = text }
        log.add("queue \(text)")
        inner.speak(id: id, text: text,
                    onStart: { [log, self] in log.add("start \(self.text($0))"); onStart($0) },
                    onFinish: { [log, self] in log.add("finish \(self.text($0))"); onFinish($0) })
    }

    func stopAll() {
        log.add("stopAll")
        inner.stopAll()
    }

    func hold(_ on: Bool) {
        log.add(on ? "hold on" : "hold off")
        inner.hold(on)
    }

    private func text(_ id: Int) -> String { lock.withLock { texts[id] ?? "?" } }
}

/// The real generated sounds, the working sound's switches logged.
private final class RecordingSounds: VoiceSounds, @unchecked Sendable {
    let inner: GeneratedVoiceSounds
    let log: Log

    init(_ inner: GeneratedVoiceSounds, _ log: Log) { self.inner = inner; self.log = log }

    func working(_ on: Bool) { log.add(on ? "working on" : "working off"); inner.working(on) }
    func waiting(_ on: Bool) { log.add(on ? "waiting on" : "waiting off"); inner.waiting(on) }
    func duckWorking(_ ducked: Bool) { inner.duckWorking(ducked) }
    func setWorkingVolume(_ volume: Float) { inner.setWorkingVolume(volume) }
    func earcon(_ state: VoiceState) { log.add("state \(state.rawValue)"); inner.earcon(state) }
}

@MainActor
final class VoiceSessionEndToEndTests: XCTestCase {
    private var server: FixtureServer?

    override func tearDown() async throws {
        server?.stop()
    }

    /// A session over the fixture server, its speech and sounds logged, hearing `clips`.
    private func session(_ clips: [(URL, at: TimeInterval)], log: Log,
                         voice: String? = nil, language: VoiceLanguage = .en) async throws -> (VoiceSession, APIClient) {
        let server = try FixtureServer()
        self.server = server
        let credential = try await APIClient.pair(link: PairingLink(server.link))
        let client = APIClient(credential: credential)
        if let voice { _ = try await client.setVoice("tundra", language: "en", identifier: voice) }
        let graph = VoiceAudioGraph(silent: true)
        let speech = voice == nil ? EngineSpeechOutput(graph: graph)
            : EngineSpeechOutput(graph: graph, client: client, serverPatience: 10)
        let session = VoiceSession(client: client, instance: "tundra", instanceName: "Tundra", language: language,
                                   transcriber: FileTranscriber(clips),
                                   speech: RecordingSpeech(speech, log),
                                   sounds: RecordingSounds(GeneratedVoiceSounds(graph: graph), log), graph: graph)
        session.voiceLookupTimeout = .seconds(60)
        do {
            try await session.start()
        } catch let error as VoiceAudioError {
            if case .transcriberModelMissing = error { throw XCTSkip("\(error.localizedDescription)") }
            throw error
        }
        return (session, client)
    }

    /// Wait until `done`, or fail after `seconds`.
    private func wait(_ seconds: TimeInterval, _ what: String, _ done: () -> Bool) async throws {
        let deadline = Date().addingTimeInterval(seconds)
        while !done() {
            if Date() > deadline { XCTFail("timed out waiting for \(what)"); return }
            try await Task.sleep(for: .milliseconds(50))
        }
    }

    private func spokenTurns(_ client: APIClient) async throws -> [UserItem] {
        guard case .value(let feed, _) = try await client.feed("tundra") else { return [] }
        return (feed.content?.items ?? []).compactMap { if case .user(let u) = $0, u.via == "voice" { return u } else { return nil } }
    }

    /// The same Italian words as a statement and as a question: the transcriber may write both with a full stop; the
    /// server keeps, beside the unchanged words, that the pitch fell or rose. Needs a voice that can ask (Luca Enhanced).
    func testTheSameWordsAskedAndStatedReachTheServerWithTheirEndings() async throws {
        for (mark, ending) in [(".", "falling"), ("?", "rising")] {
            let clip = try spokenFile(
                "Il documento è pronto\(mark)", voice: "Luca (Enhanced)", fallback: false,
                unavailable: "no Luca (Enhanced) voice on this Mac"
            )

            let (session, client) = try await session([(clip, at: 0.5)], log: Log(), language: .it)
            var turns: [UserItem] = []
            let deadline = Date().addingTimeInterval(30)
            while turns.isEmpty, Date() < deadline {
                try await Task.sleep(for: .milliseconds(200))
                turns = try await spokenTurns(client)
            }
            await session.end()
            let text = try XCTUnwrap(turns.first).text
            XCTAssertTrue(text.lowercased().hasPrefix("il documento è pronto"), text)
            let manner = try XCTUnwrap(server.flatMap { Self.manner(in: $0.dir) }, "nothing kept for \(text)")
            let kept = try XCTUnwrap((manner["phrases"] as? [[String: Any]])?.first)
            XCTAssertEqual(kept["ending"] as? String, ending, "\(kept)")
            // Said only when the transcriber did not write the question itself (it often does not).
            XCTAssertEqual(kept["reads_as"] as? String, mark == "?" && !text.contains("?") ? "question" : nil, "\(kept)")
            // The first words heard: there is no usual voice yet, and the server is told so (issue 504).
            let status = manner["not_compared"] as? [String: String]
            XCTAssertEqual(status, ["pitch": "learning", "loudness": "learning", "pace": "learning", "pauses": "learning"])
            XCTAssertNil(manner["turn"])
            server?.stop()
        }
    }

    /// The `manner` kept with a turn, in the server's chat files.
    private static func manner(in dir: URL) -> [String: Any]? {
        let files = FileManager.default.enumerator(at: dir, includingPropertiesForKeys: nil)?.compactMap { $0 as? URL } ?? []
        for file in files where file.pathExtension == "json" {
            guard let data = try? Data(contentsOf: file),
                  let chat = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let turns = chat["turns"] as? [[String: Any]] else { continue }
            for turn in turns {
                if let manner = turn["manner"] as? [String: Any], manner["phrases"] is [[String: Any]] {
                    return manner
                }
            }
        }
        return nil
    }

    /// A spoken question that needs tools: it is sent with voice=1 and recorded as spoken; the narration and the
    /// answer are spoken in order; the working sound plays from the first tool_start through both tools with no gap
    /// (one on, one off) and stops before the answer is spoken; the reply's words never reach the transcript.
    func testASpokenTurnWithToolsIsSentSpokenAndTheWorkingSoundBridgesBothTools() async throws {
        let log = Log()
        let (session, client) = try await session([(try spokenFile("Please use a tool to check the garden."), at: 0.5)],
                                                  log: log)
        defer { Task { await session.end() } }
        try await wait(40, "the reply to be spoken") { log.first("start The lantern is beside the door.") != nil }
        try await wait(15, "listening again") { session.state == .listening && log.first("finish The lantern") != nil }

        let turns = try await spokenTurns(client)
        XCTAssertEqual(turns.count, 1, "one spoken turn: \(turns.map(\.text))")
        let turn = try XCTUnwrap(turns.first)
        XCTAssertEqual(turn.via, "voice")
        XCTAssertTrue(turn.text.lowercased().contains("tool"), turn.text)
        for word in ["gate", "lantern", "notes"] {
            XCTAssertFalse(turn.text.lowercased().contains(word), "the reply leaked into the transcript: \(turn.text)")
        }

        let queued = log.all.map(\.what).filter { $0.hasPrefix("queue ") }
        XCTAssertEqual(queued, ["queue I will check the garden notes.", "queue The garden gate is open.",
                                "queue The lantern is beside the door."])
        let on = log.times("working on"), off = log.times("working off")
        XCTAssertEqual(on.count, 1, "the working sound must not stop between back-to-back tools: \(log.all.map(\.what))")
        XCTAssertEqual(off.count, 1)
        if let start = on.first, let stop = off.first {
            XCTAssertGreaterThan(stop - start, 3.0, "two tools of 1.5 s with 0.3 s between: it covers both")
            let answer = try XCTUnwrap(log.first("queue The garden gate"))
            XCTAssertLessThanOrEqual(stop, answer + 0.05, "the working sound stops when the answer starts")
        }
        let latency = try XCTUnwrap(session.latency)
        XCTAssertGreaterThan(latency, 0)
        XCTAssertLessThan(latency, 8)
        print("e2e tool turn: latency \(String(format: "%.2f", latency)) s;",
              log.all.map { String(format: "%.2f %@", $0.at - log.all[0].at, $0.what) })
    }

    /// A reply that thinks 4.5 s in silence (its only status says "thinking"): nothing is said while it thinks —
    /// never "Tundra is thinking" — the waiting sound starts fillerS after your turn and stops before the answer is
    /// spoken.
    func testALongThinkPlaysTheWaitingSoundAndSaysNothing() async throws {
        let log = Log()
        let (session, _) = try await session([(try spokenFile("Take it slow and tell me about the garden."), at: 0.5)],
                                             log: log)
        defer { Task { await session.end() } }
        try await wait(40, "the answer to be spoken") { log.first("start The garden gate is open.") != nil }
        // Its second sentence can be queued after the first has started (seen missing in a full run, 2026-12-31).
        try await wait(15, "the rest of the answer") { log.first("queue The lantern is beside the door.") != nil }

        let queued = log.all.map(\.what).filter { $0.hasPrefix("queue ") }
        XCTAssertEqual(queued, ["queue The garden gate is open.", "queue The lantern is beside the door."],
                       "only the answer is spoken")
        let thinking = try XCTUnwrap(log.first("state thinking"))
        let on = log.times("waiting on"), off = log.times("waiting off")
        XCTAssertEqual(on.count, 1, "\(log.all.map(\.what))")
        XCTAssertEqual(off.count, 1, "\(log.all.map(\.what))")
        if let start = on.first, let stop = off.first {
            XCTAssertEqual(start - thinking, VoiceTuning().fillerS, accuracy: 0.3, "fillerS after your turn")
            let answer = try XCTUnwrap(log.first("queue The garden gate"))
            XCTAssertLessThanOrEqual(stop, answer + 0.05, "the waiting sound stops before the answer is spoken")
        }
        print("e2e slow turn:", log.all.map { String(format: "%.2f %@", $0.at - log.all[0].at, $0.what) })
    }

    /// Bug (in the car, 2026-12-02): talking while it still thought left the reply running, and it answered the turn
    /// you had been cut off in. Now your words stop it on the server, go as a turn of their own, and only the new
    /// reply is spoken.
    func testTalkingWhileItThinksStopsTheReplyAndOnlyTheAnswerToYourNewTurnIsSpoken() async throws {
        let log = Log()
        let (session, client) = try await session([
            (try spokenFile("Tell me slowly about the garden."), at: 0.5),
            (try spokenFile("Wait, what about the lantern by the door?"), at: 5.0),
        ], log: log)
        defer { Task { await session.end() } }
        try await wait(60, "the answer to the second turn to be spoken") {
            log.first("finish The lantern is beside the door.") != nil && session.state == .listening
        }
        guard case .value(let feed, _) = try await client.feed("tundra") else { return XCTFail("no feed") }
        let answers = (feed.content?.items ?? []).compactMap { if case .assistant(let a) = $0 { a } else { nil } }
        XCTAssertEqual(answers.map { $0.failure?.kind }, ["stopped", nil], "\(answers.map(\.content))")
        let turns = try await spokenTurns(client)
        XCTAssertEqual(turns.count, 2, "\(turns.map(\.text))")
        XCTAssertTrue(turns.last?.text.lowercased().hasPrefix("wait") ?? false, "\(turns.last?.text ?? "")")
        XCTAssertEqual(log.all.filter { $0.what == "queue The garden gate is open." }.count, 1, "spoken once")
        print("e2e barge while thinking:", log.all.map { String(format: "%.2f %@", $0.at - log.all[0].at, $0.what) })
    }

    /// Bug (#663): End pressed right after the last word, before the transcriber wrote it down, lost it or left the turn
    /// unanswered. It is sent whole, once, and answered in writing.
    func testEndRightAfterTheLastWordSendsItAndTheAnswerIsOnlyWritten() async throws {
        let log = Log()
        let (session, client) = try await session([(try spokenFile("Please describe the garden and the lantern."), at: 0.5)],
                                                  log: log)
        try await wait(20, "the first words") { session.transcript.split(separator: " ").count >= 3 }
        await session.end()
        await session.waitUntilClosed()
        XCTAssertEqual(session.state, .ended)
        var answers: [AssistantItem] = []
        for _ in 0..<100 where answers.isEmpty {
            try await Task.sleep(for: .milliseconds(100))
            guard case .value(let feed, _) = try await client.feed("tundra") else { continue }
            answers = (feed.content?.items ?? []).compactMap { if case .assistant(let a) = $0 { a } else { nil } }
        }
        let turns = try await spokenTurns(client)
        XCTAssertEqual(turns.count, 1, "\(turns.map(\.text))")
        XCTAssertTrue(turns.first?.text.lowercased().hasPrefix("please describe") ?? false, "\(turns.first?.text ?? "")")
        XCTAssertEqual(answers.map(\.content), ["The garden gate is open. The lantern is beside the door."])
        XCTAssertNil(answers.first?.failure)
        XCTAssertFalse(log.all.contains { $0.what.hasPrefix("queue ") }, "nothing is said once it closed")
    }

    /// #664: the instance takes its leave, and the conversation closes by itself once the goodbye was said.
    func testTheInstancesGoodbyeClosesTheConversationOnceItWasSaid() async throws {
        let log = Log()
        let (session, client) = try await session([(try spokenFile("All right, bye, good night."), at: 0.5)], log: log)
        var hungUp: TimeInterval?
        session.onHangUp = { hungUp = VoiceClock.now() }
        defer { Task { await session.end() } }
        try await wait(40, "the conversation to close") { hungUp != nil }
        let said = try XCTUnwrap(log.first("finish Good night, until tomorrow."), "\(log.all.map(\.what))")
        XCTAssertGreaterThanOrEqual(try XCTUnwrap(hungUp) - said, 1.4, "time to say something more")
        XCTAssertFalse(log.all.contains { $0.what.contains("end talk") })
        guard case .value(let feed, _) = try await client.feed("tundra") else { return XCTFail("no feed") }
        let answers = (feed.content?.items ?? []).compactMap { if case .assistant(let a) = $0 { a } else { nil } }
        XCTAssertEqual(answers.map(\.content), ["Good night, until tomorrow."])
        XCTAssertEqual(answers.first?.closesTalk, true)
    }

    /// Barge-in: while a long answer is spoken, you talk; its speech and the reply itself stop at once (the server
    /// is asked to stop, after the send that started the reply), your words go in as a spoken turn of their own, and
    /// the new reply answering it is followed and spoken — whether the send landed while the stop was still under way
    /// (the server answers it next) or after.
    func testABargeInStopsTheReplySendsYourTurnAndItsAnswerIsSpoken() async throws {
        let log = Log()
        let (session, client) = try await session([
            (try spokenFile("Tell me the long story now."), at: 0.5),
            (try spokenFile("Wait, what about the lantern by the door?"), at: 10),
        ], log: log)
        defer { Task { await session.end() } }
        try await wait(60, "the answer to the interjection to be spoken") {
            log.first("finish The lantern is beside the door.") != nil && session.state == .listening
        }

        let turns = try await spokenTurns(client)
        XCTAssertEqual(turns.count, 2, "\(turns.map(\.text))")
        XCTAssertEqual(turns.map(\.via), ["voice", "voice"])
        XCTAssertTrue(turns.first?.text.lowercased().contains("long") ?? false)
        // Whole, nothing lost or added at its start (M3: "to. Wait, …" when the transcriber was asked to finalize early).
        XCTAssertTrue(turns.last?.text.lowercased().hasPrefix("wait") ?? false, "\(turns.last?.text ?? "")")

        // Two answers, the second to your turn. (The fixture's long reply has streamed all its text before you speak,
        // so there is nothing left to stop on the server: VoiceTurnTests cover stopping a reply still running.)
        guard case .value(let feed, _) = try await client.feed("tundra") else { return XCTFail("no feed") }
        let answers = (feed.content?.items ?? []).compactMap { if case .assistant(let a) = $0 { a } else { nil } }
        XCTAssertEqual(answers.count, 2, "\(answers.map(\.content))")
        XCTAssertNil(answers.last?.failure)

        let stop = try XCTUnwrap(log.first("stopAll"), "the speech was never stopped")
        XCTAssertGreaterThan(stop - log.all[0].at, 10, "not before you spoke")
        let started = log.all.filter { $0.what.hasPrefix("start Lantern number") }
        XCTAssertGreaterThan(started.count, 0, "the long answer was being spoken")
        XCTAssertLessThan(started.count, 10, "barge-in cut the long answer short")
        XCTAssertTrue(started.allSatisfy { $0.at < stop }, "nothing of the long answer starts after the barge-in")
        let answer = try XCTUnwrap(log.first("queue The garden gate is open."), "the new turn's answer was not spoken")
        XCTAssertGreaterThan(answer, stop)
        print("e2e barge-in:", log.all.map { String(format: "%.2f %@", $0.at - log.all[0].at, $0.what) })
    }

    /// Issue 543: a hum over the speech stopped it for good. It waits and goes on from there: no sentence twice or lost,
    /// nothing sent, nothing stopped on the server.
    func testAHumWhileItSpeaksPausesItAndItGoesOn() async throws {
        let log = Log()
        let (session, client) = try await session([
            (try spokenFile("Tell me the long story now."), at: 0.5),
            (try spokenFile("hmm", voice: "Daniel"), at: 10),
        ], log: log)
        defer { Task { await session.end() } }
        try await wait(90, "the whole story spoken") { log.first("finish Lantern number 10 ") != nil && session.state == .listening }
        let what = log.all.map(\.what)
        XCTAssertNil(log.first("stopAll"), "\(what)")
        XCTAssertEqual(what.filter { $0.hasPrefix("hold ") }, ["hold on", "hold off"])
        for n in 1...10 {
            XCTAssertEqual(what.filter { $0.hasPrefix("start Lantern number \(n) ") }.count, 1, "sentence \(n) once")
        }
        let on = try XCTUnwrap(log.first("hold on")), off = try XCTUnwrap(log.first("hold off"))
        XCTAssertLessThan(off - on, 1.5, "it goes on soon after the quiet")
        let turns = try await spokenTurns(client)
        XCTAssertEqual(turns.count, 1, "\(turns.map(\.text))")
        print("e2e hum: held \(String(format: "%.2f", off - on)) s;", log.all.map { String(format: "%.2f %@", $0.at - log.all[0].at, $0.what) })
    }

    /// Issue 543, the other side: one short word still stops it.
    func testNoWhileItSpeaksStopsIt() async throws {
        let log = Log()
        let (session, client) = try await session([
            (try spokenFile("Tell me the long story now."), at: 0.5),
            (try spokenFile("no", voice: "Daniel"), at: 10),
        ], log: log)
        defer { Task { await session.end() } }
        try await wait(40, "the speech to stop") { log.first("stopAll") != nil }
        XCTAssertNil(log.first("start Lantern number 10 "))
        var turns: [UserItem] = []
        for _ in 0..<100 where turns.count < 2 {
            try await Task.sleep(for: .milliseconds(100))
            turns = try await spokenTurns(client)
        }
        XCTAssertTrue(turns.last?.text.lowercased().hasPrefix("no") ?? false, "\(turns.map(\.text))")
        print("e2e no:", log.all.map { String(format: "%.2f %@", $0.at - log.all[0].at, $0.what) })
    }

    /// Words that begin with "add" while it speaks: the speech waits and goes on from there, nothing is stopped or
    /// lost, and what you said reaches the server in the same conversation.
    func testAddingWhileItSpeaksHoldsTheSpeechAndGoesOn() async throws {
        let log = Log()
        let (session, client) = try await session([
            (try spokenFile("Tell me the long story now."), at: 0.5),
            (try spokenFile("Add that the lantern is by the door."), at: 10),
        ], log: log)
        defer { Task { await session.end() } }
        try await wait(90, "the whole story spoken, then the answer to what was added") {
            log.first("finish Lantern number 10 ") != nil && log.first("finish The lantern is beside the door.") != nil
        }
        let what = log.all.map(\.what)
        XCTAssertNil(log.first("stopAll"), "\(what)")
        XCTAssertEqual(what.filter { $0.hasPrefix("hold ") }, ["hold on", "hold off"])
        for n in 1...10 {
            XCTAssertEqual(what.filter { $0.hasPrefix("finish Lantern number \(n) ") }.count, 1, "sentence \(n) once")
        }
        // By what happened, not by when: the report of a sentence that ended just before the hold may come late on a
        // busy Mac. Speech that went on would start the next sentence, as you talk for longer than one lasts.
        let on = try XCTUnwrap(what.firstIndex(of: "hold on")), off = try XCTUnwrap(what.firstIndex(of: "hold off"))
        let held = what[on..<max(on, off)]
        XCTAssertFalse(held.contains { $0.hasPrefix("start ") }, "nothing plays while you talk: \(what)")
        XCTAssertLessThanOrEqual(held.filter { $0.hasPrefix("finish ") }.count, 1, "nothing plays while you talk: \(what)")
        let turns = try await spokenTurns(client)
        XCTAssertEqual(turns.count, 2, "\(turns.map(\.text))")
        XCTAssertTrue(turns.last?.text.lowercased().hasPrefix("add") ?? false, "\(turns.last?.text ?? "")")
        print("e2e add:", log.all.map { String(format: "%.2f %@", $0.at - log.all[0].at, $0.what) })
    }

    /// A reply whose first sentence has a tone, in a voice that can express it: the app never sees the mark, and the
    /// audio it asks for, by the text it was sent, is made in that tone for that sentence only.
    func testASentenceWithAToneIsSpokenInItAndItsMarkIsNeverSeen() async throws {
        let log = Log()
        let (session, client) = try await session([(try spokenFile("Tell me about the garden."), at: 0.5)], log: log,
                                                  voice: "server:zonos:rupert")
        defer { Task { await session.end() } }
        try await wait(40, "the answer to be spoken") { log.first("finish The lantern is beside the door.") != nil }

        XCTAssertEqual(log.all.map(\.what).filter { $0.hasPrefix("queue ") },
                       ["queue The garden gate is open.", "queue The lantern is beside the door."])
        struct Said: Decodable { var text: String; var tone: String? }
        let file = try XCTUnwrap(server).dir.appendingPathComponent("sup/speech.jsonl")
        let said = try String(contentsOf: file, encoding: .utf8).split(separator: "\n")
            .map { try JSONDecoder().decode(Said.self, from: Data($0.utf8)) }
        XCTAssertEqual(said.first { $0.text == "The garden gate is open." }?.tone, "happy", "\(said)")
        XCTAssertTrue(said.contains { $0.text == "The lantern is beside the door." && $0.tone == nil }, "\(said)")
        guard case .value(let feed, _) = try await client.feed("tundra") else { return XCTFail("no feed") }
        XCTAssertFalse((feed.content?.items ?? []).contains { "\($0)".contains("tone:") })
    }

    /// A voice of the server's chosen for an instance, over the real route and the fixture's tone: the app plays what
    /// the server streams, sentence after sentence.
    func testAServerVoiceIsChosenAndPlayed() async throws {
        let server = try FixtureServer()
        self.server = server
        let client = APIClient(credential: try await APIClient.pair(link: PairingLink(server.link)))
        let offered = try await client.voices("tundra").available["server"] ?? []
        let voice = try XCTUnwrap(offered.first { $0.identifier == "server:pocket:giovanni" })
        let chosen = try await client.setVoice("tundra", language: "it", identifier: voice.identifier)
        XCTAssertEqual(chosen.voices["it"].flatMap { $0 }?.identifier, voice.identifier)

        let graph = VoiceAudioGraph(silent: true), log = Log()
        try graph.start()
        defer { graph.stop() }
        let speech = RecordingSpeech(EngineSpeechOutput(graph: graph, client: client, serverPatience: 10), log)
        _ = await speech.prepareVoice(identifier: voice.identifier, name: voice.name, language: .it)
        for (id, text) in ["Ciao.", "Come stai?"].enumerated() {
            speech.speak(id: id, text: text, onStart: { _ in }, onFinish: { _ in })
        }
        try await wait(20, "both sentences played") { log.first("finish Come stai?") != nil }
        XCTAssertEqual(log.all.map(\.what).filter { !$0.hasPrefix("queue") },
                       ["start Ciao.", "finish Ciao.", "start Come stai?", "finish Come stai?"])
        var pieces = 0
        for try await _ in try XCTUnwrap(ServerSpeech(client: client, voice: voice.identifier)).speak("Ciao.") { pieces += 1 }
        XCTAssertGreaterThan(pieces, 0, "the server itself spoke, not the stand-in")
    }
}
#endif
