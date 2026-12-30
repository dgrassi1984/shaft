import AVFoundation
import Foundation
@testable import SHAFTKit
import XCTest

// What the voice graph does when the system changes the audio under it (M3 lane V2): an engine configuration change
// (a device's format changed: AirPods in or out, another input on the Mac), a route change on iOS, an interruption (a
// call, Siri). All on a silent graph: the main mixer's output volume is 0, the input node is never touched, nothing is
// heard. The system's own act is imitated — the engine stopped under the graph, then the notification posted — since
// no test can plug AirPods in; the interruption and route handlers are called as the iOS observers call them.

/// Collects the samples a tap on a node sees.
private final class Samples: @unchecked Sendable {
    private let lock = NSLock()
    private var samples: [Float] = []

    func add(_ buffer: AVAudioPCMBuffer) {
        guard let channel = buffer.floatChannelData?[0] else { return }
        let piece = Array(UnsafeBufferPointer(start: channel, count: Int(buffer.frameLength)))
        lock.withLock { samples.append(contentsOf: piece) }
    }
    var count: Int { lock.withLock { samples.count } }
    func rms(from start: Int) -> Float {
        let tail = lock.withLock { Array(samples[min(start, samples.count)...]) }
        guard !tail.isEmpty else { return 0 }
        return (tail.reduce(0) { $0 + $1 * $1 } / Float(tail.count)).squareRoot()
    }
}

private final class Events: @unchecked Sendable {
    private let lock = NSLock()
    private var stored: [String] = []
    func add(_ value: String) { lock.withLock { stored.append(value) } }
    var values: [String] { lock.withLock { stored } }
}

final class VoiceAudioGraphChangeTests: XCTestCase {
    /// What the system does on a device change: it stops the engine, then posts the configuration change.
    private func systemChangesConfiguration(of graph: VoiceAudioGraph) {
        graph.engine.stop()
        NotificationCenter.default.post(name: .AVAudioEngineConfigurationChange, object: graph.engine)
    }

    /// Sound kept coming from the working player for `seconds` after `start` frames (a loop at volume 0.25 is about
    /// 0.05 RMS; silence is 0).
    private func workingSoundFlows(_ samples: Samples, after seconds: TimeInterval) async throws -> Bool {
        let from = samples.count
        try await Task.sleep(for: .seconds(seconds))
        return samples.count - from > Int(0.5 * seconds * VoiceAudioGraph.playerFormat.sampleRate)
            && samples.rms(from: from) > 0.02
    }

    func testAConfigurationChangeStartsTheEngineAgainAndTheWorkingSoundLoopsOn() async throws {
        let graph = VoiceAudioGraph(silent: true)
        defer { graph.stop() }
        let sounds = GeneratedVoiceSounds(graph: graph, volume: 0.25)
        graph.keepWorkingSound(sounds)
        let samples = Samples()
        sounds.working(true)
        graph.workingPlayer.installTap(onBus: 0, bufferSize: 1024, format: nil) { buffer, _ in samples.add(buffer) }
        defer { graph.workingPlayer.removeTap(onBus: 0) }
        let before = try await workingSoundFlows(samples, after: 0.4)
        XCTAssertTrue(before, "the working sound did not play before the change")

        systemChangesConfiguration(of: graph)
        let back = await eventually { graph.isRunning && graph.workingPlayer.isPlaying }
        XCTAssertTrue(back, "the graph and its working sound did not run again after a configuration change")
        XCTAssertEqual(graph.restarts, 1)
        XCTAssertTrue(sounds.isWorking)
        // A stopped engine drops the loop the player had queued (a player still "playing" plays silence): without
        // the loop queued again, the sound stays off until the next tool starts.
        let after = try await workingSoundFlows(samples, after: 0.5)
        XCTAssertTrue(after, "the working sound stayed silent after the configuration change")
    }

