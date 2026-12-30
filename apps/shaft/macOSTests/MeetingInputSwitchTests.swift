import CoreAudio
import Synchronization
import XCTest

/// Synthetic microphones that come and go: no real device is opened, changed or recorded.
private final class FakeAudio: MeetingAudioSystem, @unchecked Sendable {
    private let lock = NSLock()
    private var known: MeetingInputs
    private var receivers: [UInt32: (queue: DispatchQueue, receive: Receive)] = [:]
    private(set) var closed: Set<UInt32> = []
    /// Microphones that refuse to open, and those that open and refuse to start, by UID.
    var broken: Set<String> = []
    var stuck: Set<String> = []
    var rate = 48_000.0
    /// Microphones that cannot be opened twice at once.
    var exclusive: Set<String> = []
    private var opened: [UInt32: String] = [:]

    init(_ inputs: MeetingInputs) { known = inputs }

    func set(_ change: (inout MeetingInputs) -> Void) { lock.withLock { change(&known) } }
    func inputs() -> MeetingInputs { lock.withLock { known } }

    func open(_ microphone: MeetingMicrophone, online: Bool, generation: UInt32) throws -> MeetingSource {
        guard let device = inputs().device(microphone.uid), !broken.contains(microphone.uid),
              !exclusive.contains(microphone.uid) || !lock.withLock({ opened.contains { $1 == microphone.uid && !closed.contains($0) } }) else {
            throw NSError(domain: "fake", code: Int(kAudioHardwareBadObjectError))
        }
        let source = MeetingSource(microphone: microphone, device: device, generation: generation, rate: rate,
                                   bufferChannels: online ? [1, 1] : [1], micBuffers: 1)
        lock.withLock { opened[generation] = microphone.uid }
        return source
    }

    func start(_ source: MeetingSource, on queue: DispatchQueue, _ receive: @escaping Receive) throws {
        if stuck.contains(source.microphone.uid) { throw NSError(domain: "fake", code: Int(kAudioHardwareNotRunningError)) }
        lock.withLock { receivers[source.generation] = (queue, receive) }
    }

    func close(_ source: MeetingSource) {
        lock.withLock { _ = closed.insert(source.generation) }
    }

    /// What each input runs at now, by generation; the rate it was opened at when not here.
    var ratesNow: [UInt32: Double] {
        get { lock.withLock { rates } }
        set { lock.withLock { rates = newValue } }
    }
    private var rates: [UInt32: Double] = [:]
    func rate(_ source: MeetingSource) -> Double? { ratesNow[source.generation] }

    /// One callback of `frames` frames at a constant level from `source`, first heard at `host`, also after it was closed (Core Audio can).
    func send(_ source: MeetingSource, mic: Float, system: Float, frames: Int, host: UInt64) {
        guard let (queue, receive) = lock.withLock({ receivers[source.generation] }) else { return XCTFail("never started") }
        queue.sync {
            var channels = [[Float](repeating: mic, count: frames), [Float](repeating: system, count: frames)]
            if source.bufferChannels.count == 1 { channels.removeLast() }
            let list = AudioBufferList.allocate(maximumBuffers: channels.count)
            defer { free(list.unsafeMutablePointer) }
            var storage: [UnsafeMutablePointer<Float>] = []
            defer { storage.forEach { $0.deallocate() } }
            for (i, samples) in channels.enumerated() {
                let data = UnsafeMutablePointer<Float>.allocate(capacity: frames)
                data.initialize(from: samples, count: frames)
                storage.append(data)
                list[i] = AudioBuffer(mNumberChannels: 1, mDataByteSize: UInt32(frames * 4), mData: data)
            }
            var time = AudioTimeStamp()
            time.mHostTime = host
            time.mFlags = .hostTimeValid
            receive(list.unsafePointer, &time)
        }
    }
}

/// What the capture reported, from its own queue.
private final class Reports: Sendable {
    let changes = Mutex<[MeetingInputChange]>([])
    let warnings = Mutex<[String: String]>([:])
}