    func testAConfigurationChangeQueuesTheWaitingSoundAgain() async throws {
        let graph = VoiceAudioGraph(silent: true)
        defer { graph.stop() }
        let sounds = GeneratedVoiceSounds(graph: graph, volume: 0.25)
        graph.keepWorkingSound(sounds)
        sounds.waiting(true)
        XCTAssertTrue(graph.workingPlayer.isPlaying)
        systemChangesConfiguration(of: graph)
        let back = await eventually { graph.isRunning && graph.workingPlayer.isPlaying }
        XCTAssertTrue(back, "the waiting sound stayed silent after a configuration change")
        XCTAssertEqual(sounds.playingLoop, .waiting)
    }

    /// Bug: a restart whose first try failed lost "the players were stopped", so the try that
    /// succeeded ran no restart handler and the loop stayed silent.
    func testARestartWhoseFirstTryFailsStillQueuesTheLoopAgain() async throws {
        let graph = VoiceAudioGraph(silent: true)
        defer { graph.stop() }
        let sounds = GeneratedVoiceSounds(graph: graph, volume: 0.25)
        graph.keepWorkingSound(sounds)
        sounds.waiting(true)
        graph.failingStarts = 1
        systemChangesConfiguration(of: graph)
        let back = await eventually { graph.isRunning && graph.workingPlayer.isPlaying }
        XCTAssertTrue(back, "the loop stayed silent after a restart whose first try failed")
        XCTAssertEqual(graph.restarts, 1)
        XCTAssertEqual(graph.failingStarts, 0)
    }

    /// Bug: a loop switched on while the graph could not start was forgotten.
    func testALoopSwitchedOnWhileTheGraphCannotStartPlaysAtTheNextSound() throws {
        let graph = VoiceAudioGraph(silent: true)
        defer { graph.stop() }
        let sounds = GeneratedVoiceSounds(graph: graph, volume: 0.25)
        graph.failingStarts = 1
        sounds.waiting(true)
        XCTAssertFalse(graph.isRunning)
        XCTAssertTrue(sounds.isWaiting, "the switch was dropped with the failed start")
        sounds.earcon(.thinking)
        XCTAssertTrue(graph.isRunning)
        XCTAssertEqual(sounds.playingLoop, .waiting)
        XCTAssertTrue(graph.workingPlayer.isPlaying)
    }

    /// Bug: resuming the loops started the graph again, even one its owner had stopped (the session
    /// ended while the restart handler ran).
    func testResumingTheLoopsNeverStartsAGraphItsOwnerStopped() {
        let graph = VoiceAudioGraph(silent: true)
        let sounds = GeneratedVoiceSounds(graph: graph, volume: 0.25)
        sounds.waiting(true)
        graph.stop()
        sounds.resumeLoops()
        XCTAssertFalse(graph.isRunning, "the stopped graph was started again")
        sounds.waiting(false)
    }

    /// A graph whose echo cancellation is on or off as the test says.
    private final class Cancellation: @unchecked Sendable {
        private let lock = NSLock()
        private var on: Bool, takes: Bool, asked = 0
        init(on: Bool, takes: Bool = true) { self.on = on; self.takes = takes }
        var isOn: Bool { lock.withLock { on } }
        var turnedOn: Int { lock.withLock { asked } }
        func turnOn() { lock.withLock { asked += 1; if takes { on = true } } }
        func lose() { lock.withLock { on = false } }
    }

    private func graph(_ cancellation: Cancellation) -> VoiceAudioGraph {
        let graph = VoiceAudioGraph(silent: true)
        graph.cancellationForTests = (isOn: { cancellation.isOn }, turnOn: { cancellation.turnOn() })
        return graph
    }