/// Changing the microphone of a recording under way. A microphone that disconnected was tried again
/// until Stop: the rest of the meeting was not recorded, and `problems` was empty.
final class MeetingInputSwitchTests: XCTestCase {
    private let airPods = MeetingMicrophone(uid: "airpods", name: "AirPods")
    private let builtIn = MeetingMicrophone(uid: "BuiltInMicrophoneDevice", name: "MacBook Pro Microphone")
    private let usb = MeetingMicrophone(uid: "usb", name: "USB Microphone")
    private var audio: FakeAudio!
    private var capture: MeetingCapture!
    private var made: [(MeetingCapture, URL)] = []
    /// When the next callback's audio is heard: one follows the other exactly, however slow the machine is.
    private var clock = mach_absolute_time()
    private let reports = Reports()
    private var changes: [MeetingInputChange] { reports.changes.withLock { $0 } }
    private var warnings: [String: String] { reports.warnings.withLock { $0 } }

    override func tearDown() {
        for (capture, path) in made {
            _ = capture.stop()
            for file in [path, path.deletingPathExtension().appendingPathExtension("json")] { try? FileManager.default.removeItem(at: file) }
        }
    }

    private func record(chosen: String? = nil, online: Bool = true, stuck: Set<String> = []) throws {
        audio = FakeAudio(MeetingInputs(microphones: [airPods, builtIn, usb], devices: ["airpods": 10, builtIn.uid: 20, "usb": 30],
                                        defaultUID: "airpods", builtInUID: builtIn.uid))
        audio.stuck = stuck
        let path = FileManager.default.temporaryDirectory.appending(path: "switch-\(UUID().uuidString).caf")
        capture = MeetingCapture(online: online, url: path, stallSeconds: 20, inputUID: chosen, system: audio)
        capture.onInput = { [reports] change in reports.changes.withLock { $0.append(change) } }
        capture.onWarning = { [reports] cause, message in reports.warnings.withLock { $0[cause] = message } }
        clock = mach_absolute_time()
        try capture.start()
        made.append((capture, path))
    }

    /// A callback that follows the last one at once: no gap, no stalled input. `early` frames of it were heard before.
    private func hear(_ source: MeetingSource, mic: Float, system: Float = 0, frames: Int = 480, early: Int = 0) {
        capture.lastCallback.store(mach_absolute_time(), ordering: .relaxed)
        capture.lastAudioWall.store(mach_continuous_time(), ordering: .relaxed)
        func ticks(_ frames: Int) -> UInt64 { AudioConvertNanosToHostTime(UInt64(Double(frames) / 48_000 * 1e9)) }
        let start = clock - ticks(early)
        audio.send(source, mic: mic, system: system, frames: frames, host: start)
        clock = start + ticks(frames)
    }

    private func onControl<T>(_ body: () -> T) -> T { capture.control.sync(execute: body) }
    private var frames: Int { capture.framesQueued.load(ordering: .relaxed) }
    private var live: MeetingSource { onControl { capture.live! } }
    private var pending: MeetingSource? { onControl { capture.pending?.source } }

    private func airPodsLeave() {
        audio.set {
            $0.microphones.removeAll { $0.uid == "airpods" }
            $0.devices["airpods"] = nil
            $0.defaultUID = "BuiltInMicrophoneDevice"
        }
    }

    func testAMicrophoneThatLeavesIsReplacedByTheDefaultAtTheFirstRebuild() throws {
        try record()
        let first = live
        hear(first, mic: 0.1, system: 0.1)
        airPodsLeave()
        onControl { capture.rebuild(reason: "tap-silent 20 s while mic heard 11 s") }
        XCTAssertEqual(live.microphone, builtIn, "the recording kept asking for a microphone that is gone")
        let before = frames
        hear(live, mic: 0.1, system: 0.1)
        XCTAssertEqual(frames - before, 480, "nothing is recorded from the new microphone")
        XCTAssertEqual(changes.last?.cause, .disconnected("AirPods"))
        let sidecar = capture.stop()
        XCTAssertEqual(sidecar["input_device"] as? String, builtIn.name)
        XCTAssertEqual((sidecar["inputs"] as? [[String: Any]])?.compactMap { $0["device"] as? String }, ["AirPods", builtIn.name])
        XCTAssertEqual(sidecar["problems"] as? [String], [])
    }