    /// Found in the diagnosis of a voice that heard itself: nothing read echo cancellation back after a restart.
    func testEchoCancellationLostInARestartIsTurnedOnAgainAndTold() async throws {
        let cancellation = Cancellation(on: true), graph = graph(cancellation), told = Events()
        defer { graph.stop() }
        graph.onAudioChange = { told.add($0.rawValue) }
        try graph.start()
        XCTAssertEqual(told.values, ["start"])
        try graph.start()
        XCTAssertEqual(told.values, ["start"], "a graph that runs already changed nothing")
        XCTAssertEqual(graph.audioState().cancelling, true)

        systemChangesConfiguration(of: graph)
        let ran = await eventually { told.values.count == 2 }
        XCTAssertTrue(ran)
        XCTAssertEqual(told.values.last, "restart")
        XCTAssertEqual(cancellation.turnedOn, 0, "it was on: nothing to turn on")

        cancellation.lose()
        systemChangesConfiguration(of: graph)
        let repaired = await eventually { told.values.count == 3 }
        XCTAssertTrue(repaired)
        XCTAssertEqual(told.values.last, "repair")
        XCTAssertEqual(cancellation.turnedOn, 1)
        XCTAssertEqual(graph.repairs, 1)
        XCTAssertTrue(graph.isRunning)
        XCTAssertEqual(graph.audioState().cancelling, true)
    }

    /// Found in review: the repair stopped the sentence that the restart had just let go on.
    func testARepairWaitsForTheSpeechOnThePlayer() async throws {
        let cancellation = Cancellation(on: true), graph = graph(cancellation)
        defer { graph.stop() }
        try graph.start()
        graph.speechQueued(2)
        cancellation.lose()
        let drops = graph.dropCount
        graph.interruptionBegan()
        graph.interruptionEnded(shouldResume: true)
        XCTAssertEqual(graph.restarts, 1)
        XCTAssertEqual(cancellation.turnedOn, 0)
        XCTAssertEqual(graph.dropCount, drops, "the speech was dropped")
        graph.speechQueued(0)
        let repaired = await eventually { graph.repairs == 1 }
        XCTAssertTrue(repaired)
        XCTAssertTrue(graph.isRunning)
    }

    /// Found in review: the Echo check, speaking during a call, started the paused engine again.
    func testAGraphThatRefusesToResumeStaysPausedDuringACall() throws {
        let graph = VoiceAudioGraph(silent: true)
        defer { graph.stop() }
        graph.refusesToResume = true
        try graph.start()
        graph.interruptionBegan()
        XCTAssertThrowsError(try graph.start())
        XCTAssertTrue(graph.isInterrupted)
    }

    /// Apple: after the audio services restart, the engine and its players must be made anew. The old ones were started again.
    func testAfterTheAudioServicesRestartTheEngineIsMadeAnewAndTheLoopGoesOn() async throws {
        let graph = VoiceAudioGraph(silent: true), told = Events()
        defer { graph.stop() }
        let sounds = GeneratedVoiceSounds(graph: graph, volume: 0.25)
        graph.keepWorkingSound(sounds)
        graph.onMicrophoneLost = { told.add("lost") }
        graph.speechRate = 1.2
        sounds.working(true)
        let engine = graph.engine, player = graph.workingPlayer
        graph.onAudioChange = { told.add($0.rawValue) }
        graph.mediaServicesReset()
        XCTAssertFalse(graph.engine === engine)
        XCTAssertFalse(graph.workingPlayer === player)
        XCTAssertTrue(graph.isRunning)
        XCTAssertEqual(graph.speechSpeed.rate, 1.2, accuracy: 0.001)
        XCTAssertFalse(graph.speechSpeed.bypass)
        XCTAssertEqual(told.values, ["reset", "lost"], "the microphone's owner must listen afresh, once")
        let loops = await eventually { graph.workingPlayer.isPlaying }
        XCTAssertTrue(loops, "the working sound stayed silent")

        let restarts = graph.restarts
        NotificationCenter.default.post(name: .AVAudioEngineConfigurationChange, object: engine)
        try await Task.sleep(for: .milliseconds(300))
        XCTAssertEqual(graph.restarts, restarts, "the old engine's changes are no more ours")
        systemChangesConfiguration(of: graph)
        let ran = await eventually { graph.restarts > restarts && graph.isRunning }
        XCTAssertTrue(ran, "the new engine's changes must be followed")
    }

    /// The completions of a dead player may never come: a sentence waiting for them held every later one back.
    func testTheSentenceLostInAResetEndsAndTheNextIsSaid() async throws {
        let graph = VoiceAudioGraph(silent: true), told = Events()
        defer { graph.stop() }
        let speech = EngineSpeechOutput(graph: graph)
        speech.speak(id: 1, text: "This sentence is long enough to be under way when the audio services restart.",
                     onStart: { _ in told.add("start 1") }, onFinish: { _ in told.add("finish 1") })
        let began = await eventually { told.values == ["start 1"] }
        XCTAssertTrue(began)
        // Rendered ahead or not, the next one was not begun: it is said whole on the new engine.
        speech.speak(id: 2, text: "And this one follows.", onStart: { _ in told.add("start 2") },
                     onFinish: { _ in told.add("finish 2") })
        try await Task.sleep(for: .milliseconds(500))
        let old = graph.speechPlayer
        old.pause()                                // its completions never come
        graph.mediaServicesReset()
        let ended = await eventually(within: .seconds(2)) { told.values.contains("finish 1") }
        XCTAssertTrue(ended, "it was waited for: \(told.values)")
        let next = await eventually { told.values.last == "finish 2" }
        XCTAssertTrue(next)
        XCTAssertEqual(told.values, ["start 1", "finish 1", "start 2", "finish 2"], "one end each")
        XCTAssertEqual(speech.position?.lost, [1], "the second one was really played")
        XCTAssertEqual(speech.position?.fraction, 1)
    }

    /// Found in review: the call came while the engine was being made anew: speech found no player to wait on, and was lost.
    func testACallWhileTheEngineIsMadeAnewKeepsWhatWaits() async throws {
        let graph = VoiceAudioGraph(silent: true), told = Events()
        defer { graph.stop() }
        graph.onMicrophoneLost = { told.add("lost") }
        try graph.start()
        graph.failingRestarts = 1                                  // the next try comes 0.3 s later
        let done = expectation(description: "the reset is over")
        Thread.detachNewThread { graph.mediaServicesReset(); done.fulfill() }
        let failed = await eventually { graph.failingRestarts == 0 }
        XCTAssertTrue(failed)
        graph.interruptionBegan()
        await fulfillment(of: [done], timeout: 5)
        XCTAssertFalse(graph.isRunning)
        XCTAssertEqual(told.values, [], "not during the call")
        let piece = try XCTUnwrap(AVAudioPCMBuffer(pcmFormat: VoiceAudioGraph.playerFormat, frameCapacity: 480))
        piece.frameLength = 480
        XCTAssertNotNil(graph.queueSpeech(piece, count: 1, held: false, resets: 1) { told.add("played") }, "said after the call")
        graph.interruptionEnded(shouldResume: true)
        let both = await eventually { told.values.count == 2 }
        XCTAssertTrue(both, "\(told.values)")
        XCTAssertEqual(Set(told.values), ["lost", "played"])
    }

    /// Found in review: told of the first of two resets, it took the count of the second, whose engine was not running yet:
    /// what waited was tried on it and lost.
    func testTheSentenceWaitingIsSaidAfterTwoResetsCloseTogether() async throws {
        let graph = VoiceAudioGraph(silent: true), told = Events()
        defer { graph.stop() }
        _ = graph.addResetHandler { [weak graph] count in          // told before the speech is
            guard count == 1, let graph else { return }
            graph.failingRestarts = 3              // the second engine runs after 2.1 s, long after a sentence is rendered
            Thread.detachNewThread { graph.mediaServicesReset() }
            while graph.resets < 2 { Thread.sleep(forTimeInterval: 0.01) }
        }
        let speech = EngineSpeechOutput(graph: graph)
        speech.speak(id: 1, text: "This sentence is long enough to be under way when the audio services restart.",
                     onStart: { _ in told.add("start 1") }, onFinish: { _ in told.add("finish 1") })
        let began = await eventually { told.values == ["start 1"] }
        XCTAssertTrue(began)
        speech.speak(id: 2, text: "And this one follows.", onStart: { _ in told.add("start 2") },
                     onFinish: { _ in told.add("finish 2") })
        graph.mediaServicesReset()
        XCTAssertEqual(graph.resets, 2)
        let said = await eventually { told.values.last == "finish 2" }
        XCTAssertTrue(said)
        XCTAssertEqual(told.values, ["start 1", "finish 1", "start 2", "finish 2"], "one end each")
        XCTAssertEqual(speech.position?.lost, [1], "the second one was really played")
    }