    func testADeviceChangeMovesTheRecordingWithoutWaitingForTheWatchdog() throws {
        try record()
        let first = live
        hear(first, mic: 0.1)
        airPodsLeave()
        capture.devicesChanged()
        let deadline = Date().addingTimeInterval(30)
        while pending?.microphone != builtIn, live.microphone != builtIn, Date() < deadline {
            capture.lastCallback.store(mach_absolute_time(), ordering: .relaxed)     // the watchdog has nothing to do
            usleep(20_000)
        }
        XCTAssertEqual(pending?.microphone, builtIn)
    }

    func testChoosingAnotherMicrophoneLosesNoAudio() throws {
        try record()
        let first = live
        hear(first, mic: 0.1, system: 0.1)
        capture.choose("usb")
        let next = try XCTUnwrap(pending)
        XCTAssertEqual(next.microphone, usb)
        let before = frames
        hear(next, mic: 0, system: 0.1)               // a Bluetooth microphone's first moments: zeros
        XCTAssertEqual(frames, before, "the new input was recorded before it heard anything")
        clock = mach_absolute_time()
        hear(first, mic: 0.1, system: 0.1)
        let old = frames
        XCTAssertGreaterThanOrEqual(old - before, 480, "the old microphone stopped being recorded too early")
        hear(next, mic: 0.1, system: 0.1, early: 240)       // half of it is in the file already
        XCTAssertEqual(frames - old, 240, accuracy: 1, "the moment both heard was recorded twice, or lost")
        let after = frames
        hear(first, mic: 0.1, system: 0.1)                  // both still running: only one is recorded
        XCTAssertEqual(frames, after, "both microphones were recorded")
        onControl { capture.settleSwitch() }
        XCTAssertEqual(live.microphone, usb)
        XCTAssertTrue(audio.closed.contains(first.generation))
        XCTAssertEqual(changes.last, MeetingInputChange(microphone: usb, chosenUID: "usb", cause: .chosen))
        let sidecar = capture.stop()
        XCTAssertEqual(sidecar["problems"] as? [String], [])
        XCTAssertTrue((sidecar["gaps"] as? [[String: Any]] ?? []).contains { $0["reason"] as? String == "Microphone changed to USB Microphone" })
    }

    func testAChoiceThatWillNotOpenLeavesTheRecordingWhereItWas() throws {
        try record()
        audio.broken = ["usb"]
        capture.choose("usb")
        XCTAssertNil(pending)
        XCTAssertEqual(live.microphone, airPods)
        XCTAssertNotNil(warnings["switch"])
        XCTAssertFalse(changes.isEmpty)
        XCTAssertNil(changes.last?.chosenUID, "the menu still shows the refused choice")
        let before = frames
        hear(live, mic: 0.1)
        XCTAssertEqual(frames - before, 480)
    }

    func testASecondChoiceReplacesOneStillComingUp() throws {
        try record()
        capture.choose("usb")
        let abandoned = try XCTUnwrap(pending)
        capture.choose(builtIn.uid)
        XCTAssertEqual(pending?.microphone, builtIn)
        XCTAssertTrue(audio.closed.contains(abandoned.generation))
        let before = frames
        hear(abandoned, mic: 0.1, system: 0.1)
        XCTAssertEqual(frames, before, "an abandoned microphone was recorded")
    }

    func testTheDefaultIsFollowedOnlyWhenNoMicrophoneWasChosen() throws {
        try record(chosen: "usb")
        audio.set { $0.defaultUID = "BuiltInMicrophoneDevice" }
        onControl { capture.reconsider(cause: nil) }
        XCTAssertNil(pending, "a chosen microphone was left for the new default")
        _ = capture.stop()
        try record()
        audio.set { $0.defaultUID = "BuiltInMicrophoneDevice" }
        onControl { capture.reconsider(cause: nil) }
        XCTAssertEqual(pending?.microphone, builtIn)
    }