    /// Found in review: one made before the resets were followed stayed in use, dead, after a reset right then.
    func testTheSynthesizerIsMadeWhenNeededAndAnewAfterAReset() async throws {
        let graph = VoiceAudioGraph(silent: true), told = Events()
        defer { graph.stop() }
        let speech = EngineSpeechOutput(graph: graph)
        XCTAssertNil(speech.currentSynthesizer, "too early: a reset before this moment is not told")
        speech.speak(id: 1, text: "One.", onStart: { _ in }, onFinish: { _ in told.add("finish 1") })
        let first = await eventually { told.values == ["finish 1"] }
        XCTAssertTrue(first)
        let before = try XCTUnwrap(speech.currentSynthesizer)
        graph.mediaServicesReset()
        speech.speak(id: 2, text: "Two.", onStart: { _ in }, onFinish: { _ in told.add("finish 2") })
        let second = await eventually { told.values == ["finish 1", "finish 2"] }
        XCTAssertTrue(second)
        XCTAssertFalse(try XCTUnwrap(speech.currentSynthesizer) === before)
    }

    func testAResetDuringACallWaitsForItsEndAndOneAfterTheEndStartsNothing() async throws {
        let graph = VoiceAudioGraph(silent: true), told = Events()
        graph.onMicrophoneLost = { told.add("lost") }
        try graph.start()
        graph.interruptionBegan()
        graph.mediaServicesReset()
        XCTAssertFalse(graph.isRunning)
        XCTAssertTrue(graph.isInterrupted)
        let piece = try XCTUnwrap(AVAudioPCMBuffer(pcmFormat: VoiceAudioGraph.playerFormat, frameCapacity: 480))
        piece.frameLength = 480
        XCTAssertNotNil(graph.queueSpeech(piece, count: 1, held: false, resets: 1) { told.add("played") }, "said after the call")
        XCTAssertNil(graph.queueSpeech(piece, count: 1, held: false, resets: 0) {}, "a piece from before is not queued")
        XCTAssertFalse(graph.queueSound(piece, on: \.earconPlayer, options: []))
        XCTAssertEqual(told.values, [], "told during the call, the owner would use up its tries")
        graph.interruptionEnded(shouldResume: true)
        XCTAssertTrue(graph.isRunning, "the call ended: it runs again, on the new engine")
        let lost = await eventually { told.values.count == 2 }
        XCTAssertTrue(lost, "the owner is told and the piece plays: \(told.values)")
        XCTAssertEqual(Set(told.values), ["lost", "played"])
        XCTAssertEqual(told.values.filter { $0 == "lost" }.count, 1)
        graph.stop()
        graph.mediaServicesReset()
        XCTAssertFalse(graph.isRunning)
        XCTAssertNil(graph.queueSpeech(piece, count: 1, held: false, resets: 2) {}, "a player not connected takes no buffer")
    }

    /// Found in review: a waiting repair could run between the look at the engine and the piece of speech being queued, which
    /// was then marked lost, or played on a stopped engine.
    func testARepairCannotRunWhileAPieceOfSpeechIsQueued() async throws {
        let cancellation = Cancellation(on: true), graph = graph(cancellation), told = Events()
        defer { graph.stop() }
        try graph.start()
        graph.speechQueued(1)
        cancellation.lose()
        graph.interruptionBegan()
        graph.interruptionEnded(shouldResume: true)
        XCTAssertEqual(cancellation.turnedOn, 0, "it waits")
        graph.speechQueued = 0                     // the last piece ended, and its repair is just about to run
        graph.whileQueueingForTests = { [weak graph] in
            guard told.values.isEmpty else { return }
            told.add("queueing")
            let trying = DispatchSemaphore(value: 0)
            Thread.detachNewThread { [weak graph] in
                trying.signal()
                graph?.repairWhatWaited()
            }
            trying.wait()
            Thread.sleep(forTimeInterval: 0.2)         // time enough to run, were the lock free
            told.add(cancellation.turnedOn == 0 ? "queued" : "repaired meanwhile")
        }
        let speech = EngineSpeechOutput(graph: graph)
        speech.speak(id: 1, text: "One short sentence.", onStart: { _ in }, onFinish: { _ in told.add("finish") })
        let said = await eventually { told.values.contains("finish") }
        XCTAssertTrue(said)
        XCTAssertEqual(Array(told.values.prefix(2)), ["queueing", "queued"])
        XCTAssertEqual(speech.position?.lost, [])
        let repaired = await eventually { graph.repairs == 1 && graph.isRunning }
        XCTAssertTrue(repaired, "once it was said, the repair runs")
    }

    /// Found in review: a start that had worked failed because the second one, for the repair, did.
    func testARepairThatCannotStartLeavesTheEngineRunning() throws {
        let cancellation = Cancellation(on: false, takes: false), graph = graph(cancellation)
        defer { graph.stop() }
        graph.cancellationForTests = (isOn: { cancellation.isOn }, turnOn: { [weak graph] in
            cancellation.turnOn()
            graph?.failingStarts = 1
        })
        XCTAssertNoThrow(try graph.start())
        XCTAssertTrue(graph.isRunning)
        XCTAssertEqual(graph.repairs, 0)
    }

    /// Guarded: the watch once started its engine again without end, since turning echo cancellation on stopped it.
    func testEchoCancellationThatNeverComesBackIsNotTriedWithoutEnd() async throws {
        let cancellation = Cancellation(on: false, takes: false), graph = graph(cancellation)
        defer { graph.stop() }
        try graph.start()
        XCTAssertEqual(cancellation.turnedOn, 1, "once for a start")
        for restart in 1...5 {
            systemChangesConfiguration(of: graph)
            let ran = await eventually { graph.restarts == restart && graph.isRunning }
            XCTAssertTrue(ran, "the graph must go on without it")
        }
        XCTAssertEqual(cancellation.turnedOn, VoiceAudioGraph.repairLimit)
        XCTAssertEqual(graph.audioState().cancelling, false)
    }

    func testAfterTheSystemStoppedTheEngineNoPlayerSaysItPlaysWhatItLost() async throws {
        let graph = VoiceAudioGraph(silent: true)
        defer { graph.stop() }
        let sounds = GeneratedVoiceSounds(graph: graph, volume: 0.25)
        let handled = Events()
        graph.addRestartHandler { handled.add("restart") }
        sounds.working(true)
        XCTAssertTrue(graph.workingPlayer.isPlaying)
        systemChangesConfiguration(of: graph)
        let back = await eventually { graph.isRunning }
        XCTAssertTrue(back)
        XCTAssertFalse(graph.workingPlayer.isPlaying, "a player that lost its loop still says it plays")
        let ran = await eventually { handled.values == ["restart"] }
        XCTAssertTrue(ran, "the restart handler ran \(handled.values)")
        // `working(true)` takes a silent player as off and queues the loop again (what keepWorkingSound does).
        sounds.working(true)
        XCTAssertTrue(graph.workingPlayer.isPlaying)
    }