    /// AirPods that leave and come back have the same UID and another device id: the open one is dead.
    func testTheSameMicrophoneUnderANewDeviceIsOpenedAgain() throws {
        try record()
        audio.set { $0.devices["airpods"] = 11 }
        onControl { capture.reconsider(cause: nil) }
        XCTAssertEqual(pending?.device, 11)
    }

    func testAMicrophoneThatStartsButNeverSendsIsPassedOver() throws {
        try record()
        onControl { capture.rebuild(reason: "no-callbacks 2 s") }
        XCTAssertEqual(live.microphone, airPods, "a slow Bluetooth start was given up at once")
        onControl { capture.rebuild(reason: "no-callbacks 4 s") }
        XCTAssertEqual(live.microphone, builtIn)
        XCTAssertEqual(changes.last?.cause, .stoppedSending("AirPods"))
    }

    func testNoMicrophoneAtAllIsSaidAndTheNextOneIsUsed() throws {
        try record()
        hear(live, mic: 0.1)
        audio.set { $0 = MeetingInputs(microphones: [], devices: [:], defaultUID: nil, builtInUID: nil) }
        onControl { capture.rebuild(reason: "no-callbacks 2 s") }
        XCTAssertNotNil(warnings["device"])
        audio.set { [usb] in $0 = MeetingInputs(microphones: [usb], devices: ["usb": 31], defaultUID: "usb", builtInUID: nil) }
        onControl { capture.rebuild(reason: "no-callbacks 4 s") }
        XCTAssertEqual(live.microphone, usb)
        hear(live, mic: 0.1)
        onControl { capture.tick() }
        XCTAssertNil(warnings["device"], "the pause was still said after the recording went on")
    }

    func testTimeWithNoMicrophoneIsAProblemOfTheRecording() throws {
        try record()
        hear(live, mic: 0.1)
        capture.lastAudio.store(mach_absolute_time() - AudioConvertNanosToHostTime(8 * 1_000_000_000), ordering: .relaxed)
        capture.lastAudioWall.store(mach_continuous_time() - AudioConvertNanosToHostTime(8 * 1_000_000_000), ordering: .relaxed)
        let problems = capture.stop()["problems"] as? [String] ?? []
        XCTAssertTrue(problems.contains { $0.contains("s of the meeting were not recorded") }, "\(problems)")
    }

    /// Not speaking is not silence: a room, or AirPods' own noise, is far above −90 dBFS.
    func testOnlyDigitalSilenceCountsAsASilentMicrophone() throws {
        try record()
        for _ in 0..<(31 * 10) { hear(live, mic: 0.0002, frames: 4_800) }      // −74 dBFS for 31 s
        onControl { capture.tick() }
        XCTAssertNil(warnings["mic"], "a quiet room was called a silent microphone")
        for _ in 0..<(31 * 10) { hear(live, mic: 0, frames: 4_800) }
        onControl { capture.tick() }
        XCTAssertNotNil(warnings["mic"])
        hear(live, mic: 0.0002)
        onControl { capture.tick() }
        XCTAssertNil(warnings["mic"])
    }

    // MARK: review 2026-12-30

    /// The only microphone starts each time and sends nothing: every start used to clear the warning.
    func testAMicrophoneThatOnlyStartsIsSaidToRecordNothing() throws {
        try record()
        audio.set { [airPods] in $0 = MeetingInputs(microphones: [airPods], devices: ["airpods": 10], defaultUID: "airpods", builtInUID: nil) }
        capture.lastAudio.store(mach_absolute_time() - AudioConvertNanosToHostTime(11 * 1_000_000_000), ordering: .relaxed)
        capture.lastCallback.store(mach_absolute_time(), ordering: .relaxed)
        onControl { capture.tick() }
        XCTAssertNotNil(warnings["device"])
        for _ in 0..<3 { onControl { capture.rebuild(reason: "no-callbacks 4 s") } }
        XCTAssertNotNil(warnings["device"], "a start with no audio was taken for a recording")
        hear(live, mic: 0.1)
        onControl { capture.tick() }
        XCTAssertNil(warnings["device"])
    }