    func testStartingBeforeTheConfigurationChangeIsHandledStillQueuesTheWorkingSoundAgain() async throws {
        let graph = VoiceAudioGraph(silent: true)
        defer { graph.stop() }
        let sounds = GeneratedVoiceSounds(graph: graph, volume: 0.25)
        graph.keepWorkingSound(sounds)
        let samples = Samples()
        sounds.working(true)
        graph.workingPlayer.installTap(onBus: 0, bufferSize: 1024, format: nil) { buffer, _ in samples.add(buffer) }
        defer { graph.workingPlayer.removeTap(onBus: 0) }
        // The system stopped the engine; a sentence starts the graph before the notification arrives.
        graph.engine.stop()
        try graph.start()
        XCTAssertTrue(graph.isRunning)
        let flows = try await workingSoundFlows(samples, after: 0.6)
        XCTAssertTrue(flows, "the working sound stayed silent after a start that found the engine stopped")
    }

    func testSpeechGoesOnAcrossAConfigurationChange() async throws {
        let graph = VoiceAudioGraph(silent: true)
        try graph.start()
        defer { graph.stop() }
        let output = EngineSpeechOutput(graph: graph)
        let events = Events()
        let long = "This sentence is long enough to be still playing when the device changes, by a wide margin."
        output.speak(id: 1, text: long, onStart: { events.add("start \($0)") }, onFinish: { events.add("finish \($0)") })
        output.speak(id: 2, text: "And then one more.", onStart: { events.add("start \($0)") },
                     onFinish: { events.add("finish \($0)") })
        let started = await eventually { events.values.contains("start 1") }
        XCTAssertTrue(started)
        try await Task.sleep(for: .milliseconds(400))
        systemChangesConfiguration(of: graph)
        let done = await eventually { events.values.contains("finish 2") }
        XCTAssertTrue(done, "speech stalled after a configuration change: \(events.values)")
        XCTAssertEqual(events.values, ["start 1", "finish 1", "start 2", "finish 2"])
        XCTAssertEqual(graph.restarts, 1)
        // Issue 417 (review): what the stopped engine dropped counted as heard.
        // The second was dropped too when it was already on the player.
        XCTAssertEqual(output.position?.lost.contains(1), true)
    }

    func testAConfigurationChangeAfterTheSessionStoppedLeavesTheGraphStopped() async throws {
        let graph = VoiceAudioGraph(silent: true)
        try graph.start()
        graph.stop()
        NotificationCenter.default.post(name: .AVAudioEngineConfigurationChange, object: graph.engine)
        try await Task.sleep(for: .milliseconds(500))
        XCTAssertFalse(graph.isRunning, "a stopped graph started itself on a configuration change")
        XCTAssertFalse(graph.engine.isRunning)
        XCTAssertEqual(graph.restarts, 0)
    }

    func testAnotherEnginesConfigurationChangeIsNotThisGraphs() async throws {
        let graph = VoiceAudioGraph(silent: true)
        let other = VoiceAudioGraph(silent: true)
        try graph.start()
        try other.start()
        defer {
            graph.stop()
            other.stop()
        }
        systemChangesConfiguration(of: other)
        let otherBack = await eventually { other.isRunning }
        XCTAssertTrue(otherBack)
        XCTAssertEqual(graph.restarts, 0)
        XCTAssertEqual(other.restarts, 1)
    }

    func testAnInterruptionPausesTheGraphAndItsEndWithResumeRunsItAgain() async throws {
        let graph = VoiceAudioGraph(silent: true)
        defer { graph.stop() }
        let sounds = GeneratedVoiceSounds(graph: graph, volume: 0.25)
        let samples = Samples()
        sounds.working(true)
        graph.workingPlayer.installTap(onBus: 0, bufferSize: 1024, format: nil) { buffer, _ in samples.add(buffer) }
        defer { graph.workingPlayer.removeTap(onBus: 0) }

        graph.interruptionBegan()
        XCTAssertTrue(graph.isInterrupted)
        XCTAssertFalse(graph.isRunning, "an interrupted graph still counts as running")
        // A configuration change during the interruption must not start the engine under the call.
        NotificationCenter.default.post(name: .AVAudioEngineConfigurationChange, object: graph.engine)
        try await Task.sleep(for: .milliseconds(400))
        XCTAssertFalse(graph.engine.isRunning, "the engine ran during the interruption")
        XCTAssertEqual(graph.restarts, 0)

        graph.interruptionEnded(shouldResume: true)
        XCTAssertFalse(graph.isInterrupted)
        XCTAssertTrue(graph.isRunning, "the graph did not resume when the system said it may")
        XCTAssertEqual(graph.restarts, 1)
        let flows = try await workingSoundFlows(samples, after: 0.5)
        XCTAssertTrue(flows, "the working sound did not come back after the interruption")
    }