    func testAMicrophoneBackAfterAFailedRestartRecordsAtOnce() throws {
        try record()
        audio.broken = ["airpods", builtIn.uid]
        onControl { capture.rebuild(reason: "no-callbacks 2 s") }
        audio.broken = []
        capture.choose(nil)
        let before = frames
        hear(live, mic: 0.1)
        XCTAssertGreaterThanOrEqual(frames - before, 480, "the closed input was taken for a running one")
    }

    func testAWorkingMicrophoneIsNotLeftForASilentOne() throws {
        try record()
        let first = live
        hear(first, mic: 0.1, system: 0.1)
        capture.choose("usb")
        let next = try XCTUnwrap(pending)
        hear(next, mic: 0, system: 0)
        Thread.sleep(forTimeInterval: MeetingCapture.settleSeconds + 0.1)
        hear(first, mic: 0.1, system: 0.1)
        hear(first, mic: 0, system: 0)                      // one empty buffer in a pause
        let before = frames
        hear(next, mic: 0, system: 0)
        XCTAssertEqual(frames, before)
        XCTAssertEqual(live.microphone, airPods)
    }

    /// Another device's time stamps can be far off: nothing is trimmed, and the callbacks still count as arriving.
    func testTimeStampsFarApartAreNotTakenForAnOverlap() throws {
        try record()
        hear(live, mic: 0.1, system: 0.1)
        capture.choose("usb")
        let next = try XCTUnwrap(pending)
        let before = frames
        hear(next, mic: 0.1, system: 0.1, early: 480 * 70)
        XCTAssertEqual(frames - before, 480)
    }

    func testARateChangeIsFollowedAlsoWhileAnotherMicrophoneComesUp() throws {
        try record()
        capture.choose("usb")
        XCTAssertNotNil(pending)
        audio.ratesNow[live.generation] = 24_000
        capture.lastAudio.store(mach_absolute_time(), ordering: .relaxed)
        onControl { capture.tick() }
        XCTAssertEqual(capture.sampleRate, 24_000)
        let before = frames
        hear(live, mic: 0.1)
        XCTAssertEqual(frames - before, 960, accuracy: 3)
    }

    /// AirPods can enter call mode while they come up: their first audio is written at the rate they run at then.
    func testTheInputComingUpIsRecordedAtTheRateItRunsAtNow() throws {
        try record()
        hear(live, mic: 0.1, system: 0.1)
        capture.choose("usb")
        let next = try XCTUnwrap(pending)
        audio.ratesNow[next.generation] = 24_000
        onControl { capture.followPendingRate() }
        let before = frames
        hear(next, mic: 0.1, system: 0.1)
        XCTAssertEqual(frames - before, 960, accuracy: 3)
    }

    /// Review 2026-12-30: after a change of speakers a second tap was refused, and with nobody speaking here the others
    /// were never heard again. The microphone in use is kept at first, then stopped for a moment.
    func testARefusedRestartBesideItselfIsTriedAgainThenDoneByStopping() throws {
        try record()
        let first = live
        hear(first, mic: 0.1, system: 0.1)
        audio.exclusive = ["airpods"]
        capture.devicesChanged(output: true)
        for _ in 0..<31 { hear(first, mic: 0.0002, frames: 4_800) }
        onControl { capture.tick() }
        XCTAssertFalse(audio.closed.contains(first.generation), "a working input was closed at the first refusal")
        for _ in 0..<31 { hear(first, mic: 0.0002, frames: 4_800) }
        onControl { capture.tick() }
        XCTAssertTrue(audio.closed.contains(first.generation), "the silent tap was kept for good")
        XCTAssertEqual(live.microphone, airPods)
        XCTAssertNotEqual(live.generation, first.generation)
    }

    /// Review 2026-12-30: "the recording goes on", said of a choice refused before, stayed beside "nothing is being recorded".
    func testAPauseTakesBackWhatARefusalSaid() throws {
        try record()
        hear(live, mic: 0.1, system: 0.1)
        audio.broken = ["usb"]
        capture.choose("usb")
        onControl {}
        XCTAssertTrue(warnings["switch"]?.contains("goes on") == true)
        onControl {
            capture.lastCallback.store(mach_absolute_time(), ordering: .relaxed)
            capture.lastAudio.store(mach_absolute_time() - AudioConvertNanosToHostTime(11 * 1_000_000_000), ordering: .relaxed)
            capture.tick()
        }
        XCTAssertNotNil(warnings["device"])
        XCTAssertNil(warnings["switch"])
    }

    /// Review 2026-12-30: with nothing able to start, choosing a microphone got no answer.
    func testAChoiceThatFailsWhilePausedIsAnswered() throws {
        try record()
        audio.broken = ["airpods", "usb", builtIn.uid]
        onControl { capture.rebuild(reason: "no-callbacks 2 s") }
        XCTAssertNotNil(warnings["device"])
        XCTAssertNil(warnings["switch"])
        capture.choose("usb")
        onControl {}
        XCTAssertTrue(warnings["switch"]?.contains("USB Microphone") == true)
        audio.broken = ["airpods"]
        onControl { capture.rebuild(reason: "no-callbacks 2 s") }
        XCTAssertEqual(live.microphone, usb, "the choice was forgotten")
        XCTAssertNil(warnings["switch"])
    }

    func testAChoiceStillRefusedWhenAnotherStartsIsSaidAndNotGoneBackTo() throws {
        try record()
        audio.broken = ["airpods", "usb", builtIn.uid]
        onControl { capture.rebuild(reason: "no-callbacks 2 s") }
        capture.choose("usb")
        onControl { capture.tick() }
        XCTAssertNotNil(warnings["device"], "the closed input's last audio passed for a recording")
        audio.broken = ["usb"]
        onControl { capture.rebuild(reason: "no-callbacks 2 s") }
        XCTAssertEqual(live.microphone, airPods)
        XCTAssertTrue(warnings["switch"]?.contains("USB Microphone") == true)
        XCTAssertEqual(changes.last?.chosenUID, .some(nil))
        hear(live, mic: 0.1)
        onControl { capture.tick() }
        XCTAssertNil(warnings["device"])
        XCTAssertTrue(warnings["switch"]?.contains("goes on from \"AirPods\"") == true, "who records now is not said")
    }

    /// Review 2026-12-30: retries while paused counted against the closed input, and it stayed excluded once it worked again.
    func testAMicrophoneThatWorksAgainIsUsedHoweverLongThePause() throws {
        try record(chosen: "usb")
        audio.broken = ["airpods", "usb", builtIn.uid]
        for _ in 0..<4 { onControl { capture.rebuild(reason: "no-callbacks 2 s") } }
        audio.broken = ["airpods", builtIn.uid]
        onControl { capture.rebuild(reason: "no-callbacks 2 s") }
        hear(live, mic: 0.1)
        XCTAssertEqual(live.microphone, usb)
        XCTAssertTrue(onControl { capture.running })
    }

    func testAMissingChoiceThatComesBackAndLeavesAgainIsAnswered() throws {
        try record(chosen: "gone")
        hear(live, mic: 0.1, system: 0.1)
        let desk = MeetingMicrophone(uid: "gone", name: "Desk Microphone")
        audio.set {
            $0.microphones.append(desk)
            $0.devices["gone"] = 40
        }
        capture.choose("gone", name: desk.name)
        XCTAssertEqual(pending?.microphone, desk)
        leave("gone")
        capture.lastCallback.store(mach_absolute_time(), ordering: .relaxed)
        onControl { capture.reconsider(cause: nil) }
        XCTAssertEqual(live.microphone, airPods)
        XCTAssertTrue(warnings["switch"]?.contains("Desk Microphone") == true)
        XCTAssertEqual(changes.last?.chosenUID, "gone")
    }

    func testChoosingSystemDefaultWhilePausedIsAnswered() throws {
        try record(chosen: "usb")
        audio.broken = ["airpods", "usb", builtIn.uid]
        onControl { capture.rebuild(reason: "no-callbacks 2 s") }
        capture.choose(nil)
        onControl {}
        XCTAssertTrue(warnings["switch"]?.contains("the microphone you chose") == true)
    }