    func testMicrophoneLossIsReportedWhenInterruptionCannotResume() throws {
        let graph = VoiceAudioGraph(silent: true)
        let events = Events()
        graph.onMicrophoneLost = { events.add("lost") }
        try graph.start()
        defer { graph.stop() }
        graph.interruptionBegan()
        graph.interruptionEnded(shouldResume: true)
        XCTAssertEqual(events.values, [])
        graph.interruptionBegan()
        graph.interruptionEnded(shouldResume: false)
        XCTAssertEqual(events.values, ["lost"])
        try graph.start()
        graph.failingStarts = 3
        graph.configurationChanged()
        XCTAssertEqual(events.values, ["lost", "lost"])
    }

    func testAnInterruptionEndedWithoutResumeStaysPausedUntilTheNextStart() throws {
        let graph = VoiceAudioGraph(silent: true)
        try graph.start()
        defer { graph.stop() }
        graph.interruptionBegan()
        graph.interruptionEnded(shouldResume: false)
        XCTAssertTrue(graph.isInterrupted, "the graph resumed though the system said not to")
        XCTAssertFalse(graph.isRunning)
        XCTAssertEqual(graph.restarts, 0)
        // The next sentence or sound starts the graph (each calls `start()`).
        try graph.start()
        XCTAssertTrue(graph.isRunning)
        XCTAssertFalse(graph.isInterrupted)
    }

    func testAnInterruptionOfAStoppedGraphChangesNothing() {
        let graph = VoiceAudioGraph(silent: true)
        graph.interruptionBegan()
        XCTAssertFalse(graph.isInterrupted)
        graph.interruptionEnded(shouldResume: true)
        XCTAssertFalse(graph.isRunning, "an interruption's end started a graph nobody started")
        XCTAssertEqual(graph.restarts, 0)
    }

    func testARouteChangeOfADeviceRestartsTheGraphAndOneOfOurOwnDoesNot() throws {
        let graph = VoiceAudioGraph(silent: true)
        try graph.start()
        defer { graph.stop() }
        graph.routeChanged(deviceChanged: true)
        XCTAssertTrue(graph.isRunning)
        XCTAssertEqual(graph.restarts, 1)
        // A route change of our own (the category set at start) with the engine running: left alone.
        graph.routeChanged(deviceChanged: false)
        XCTAssertEqual(graph.restarts, 1)
        // The same with the engine left stopped by it: run again.
        graph.engine.stop()
        graph.routeChanged(deviceChanged: false)
        XCTAssertTrue(graph.isRunning, "a route change that stopped the engine left it stopped")
        XCTAssertEqual(graph.restarts, 2)
        // During an interruption a route change waits for its end.
        graph.interruptionBegan()
        graph.routeChanged(deviceChanged: true)
        XCTAssertFalse(graph.isRunning)
        XCTAssertEqual(graph.restarts, 2)
    }

    func testASilentGraphRefusesAMicrophoneTap() {
        let graph = VoiceAudioGraph(silent: true)
        XCTAssertThrowsError(try graph.installMicrophoneTap { _ in }) { error in
            XCTAssertEqual(error as? VoiceAudioError, .silentGraphHasNoMicrophone)
        }
        graph.removeMicrophoneTap()  // nothing installed: no effect, no trap
    }
}