    private func leave(_ uid: String) {
        audio.set {
            $0.microphones.removeAll { $0.uid == uid }
            $0.devices[uid] = nil
        }
    }

    /// Review 2026-12-30: choosing a microphone that had just disconnected moved the recording to the default, unsaid.
    func testChoosingAMissingMicrophoneKeepsTheOneInUse() throws {
        try record(chosen: "usb")
        let first = live
        hear(first, mic: 0.1, system: 0.1)
        capture.choose("gone", name: "Desk Microphone")
        XCTAssertNil(pending)
        XCTAssertEqual(live.generation, first.generation)
        XCTAssertFalse(audio.closed.contains(first.generation))
        XCTAssertTrue(warnings["switch"]?.contains("Desk Microphone") == true)
        XCTAssertTrue(warnings["switch"]?.contains("goes on from \"USB Microphone\"") == true)
        XCTAssertEqual(changes.last?.chosenUID, "usb", "the menu does not show the one in use")
        XCTAssertEqual(changes.last?.cause, .refreshed)
    }

    func testAChoiceThatLeavesWhileItComesUpKeepsTheOneInUse() throws {
        try record(chosen: "usb")
        let first = live
        hear(first, mic: 0.1, system: 0.1)
        capture.choose(builtIn.uid, name: builtIn.name)
        let next = try XCTUnwrap(pending)
        leave(builtIn.uid)
        capture.lastCallback.store(mach_absolute_time(), ordering: .relaxed)
        onControl { capture.reconsider(cause: nil) }
        XCTAssertNil(pending)
        XCTAssertTrue(audio.closed.contains(next.generation))
        XCTAssertEqual(live.generation, first.generation)
        XCTAssertTrue(warnings["switch"]?.contains(builtIn.name) == true)
        XCTAssertEqual(changes.last?.chosenUID, "usb")
    }

    func testChoosingAMissingMicrophoneWhenTheOneInUseIsGoneTooNamesTheOneRecording() throws {
        try record(chosen: "usb")
        hear(live, mic: 0.1, system: 0.1)
        leave("usb")
        capture.choose("gone", name: "Desk Microphone")
        XCTAssertEqual(live.microphone, airPods)
        XCTAssertTrue(warnings["switch"]?.contains("Desk Microphone") == true)
        XCTAssertTrue(warnings["switch"]?.contains("goes on from \"AirPods\"") == true)
        XCTAssertTrue(changes.contains { $0.cause == .disconnected("USB Microphone") })
    }

    func testChoosingAMissingMicrophoneWhenNoneCanStartDoesNotSayItGoesOn() throws {
        try record(chosen: "usb")
        audio.broken = ["airpods", "usb", builtIn.uid]
        onControl { capture.rebuild(reason: "no-callbacks 2 s") }
        capture.choose("gone", name: "Desk Microphone")
        onControl {}
        XCTAssertNotNil(warnings["device"])
        XCTAssertTrue(warnings["switch"]?.contains("Desk Microphone") == true)
        XCTAssertFalse(warnings["switch"]?.contains("goes on") == true)
    }

    /// The "(not connected)" entry: the choice stands for when it comes back, and is answered now.
    func testChoosingAgainTheMissingChoiceIsAnswered() throws {
        try record(chosen: "gone")
        let first = live
        hear(first, mic: 0.1, system: 0.1)
        capture.choose("gone", name: "Desk Microphone")
        XCTAssertNil(pending)
        XCTAssertEqual(live.generation, first.generation)
        XCTAssertTrue(warnings["switch"]?.contains("Desk Microphone") == true)
        XCTAssertEqual(changes.last?.chosenUID, "gone")
    }

    func testFramesLeftToTrimDoNotOutliveTheirInput() throws {
        try record()
        hear(live, mic: 0.1, system: 0.1)
        capture.choose("usb")
        let before = frames
        hear(try XCTUnwrap(pending), mic: 0.1, system: 0.1, early: 4_800)
        XCTAssertEqual(frames, before, "heard already")
        onControl {
            capture.settleSwitch()
            capture.rebuild(reason: "no-callbacks 2 s")
        }
        hear(live, mic: 0.1, system: 0.1)
        XCTAssertEqual(frames - before, 480)
    }

    /// The default changed while System Default was coming up: that choice still holds when a later one is refused.
    func testAChoiceThatEndsOnAnotherDefaultIsTheOneGoneBackTo() throws {
        try record(chosen: "airpods")
        hear(live, mic: 0.1, system: 0.1)
        audio.set { $0.defaultUID = "BuiltInMicrophoneDevice" }
        capture.choose(nil)
        XCTAssertEqual(pending?.microphone, builtIn)
        audio.set { $0.defaultUID = "usb" }
        onControl { capture.reconsider(cause: nil) }
        hear(try XCTUnwrap(pending), mic: 0.1, system: 0.1)
        onControl { capture.settleSwitch() }
        XCTAssertEqual(live.microphone, usb)
        audio.broken = [builtIn.uid]
        capture.choose(builtIn.uid)
        XCTAssertEqual(live.microphone, usb)
        XCTAssertNil(pending, "went back to the microphone chosen before System Default")
        XCTAssertEqual(changes.last?.chosenUID, .some(nil))
    }

    func testARebuildDropsTheInputStillComingUp() throws {
        try record()
        capture.choose("usb")
        let next = try XCTUnwrap(pending)
        onControl { capture.rebuild(reason: "no-callbacks 2 s") }
        XCTAssertNil(pending)
        XCTAssertTrue(audio.closed.contains(next.generation))
        XCTAssertEqual(live.microphone, usb)
    }

    func testAChoiceMadeRightAfterATakeoverGoesBackToThatOneWhenRefused() throws {
        try record()
        hear(live, mic: 0.1, system: 0.1)
        capture.choose("usb")
        hear(try XCTUnwrap(pending), mic: 0.1, system: 0.1)         // taken over, not settled yet
        audio.broken = [builtIn.uid]
        capture.choose(builtIn.uid)
        XCTAssertEqual(live.microphone, usb)
        XCTAssertEqual(changes.last?.chosenUID, "usb")
    }

    func testARefusedSecondChoiceGoesBackToTheOneInUse() throws {
        try record(chosen: "airpods")
        capture.choose("usb")
        XCTAssertEqual(pending?.microphone, usb)
        audio.broken = [builtIn.uid]
        capture.choose(builtIn.uid)
        XCTAssertNil(pending, "the choice before the refused one came back")
        XCTAssertEqual(changes.last?.chosenUID, "airpods")
    }

    func testAStopRightAfterATakeoverNamesTheNewMicrophone() throws {
        try record()
        hear(live, mic: 0.1, system: 0.1)
        capture.choose("usb")
        let next = try XCTUnwrap(pending)
        let at = Double(frames) / 48_000
        hear(next, mic: 0.1, system: 0.1)
        let sidecar = capture.stop()
        XCTAssertEqual(sidecar["input_device"] as? String, usb.name)
        let used = try XCTUnwrap((sidecar["inputs"] as? [[String: Any]])?.last)
        XCTAssertEqual(used["at"] as? Double ?? -1, at, accuracy: 0.0001)
    }

    func testAMicrophoneThatWillNotStartLeavesItsPlaceAtTheStart() throws {
        try record(chosen: "usb", stuck: ["usb"])
        XCTAssertEqual(live.microphone, airPods)
    }

    func testCandidatesAreTheChoiceThenTheDefaultThenTheMacsOwn() {
        let inputs = MeetingInputs(microphones: [airPods, builtIn, usb], devices: ["airpods": 1, builtIn.uid: 2, "usb": 3],
                                   defaultUID: "airpods", builtInUID: builtIn.uid)
        XCTAssertEqual(inputs.candidates(chosen: "usb"), [usb, airPods, builtIn])
        XCTAssertEqual(inputs.candidates(chosen: "gone"), [airPods, builtIn])
        XCTAssertEqual(inputs.candidates(chosen: nil), [airPods, builtIn])
    }
}
