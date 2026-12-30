import AVFoundation
import Foundation
import Testing
import SHAFTKit

@MainActor
struct IOSMeetingRecorderTests {
    private final class Audio: IOSMeetingAudio {
        static let builtIn = MeetingInput(id: "built-in", name: "Example microphone")
        static let usb = MeetingInput(id: "usb", name: "USB microphone")
        var onEvent: ((IOSMeetingAudioEvent) -> Void)?
        var inputs = [Audio.builtIn]
        var currentInput: MeetingInput? = Audio.builtIn
        var selections: [String] = []
        /// iOS takes a choice as a wish.
        var grants = true
        var starts = 0
        var stops = 0
        var canResume = true
        var resumeAttempts = 0
        var currentTime: TimeInterval = 0
        var level: Float = 0
        var decibels: Float = -40
        private var file: URL?
        private var paused = false

        func requestPermission() async -> Bool { true }

        func start(at url: URL) throws -> String {
            try Data("before".utf8).write(to: url)
            file = url
            starts += 1
            return currentInput?.name ?? "Microphone"
        }

        func select(_ id: String) throws {
            selections.append(id)
            guard let input = inputs.first(where: { $0.id == id }) else { throw CocoaError(.fileNoSuchFile) }
            if grants { currentInput = input }
        }

        func writePlayableAudio() throws {
            let file = try #require(self.file)
            let format = try #require(AVAudioFormat(standardFormatWithSampleRate: 24_000, channels: 1))
            let audio = try AVAudioFile(forWriting: file, settings: format.settings)
            let buffer = try #require(AVAudioPCMBuffer(pcmFormat: audio.processingFormat, frameCapacity: 24_000))
            buffer.frameLength = 24_000
            buffer.floatChannelData?[0].update(repeating: 0, count: 24_000)
            try audio.write(from: buffer)
        }

        func pause() { paused = true }

        func resume() throws -> Bool {
            resumeAttempts += 1
            guard canResume, paused, let file else { return false }
            let handle = try FileHandle(forWritingTo: file)
            defer { try? handle.close() }
            try handle.seekToEnd()
            try handle.write(contentsOf: Data("after".utf8))
            paused = false
            return true
        }

        func stop() {
            stops += 1
            file = nil
        }
    }

    @MainActor
    private final class Fixture {
        private let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        private let defaultsSuite = "ios-meeting-tests-\(UUID().uuidString)"
        lazy var defaults = UserDefaults(suiteName: defaultsSuite)!
        lazy var folder = root
        let audio = Audio()
        let audioUse = IOSAudioUse()
        var time = Date(timeIntervalSince1970: 0)
        var interruptionLimit: Duration = .seconds(30)
        var retryInterval: Duration = .seconds(1)
        var notified: [String] = []
        var questionNotifications: [MeetingEndQuestion?] = []
        var stoppedNotifications: [MeetingEndReason] = []
        /// The chunks' way through the system's session; an ephemeral one stands in for the background one.
        var transfer: MeetingTransfer?
        /// Stretches of background time asked for and not given back.
        var held = 0
        lazy var recorder = IOSMeetingRecorder(audio: audio, audioUse: audioUse, folder: folder,
                                               now: { [unowned self] in self.time }, device: { "Example device" },
                                               interruptionLimit: interruptionLimit, retryInterval: retryInterval,
                                               transfer: transfer,
                                               holdAwake: { [weak self] in
                                                   self?.held += 1
                                                   return { [weak self] in self?.held -= 1 }
                                               },
                                               notify: { [unowned self] in self.notified.append($0) },
                                               defaults: defaults,
                                               notifyQuestion: { [unowned self] question, _ in self.questionNotifications.append(question) },
                                               notifyStopped: { [unowned self] in self.stoppedNotifications.append($0) })

        deinit {
            try? FileManager.default.removeItem(at: root)
            UserDefaults.standard.removePersistentDomain(forName: defaultsSuite)
        }

        func file(_ ext: String) throws -> URL {
            let files = try FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil)
            let matching = files.filter { $0.pathExtension == ext }
            #expect(matching.count == 1)
            return try #require(matching.first)
        }

        func sidecar() throws -> [String: Any] {
            let json = try JSONSerialization.jsonObject(with: Data(contentsOf: file("json")))
            return try #require(json as? [String: Any])
        }
    }

    @Test func interruptionsResumeIntoTheSameFileAndMarkTheAudioTimeline() async throws {
        let fixture = Fixture()
        let recorder = fixture.recorder
        await recorder.start()
        fixture.time.addTimeInterval(5)
        fixture.audio.currentTime = 3
        fixture.audio.onEvent?(.interrupted)
        #expect(recorder.interrupted)
        fixture.time.addTimeInterval(10)
        fixture.audio.onEvent?(.interruptionEnded(shouldResume: true))
        #expect(!recorder.interrupted)
        fixture.time.addTimeInterval(4)
        fixture.audio.currentTime = 6
        fixture.audio.onEvent?(.interrupted)
        fixture.time.addTimeInterval(2)
        fixture.audio.onEvent?(.interruptionEnded(shouldResume: true))
        fixture.time.addTimeInterval(1)
        recorder.stop()

        #expect(try String(contentsOf: fixture.file("caf"), encoding: .utf8) == "beforeafterafter")
        let sidecar = try fixture.sidecar()
        #expect(sidecar["started"] as? String == "1970-01-01T00:00:00Z")
        #expect(sidecar["ended"] as? String == "1970-01-01T00:00:22Z")
        #expect(sidecar["mode"] as? String == "inperson")
        #expect(sidecar["input_device"] as? String == "Example microphone")
        let gaps = try #require(sidecar["gaps"] as? [[String: Any]])
        #expect(gaps.compactMap { $0["start"] as? Double } == [3, 6])
        #expect(gaps.compactMap { $0["end"] as? Double } == [3, 6])
        #expect(gaps.compactMap { $0["reason"] as? String } == Array(repeating: "Audio session interruption", count: 2))
        // Review 2026-11-27: both ends are one audio position, so the gap read as no time at all; the clock says
        // the first lasted 10 s and the second 2 s.
        #expect(gaps.compactMap { $0["wall_seconds"] as? Double } == [10, 2])
    }

    /// Review 2026-11-27: a phone call longer than 30 s ended the meeting and the rest was not recorded. The default
    /// waits for the call: a recorder made without a limit is still interrupted, not finished, after a minute.
    @Test func aLongCallDoesNotEndTheMeetingByDefault() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: folder) }
        let audio = Audio()
        audio.canResume = false
        var time = Date(timeIntervalSince1970: 0)
        let recorder = IOSMeetingRecorder(audio: audio, audioUse: IOSAudioUse(), folder: folder, now: { time },
                                          device: { "Example device" }, retryInterval: .milliseconds(5),
                                          notify: { _ in })
        await recorder.start()
        audio.onEvent?(.interrupted)
        time.addTimeInterval(60)
        try await Task.sleep(for: .milliseconds(50))
        #expect(recorder.interrupted)
        #expect(recorder.started != nil)
        recorder.stop()
    }

    @Test func foregroundResumesEvenWithoutAnInterruptionEndedEvent() async throws {
        let fixture = Fixture()
        let recorder = fixture.recorder
        await recorder.start()
        fixture.audio.onEvent?(.interrupted)
        recorder.updateUploadContext(foreground: true, client: nil)

        #expect(!recorder.interrupted)
        recorder.stop()
        #expect(try String(contentsOf: fixture.file("caf"), encoding: .utf8) == "beforeafter")
    }

    @Test func interruptionRetriesBackOffAndCapAtFiveIntervals() {
        let delays = (0...6).map { DeviceMeetingCapture.interruptionRetryDelay(.milliseconds(20), attempt: $0) }
        #expect(delays == [20, 40, 80, 100, 100, 100, 100].map { .milliseconds($0) })
    }

    @Test(arguments: [true, false])
    func interruptionEndRestartsRetriesWhenTheMicrophoneIsStillBusy(shouldResume: Bool) async throws {
        let fixture = Fixture()
        fixture.retryInterval = .milliseconds(200)
        let recorder = fixture.recorder
        await recorder.start()
        fixture.audio.canResume = false
        fixture.audio.onEvent?(.interrupted)

        let deadline = ContinuousClock.now + .seconds(4)
        while fixture.audio.resumeAttempts < 3, ContinuousClock.now < deadline {
            try await Task.sleep(for: .milliseconds(5))
        }
        try #require(fixture.audio.resumeAttempts == 3)
        fixture.audio.onEvent?(.interruptionEnded(shouldResume: shouldResume))
        #expect(fixture.audio.resumeAttempts == (shouldResume ? 4 : 3))
        fixture.audio.canResume = true
        // From the start again the next try is one interval away, not the five it had grown to.
        let retryDeadline = ContinuousClock.now + .milliseconds(800)
        while recorder.interrupted, ContinuousClock.now < retryDeadline {
            try await Task.sleep(for: .milliseconds(5))
        }
        #expect(!recorder.interrupted)
        recorder.stop()
        #expect(try String(contentsOf: fixture.file("caf"), encoding: .utf8) == "beforeafter")
    }

    @Test func timerFinalisesAnInterruptionThatCannotResume() async throws {
        let fixture = Fixture()
        fixture.interruptionLimit = .milliseconds(20)
        fixture.retryInterval = .milliseconds(5)
        let recorder = fixture.recorder
        fixture.audio.canResume = false
        await recorder.start()
        fixture.audio.onEvent?(.interrupted)
        try await Task.sleep(for: .milliseconds(150))

        let reason = "The microphone could not resume recording after an audio interruption."
        #expect(recorder.started == nil)
        #expect(recorder.problem == "Recording stopped early. \(reason)")
        #expect(recorder.problemUnseen)
        #expect(fixture.notified == ["Recording stopped early. \(reason)"])   // in the background: said on the lock screen
        recorder.markProblemSeen()
        #expect(!recorder.problemUnseen)
        #expect(try fixture.sidecar()["problems"] as? [String] == [reason])
        #expect(try String(contentsOf: fixture.file("caf"), encoding: .utf8) == "before")
        #expect(fixture.audioUse.claim(.voice))
    }

    @Test func choosingAMicrophoneKeepsRecordingAndMarksTheSidecar() async throws {
        let fixture = Fixture()
        let recorder = fixture.recorder
        fixture.audio.inputs.append(Audio.usb)
        await recorder.start()
        #expect(recorder.inputs == [Audio.builtIn, Audio.usb])
        #expect(recorder.currentInput == Audio.builtIn)

        fixture.audio.currentTime = 4
        recorder.chooseInput(Audio.usb.id)
        fixture.audio.onEvent?(.routeChanged(disconnected: false, recording: true))

        #expect(recorder.started != nil)
        #expect(fixture.audio.starts == 1)
        #expect(fixture.audio.stops == 0)
        #expect(fixture.audio.resumeAttempts == 0)
        #expect(recorder.currentInput == Audio.usb)
        #expect(recorder.problem == nil)
        #expect(recorder.inputChoiceProblem == nil)
        let sidecar = try fixture.sidecar()
        recorder.stop()
        #expect(sidecar["input_device"] as? String == Audio.usb.name)
        #expect(sidecar["problems"] as? [String] == [])
        let gaps = try #require(sidecar["gaps"] as? [[String: Any]])
        #expect(gaps.count == 1)
        #expect(gaps.first?["start"] as? Double == 4)
        #expect(gaps.first?["end"] as? Double == 4)
        #expect(gaps.first?["reason"] as? String == "Microphone changed to USB microphone")
    }

    @Test func aFailedMicrophoneChoiceSaysRecordingContinues() async throws {
        let fixture = Fixture()
        let recorder = fixture.recorder
        await recorder.start()

        recorder.chooseInput(Audio.usb.id)

        #expect(recorder.started != nil)
        #expect(fixture.audio.stops == 0)
        #expect(recorder.currentInput == Audio.builtIn)
        #expect(recorder.inputChoiceProblem?.contains("Recording continues.") == true)
        recorder.stop()
        #expect(try fixture.sidecar()["problems"] as? [String] == [])
    }

    @Test func pluggingInAMicrophoneRefreshesTheRouteWithoutAProblem() async throws {
        let fixture = Fixture()
        let recorder = fixture.recorder
        await recorder.start()

        fixture.audio.inputs.append(Audio.usb)
        fixture.audio.currentInput = Audio.usb
        fixture.audio.onEvent?(.routeChanged(disconnected: false, recording: true))

        #expect(recorder.started != nil)
        #expect(recorder.inputs == [Audio.builtIn, Audio.usb])
        #expect(recorder.currentInput == Audio.usb)
        #expect(recorder.problem == nil)
        #expect(recorder.inputChoiceProblem == nil)
        recorder.stop()
        let sidecar = try fixture.sidecar()
        #expect(sidecar["input_device"] as? String == Audio.usb.name)
        #expect(sidecar["problems"] as? [String] == [])
        let gaps = try #require(sidecar["gaps"] as? [[String: Any]])
        #expect(gaps.first?["reason"] as? String == "Microphone changed to USB microphone")
    }

    /// Review 2026-12-30: a microphone unplugged during a phone call ended the meeting instead of waiting for the call.
    @Test func aMicrophoneUnpluggedDuringACallDoesNotEndTheMeeting() async throws {
        let fixture = Fixture()
        let recorder = fixture.recorder
        await recorder.start()
        fixture.audio.onEvent?(.interrupted)
        fixture.audio.onEvent?(.routeChanged(disconnected: true, recording: false))
        #expect(recorder.started != nil)
        #expect(recorder.interrupted)
        recorder.stop()
    }

    @Test func aRecorderStoppedByAnyInputChangeIsSaid() async throws {
        let fixture = Fixture()
        let recorder = fixture.recorder
        await recorder.start()
        fixture.audio.onEvent?(.routeChanged(disconnected: false, recording: false))
        #expect(recorder.started == nil)
        #expect(recorder.problem?.contains("stopped recording after the input changed") == true)
    }

    private func capture(_ fixture: Fixture) -> DeviceMeetingCapture {
        fixture.audio.inputs.append(Audio.usb)
        fixture.audio.grants = false
        return DeviceMeetingCapture(audio: fixture.audio, folder: fixture.folder, retryInterval: .milliseconds(10),
                                    choiceCheck: .milliseconds(20), defaults: fixture.defaults)
    }

    private func wait(_ condition: () -> Bool) async throws {
        for _ in 0..<500 where !condition() { try await Task.sleep(for: .milliseconds(10)) }
        #expect(condition())
    }

    /// Review 2026-12-30: the sentence stayed for the rest of the meeting when iOS granted the choice late.
    @Test func aChoiceNotGrantedIsSaidUntilTheMicrophoneChanges() async throws {
        let fixture = Fixture()
        let capture = capture(fixture)
        await capture.start()
        capture.chooseInput(Audio.usb.id)
        #expect(capture.inputChoiceProblem == nil)
        try await wait { capture.inputChoiceProblem != nil }
        #expect(capture.inputChoiceProblem?.contains(Audio.builtIn.name) == true)

        fixture.audio.currentInput = Audio.usb
        fixture.audio.onEvent?(.routeChanged(disconnected: false, recording: true))
        #expect(capture.inputChoiceProblem == nil)
        #expect(capture.currentInput == Audio.usb)
        capture.stop()
    }

    @Test func aCallPutsOffTheCheckOfAChoice() async throws {
        let fixture = Fixture()
        fixture.audio.canResume = false
        let capture = capture(fixture)
        await capture.start()
        capture.chooseInput(Audio.usb.id)
        fixture.audio.onEvent?(.interrupted)
        try await Task.sleep(for: .milliseconds(100))
        #expect(capture.inputChoiceProblem == nil)
        fixture.audio.canResume = true
        try await wait { capture.inputChoiceProblem != nil }
        #expect(!capture.interrupted)
        capture.stop()
    }

    @Test func aDisconnectionIsNoLongerShownOnceAnotherMicrophoneIsUsed() async throws {
        let fixture = Fixture()
        let recorder = fixture.recorder
        await recorder.start()
        fixture.audio.onEvent?(.routeChanged(disconnected: true, recording: true))
        #expect(recorder.problem != nil)
        fixture.audio.currentInput = Audio.usb
        fixture.audio.onEvent?(.routeChanged(disconnected: false, recording: true))
        #expect(recorder.problem == nil)
        recorder.stop()
        #expect((try fixture.sidecar()["problems"] as? [String])?.count == 1)
    }

    @Test func choosingAMicrophoneOutsideARecordingDoesNothing() {
        let fixture = Fixture()
        let recorder = fixture.recorder
        fixture.audio.inputs.append(Audio.usb)

        recorder.chooseInput(Audio.usb.id)

        #expect(fixture.audio.selections.isEmpty)
        #expect(recorder.currentInput == nil)
        #expect(recorder.inputChoiceProblem == nil)
    }

    @Test(arguments: [true, false])
    func inputLossKeepsRecordingOnlyWhenTheMicrophoneIsStillRecording(stillRecording: Bool) async throws {
        let fixture = Fixture()
        let recorder = fixture.recorder
        await recorder.start()
        fixture.audio.currentTime = 4
        fixture.audio.currentInput = MeetingInput(id: "fallback", name: "Built-in Microphone")
        fixture.audio.onEvent?(.routeChanged(disconnected: true, recording: stillRecording))

        #expect((recorder.started != nil) == stillRecording)
        if stillRecording {
            #expect(recorder.problem == "Audio input disconnected. Current input: Built-in Microphone.")
            recorder.stop()
        }
        let sidecar = try fixture.sidecar()
        #expect(sidecar["input_device"] as? String == "Built-in Microphone")
        let problems = try #require(sidecar["problems"] as? [String])
        #expect(problems.first == "Audio input disconnected. Current input: Built-in Microphone.")
        if !stillRecording { #expect(problems.last == "The microphone stopped recording after the input changed.") }
        let gaps = try #require(sidecar["gaps"] as? [[String: Any]])
        #expect(gaps.first?["start"] as? Double == 4)
        #expect(gaps.first?["end"] as? Double == 4)
    }

    @Test func anUnexpectedStopFinalisesAndRecordsTheProblem() async throws {
        let fixture = Fixture()
        let recorder = fixture.recorder
        await recorder.start()
        fixture.audio.onEvent?(.failed("The microphone stopped recording unexpectedly."))

        #expect(recorder.started == nil)
        #expect(try fixture.sidecar()["problems"] as? [String] == ["The microphone stopped recording unexpectedly."])
        #expect(try String(contentsOf: fixture.file("caf"), encoding: .utf8) == "before")
    }

    @Test func readAloudAndMeetingTakeTurnsOwningAudio() async {
        let fixture = Fixture()
        let recorder = fixture.recorder
        #expect(fixture.audioUse.claim(.readAloud))
        await recorder.start()
        #expect(recorder.problem == "Read-aloud is still stopping. Tap Record again in a moment.")
        #expect(recorder.started == nil)
        fixture.audioUse.release(.readAloud)
        await recorder.start()
        #expect(recorder.started == Date(timeIntervalSince1970: 0))
        #expect(!fixture.audioUse.claim(.readAloud))
        recorder.stop()
        #expect(fixture.audioUse.claim(.readAloud))
    }

    @Test func stoppingTheSynthKeepsItsClaimUntilTheSessionQueueDrains() async throws {
        let synth = SystemReadAloudSynth()
        let audioUse = IOSAudioUse.shared
        let meetingClaimed = audioUse.claim(.meeting)
        try #require(meetingClaimed)
        var refused = false
        synth.speak(["Example"], voice: nil, onProgress: {}, onFinish: { refused = true })
        #expect(refused)
        audioUse.release(.meeting)

        synth.speak(["Example"], voice: nil, onProgress: {}, onFinish: {})
        synth.stop()
        #expect(audioUse.owner == .readAloud)
        #expect(!audioUse.claim(.meeting))

        let deadline = ContinuousClock.now + .seconds(5)
        while audioUse.owner == .readAloud, ContinuousClock.now < deadline {
            try await Task.sleep(for: .milliseconds(10))
        }
        #expect(audioUse.claim(.meeting))
        audioUse.release(.meeting)
    }

    /// 2026-11-26: a recording on the iPhone came back "Recording damaged": iOS ended the app mid-recording and AAC in
    /// .m4a cannot be read without the index written on close. The recorder's own format, read as the file stood
    /// before close, must still be playable, so the next launch sends it.
    @Test func recordingFormatStaysReadableWhenCutShort() async throws {
        let fixture = Fixture()
        try FileManager.default.createDirectory(at: fixture.folder, withIntermediateDirectories: true)
        let live = fixture.folder.appending(path: "live.\(IOSMeetingRecorder.recordingExtension)")
        let cut = fixture.folder.appending(path: "cut.\(IOSMeetingRecorder.recordingExtension)")
        let audio = try AVAudioFile(forWriting: live, settings: IOSMeetingRecorder.recordingSettings)
        let buffer = try #require(AVAudioPCMBuffer(pcmFormat: audio.processingFormat, frameCapacity: 24_000))
        buffer.frameLength = 24_000
        for i in 0..<24_000 { buffer.floatChannelData?[0][i] = Float(sin(Double(i) * 0.1) * 0.3) }
        for _ in 0..<3 { try audio.write(from: buffer) }
        try FileManager.default.copyItem(at: live, to: cut)  // the bytes on disk as an ended app leaves them
        _ = audio
        // An ended app can leave half a packet at the end, which the server's decoder (ffmpeg -xerror) refuses.
        let handle = try FileHandle(forWritingTo: cut)
        try handle.seekToEnd()
        try handle.write(contentsOf: Data(repeating: 7, count: 17))
        try handle.close()
        let before = try #require(try FileManager.default.attributesOfItem(atPath: cut.path)[.size] as? Int)

        // The launch scan's own recovery: trimmed to whole packets, playable, sent and marked as cut short.
        let server = StubServer { request in
            switch (request.method, request.path) {
            case ("POST", "/app/v1/meetings"):
                return .json(201, #"{"id":"m-example","chunk_size":1048576,"received":[]}"#)
            case ("PUT", "/app/v1/meetings/m-example/chunk/0"):
                return .json(200, #"{"received":[0]}"#)
            default:
                return Self.answer(request, retry: true)
            }
        }
        try FileManager.default.removeItem(at: live)
        fixture.recorder.updateUploadContext(foreground: true, client: server.client)
        await fixture.recorder.uploadTask?.value
        #expect(fixture.recorder.damagedRecordings.isEmpty)
        let after = try #require(try FileManager.default.attributesOfItem(atPath: cut.path)[.size] as? Int)
        #expect(before - after == 17)
        let read = try AVAudioFile(forReading: cut)
        let seconds = Double(read.length) / read.processingFormat.sampleRate
        #expect(seconds > 2.5, "a cut-short recording kept only \(seconds) s")
        let create = try #require(server.requests.first { $0.method == "POST" && $0.path == "/app/v1/meetings" }?.json)
        #expect(create["ext"] as? String == "caf")
        #expect((create["sidecar"] as? [String: Any])?["problems"] as? [String] == ["The app stopped before the recording ended."])
    }

    // 2026-12-15: in-progress iPad recording uploaded at 2:50, then 'audio file changed' forever.
    @Test func uploadPassSkipsAnInProgressRecording() async throws {
        let fixture = Fixture()
        let manager = FileManager.default
        let directory = fixture.folder.appendingPathComponent("real")
        let alias = fixture.folder.appendingPathComponent("alias")
        try manager.createDirectory(at: directory.appendingPathComponent("meetings"), withIntermediateDirectories: true)
        try manager.createSymbolicLink(at: alias, withDestinationURL: directory)
        fixture.folder = alias.appendingPathComponent("meetings")
        let recorder = fixture.recorder
        let server = StubServer { Self.watchUploadAnswer($0) }
        let client = server.client
        recorder.updateUploadContext(foreground: false, client: client)
        await recorder.uploadTask?.value
        await recorder.start()
        try #require(recorder.started != nil)
        try fixture.audio.writePlayableAudio()
        let listed = try fixture.file(IOSMeetingRecorder.recordingExtension)
        try #require(listed != fixture.folder.appendingPathComponent(listed.lastPathComponent))

        recorder.updateUploadContext(foreground: true, client: client)
        let pass = try #require(recorder.uploadTask)
        await pass.value

        #expect(server.requests.isEmpty)
        #expect(recorder.lastSent == nil)
        #expect(recorder.damagedRecordings.isEmpty)
        let sidecar = try fixture.sidecar()
        #expect(sidecar["ended"] == nil)
        #expect((sidecar["problems"] as? [String])?.contains("The app stopped before the recording ended.") == false)
    }

    @Test func launchSendsPlayableOrphansAndKeepsDamagedAudio() async throws {
        let fixture = Fixture()
        let recorder = fixture.recorder
        try FileManager.default.createDirectory(at: fixture.folder, withIntermediateDirectories: true)
        let damaged = fixture.folder.appending(path: "damaged.m4a")
        let playable = fixture.folder.appending(path: "playable.m4a")
        try Data("broken".utf8).write(to: damaged)
        do {
            let audio = try AVAudioFile(forWriting: playable, settings: [
                AVFormatIDKey: kAudioFormatMPEG4AAC, AVSampleRateKey: 48_000, AVNumberOfChannelsKey: 1
            ])
            let buffer = try #require(AVAudioPCMBuffer(pcmFormat: audio.processingFormat, frameCapacity: 12_000))
            buffer.frameLength = 12_000
            buffer.floatChannelData?[0].update(repeating: 0, count: 12_000)
            try audio.write(from: buffer)
        }
        let server = StubServer { request in
            switch (request.method, request.path) {
            case ("POST", "/app/v1/meetings"):
                return .json(201, #"{"id":"m-example","chunk_size":1048576,"received":[]}"#)
            case ("PUT", "/app/v1/meetings/m-example/chunk/0"):
                return .json(200, #"{"received":[0]}"#)
            default:
                return Self.answer(request, retry: true)
            }
        }
        recorder.updateUploadContext(foreground: true, client: server.client)
        await recorder.uploadTask?.value

        #expect(recorder.damagedRecordings.map(\.lastPathComponent) == ["damaged.m4a"])
        #expect(try Data(contentsOf: damaged) == Data("broken".utf8))
        let creates = server.requests.filter { $0.method == "POST" && $0.path == "/app/v1/meetings" }
        #expect(creates.count == 1)
        let create = try #require(creates.first)
        let sidecar = try #require(create.json?["sidecar"] as? [String: Any])
        #expect(sidecar["problems"] as? [String] == ["The app stopped before the recording ended."])
        #expect((sidecar["duration"] as? Double ?? 0) > 0)
        #expect(recorder.lastSent == "m-example")
    }

    @Test func voiceAndMeetingTakeTurnsOwningAudio() async {
        let fixture = Fixture()
        let recorder = fixture.recorder
        #expect(fixture.audioUse.claim(.voice))
        await recorder.start()
        #expect(recorder.problem == "End voice mode before recording a meeting.")
        fixture.audioUse.release(.voice)
        await recorder.start()
        #expect(recorder.started == Date(timeIntervalSince1970: 0))
        #expect(!fixture.audioUse.claim(.voice))
        recorder.stop()
        #expect(fixture.audioUse.claim(.voice))
    }

    @Test func returningToForegroundSendsOnlyTheMissingChunk() async throws {
        let fixture = Fixture()
        let recorder = fixture.recorder
        let server = StubServer { Self.answer($0, retry: false) }
        let client = server.client
        recorder.updateUploadContext(foreground: true, client: client)
        await recorder.uploadTask?.value
        await recorder.start()
        fixture.time.addTimeInterval(10)
        recorder.stop()
        await recorder.uploadTask?.value
        #expect(recorder.uploadProblem == "Recording saved. Upload failed. Example upload failed.")

        recorder.updateUploadContext(foreground: false, client: client)
        let requestCount = server.requests.count
        server.setAnswer { Self.answer($0, retry: true) }
        recorder.updateUploadContext(foreground: true, client: client)
        await recorder.uploadTask?.value

        let create = try #require(server.requests.first { $0.method == "POST" && $0.path == "/app/v1/meetings" }?.json)
        #expect(create["mode"] as? String == "inperson")
        #expect(create["device"] as? String == "Example device")
        #expect(create["ext"] as? String == "caf")
        #expect(create["account"] as? String == "work")
        #expect((create["sidecar"] as? [String: Any])?["input_device"] as? String == "Example microphone")
        let resumed = server.requests.dropFirst(requestCount)
        #expect(resumed.filter { $0.method == "PUT" }.map(\.path) == ["/app/v1/meetings/m-example/chunk/1"])
        #expect(resumed.filter { $0.method == "PUT" }.map { String(decoding: $0.body, as: UTF8.self) } == ["ore"])
        #expect(recorder.lastSent == "m-example")
    }

    @Test func aWatchRecordingUploadsFromTheBackgroundWithItsDevice() async throws {
        let fixture = Fixture()
        try acceptWatchRecording(in: fixture, ended: true)
        let server = StubServer { Self.watchUploadAnswer($0) }
        await fixture.recorder.upload(client: server.client)

        let create = try #require(server.requests.first { $0.method == "POST" && $0.path == "/app/v1/meetings" }?.json)
        #expect(create["device"] as? String == "Apple Watch")
        #expect(fixture.recorder.lastSent == "m-example")
    }

    /// 2026-12-10: leaving SHAFT during an upload cancelled it until the app was opened again.
    @Test func leavingTheScreenDoesNotStopAnUpload() async throws {
        let fixture = Fixture()
        try acceptWatchRecording(in: fixture, ended: true)
        let recorder = fixture.recorder
        let path = "/app/v1/meetings/m-example/chunk/0"
        let server = StubServer { request in
            var response = Self.watchUploadAnswer(request)
            if request.path == path { response.beforeReply = { try? await Task.sleep(for: .milliseconds(300)) } }
            return response
        }
        let client = server.client
        recorder.updateUploadContext(foreground: true, client: client)
        let pass = try #require(recorder.uploadTask)
        let deadline = ContinuousClock.now + .seconds(3)
        while !server.requests.contains(where: { $0.path == path }), ContinuousClock.now < deadline {
            try await Task.sleep(for: .milliseconds(5))
        }
        recorder.updateUploadContext(foreground: false, client: client)
        #expect(!pass.isCancelled)
        await pass.value
        #expect(recorder.lastSent == "m-example")
        #expect(server.requests.filter { $0.path == path }.count == 1)
    }

    /// 2026-12-22: a chunk iOS had put off stayed put off with SHAFT open, and the bar at 14 chunks of 15 said "Uploading"
    /// for half an hour. Back on screen, the app asks the server what it has and sends the rest itself.
    @Test func comingBackOnScreenTakesTheChunksBackFromTheSystem() async throws {
        let fixture = Fixture()
        try acceptWatchRecording(in: fixture, ended: true)
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [StubProtocol.self]
        let transfer = MeetingTransfer(configuration: configuration, folder: fixture.folder.appendingPathComponent("chunks"),
                                       directTime: .zero)
        fixture.transfer = transfer
        let recorder = fixture.recorder
        // The system never gets these through.
        let server = StubServer { request in
            var response = Self.answer(request, retry: false)
            if request.method == "PUT" { response.beforeReply = { try? await Task.sleep(for: .seconds(60)) } }
            return response
        }
        let client = server.client
        recorder.updateUploadContext(foreground: false, client: client)
        let deadline = ContinuousClock.now + .seconds(10)
        while server.requests.filter({ $0.method == "PUT" }).count < 2, ContinuousClock.now < deadline {
            try await Task.sleep(for: .milliseconds(5))
        }
        try #require(transfer.waitsForSystem)
        let count = server.requests.count

        server.setAnswer { Self.answer($0, retry: true) }       // it has chunk 0
        recorder.updateUploadContext(foreground: true, client: client)
        while recorder.lastSent == nil, ContinuousClock.now < deadline { try await Task.sleep(for: .milliseconds(5)) }
        #expect(recorder.lastSent == "m-example")
        #expect(server.requests.dropFirst(count).filter { $0.method == "PUT" }.map(\.path)
                == ["/app/v1/meetings/m-example/chunk/1"])
        #expect(!transfer.waitsForSystem)
        // The system gave up its two: a chunk's file goes when its task ends.
        let chunks = fixture.folder.appendingPathComponent("chunks").path
        while try !FileManager.default.contentsOfDirectory(atPath: chunks).isEmpty, ContinuousClock.now < deadline {
            try await Task.sleep(for: .milliseconds(5))
        }
        #expect(try FileManager.default.contentsOfDirectory(atPath: chunks).isEmpty)
    }

    /// Every stretch of background time asked for is given back, also when the app comes back before the pass has begun.
    @Test func theTimeAskedForIsGivenBack() async throws {
        let fixture = Fixture()
        try acceptWatchRecording(in: fixture, ended: true)
        let recorder = fixture.recorder
        let client = StubServer { Self.watchUploadAnswer($0) }.client
        recorder.updateUploadContext(foreground: false, client: client)
        recorder.updateUploadContext(foreground: true, client: client)
        while let pass = recorder.uploadTask { await pass.value }
        #expect(recorder.lastSent == "m-example")
        #expect(fixture.held == 0)
    }

    @Test func anotherPairingStopsTheUpload() async throws {
        let fixture = Fixture()
        try acceptWatchRecording(in: fixture, ended: true)
        let server = StubServer { Self.watchUploadAnswer($0) }
        fixture.recorder.updateUploadContext(foreground: true, client: server.client)
        let pass = try #require(fixture.recorder.uploadTask)
        fixture.recorder.updateUploadContext(foreground: true, client: nil)
        #expect(pass.isCancelled)
        await pass.value
        #expect(fixture.recorder.lastSent == nil)
    }

    @Test func anUnfinishedWatchSidecarKeepsTheWatchStartAndMarksTheCut() async throws {
        let fixture = Fixture()
        try acceptWatchRecording(in: fixture, ended: false)
        let server = StubServer { Self.watchUploadAnswer($0) }
        await fixture.recorder.upload(client: server.client)

        let create = try #require(server.requests.first { $0.method == "POST" && $0.path == "/app/v1/meetings" }?.json)
        let sidecar = try #require(create["sidecar"] as? [String: Any])
        #expect(sidecar["started"] as? String == "1970-01-01T00:02:03Z")
        #expect(sidecar["ended"] != nil)
        #expect(sidecar["problems"] as? [String] == ["The app stopped before the recording ended."])
        #expect(create["device"] as? String == "Apple Watch")
        #expect(fixture.recorder.lastSent == "m-example")
    }

    @Test func silenceAsksOnceInBackgroundAndKeepDismissesWhileRecordingGoesOn() async throws {
        let fixture = Fixture()
        let recorder = fixture.recorder
        await recorder.start()
        let room: [Float] = [-61, -60, -62, -59]
        for step in 0..<305 {
            fixture.time.addTimeInterval(2)
            fixture.audio.decibels = room[step % room.count]
            recorder.sampleWatch(at: fixture.time)
        }
        #expect(recorder.question == .silence)
        #expect(fixture.questionNotifications == [.silence])
        #expect(recorder.started != nil)

        // Further silence never stops the recording and does not repost the notification.
        for step in 0..<100 {
            fixture.time.addTimeInterval(2)
            fixture.audio.decibels = room[step % room.count]
            recorder.sampleWatch(at: fixture.time)
        }
        #expect(recorder.started != nil)
        #expect(recorder.question == .silence)
        #expect(fixture.questionNotifications == [.silence])

        recorder.keepRecording()
        #expect(recorder.question == nil)
        #expect(fixture.questionNotifications == [.silence, nil])
        #expect(recorder.started != nil)
        recorder.stop()
        #expect(try fixture.sidecar()["stopped_by"] == nil)
    }

    /// Asked with SHAFT on screen, then the iPhone locks: the question follows on the lock screen, and goes on return.
    @Test func aQuestionAskedOnScreenIsNotifiedWhenTheAppLeavesTheScreen() async throws {
        let fixture = Fixture()
        let recorder = fixture.recorder
        recorder.updateUploadContext(foreground: true, client: nil)
        await recorder.start()
        fixture.audio.decibels = -60
        for _ in 0..<305 {
            fixture.time.addTimeInterval(2)
            recorder.sampleWatch(at: fixture.time)
        }
        #expect(recorder.question == .silence)
        #expect(fixture.questionNotifications.isEmpty)

        recorder.updateUploadContext(foreground: false, client: nil)
        #expect(fixture.questionNotifications == [.silence])
        recorder.updateUploadContext(foreground: true, client: nil)
        #expect(fixture.questionNotifications == [.silence, nil])
        #expect(recorder.question == .silence)
        recorder.stop()
    }

    @Test func longestLimitStopsAndSavesWithStoppedByAndNoProblem() async throws {
        let fixture = Fixture()
        fixture.defaults.set(1, forKey: MeetingEndRules.longestKey)
        fixture.defaults.set(false, forKey: MeetingEndRules.silenceKey)
        let recorder = fixture.recorder
        await recorder.start()
        let expectedStop = Date(timeIntervalSince1970: 3600)

        for _ in 0..<150 {
            fixture.time.addTimeInterval(20)
            recorder.sampleWatch(at: fixture.time)
        }
        #expect(recorder.question == .longest(stopsAt: expectedStop))
        #expect(fixture.questionNotifications == [.longest(stopsAt: expectedStop)])
        #expect(recorder.started != nil)

        for _ in 0..<30 {
            fixture.time.addTimeInterval(20)
            recorder.sampleWatch(at: fixture.time)
        }
        #expect(recorder.started == nil)
        #expect(recorder.question == nil)
        #expect(recorder.stoppedBecause == .longest)
        #expect(recorder.problem == nil)
        #expect(!recorder.problemUnseen)
        #expect(fixture.notified.isEmpty)
        #expect(fixture.questionNotifications == [.longest(stopsAt: expectedStop), nil])
        #expect(fixture.stoppedNotifications == [.longest])
        #expect(fixture.audioUse.claim(.voice))
        fixture.audioUse.release(.voice)

        #expect(try String(contentsOf: fixture.file("caf"), encoding: .utf8) == "before")
        let sidecar = try fixture.sidecar()
        #expect(sidecar["ended"] as? String == "1970-01-01T01:00:00Z")
        #expect(sidecar["stopped_by"] as? String == "longest_recording")
        #expect((sidecar["problems"] as? [String])?.isEmpty == true)

        // The next recording clears stoppedBecause.
        await recorder.start()
        #expect(recorder.stoppedBecause == nil)
        recorder.stop()
    }

    @Test func continueOneHourMovesTheLongestStop() async throws {
        let fixture = Fixture()
        fixture.defaults.set(1, forKey: MeetingEndRules.longestKey)
        fixture.defaults.set(false, forKey: MeetingEndRules.silenceKey)
        let recorder = fixture.recorder
        await recorder.start()

        for _ in 0..<155 {
            fixture.time.addTimeInterval(20)
            recorder.sampleWatch(at: fixture.time)
        }
        #expect(recorder.question == .longest(stopsAt: Date(timeIntervalSince1970: 3600)))

        recorder.keepRecording()
        #expect(recorder.question == nil)

        // Past the original 1-hour limit the recording keeps going.
        for _ in 0..<45 {
            fixture.time.addTimeInterval(20)
            recorder.sampleWatch(at: fixture.time)
        }
        #expect(recorder.started != nil)
        #expect(recorder.question == nil)

        // Ten minutes before the extended 2-hour limit it asks again, then stops at 2 hours.
        for _ in 0..<130 {
            fixture.time.addTimeInterval(20)
            recorder.sampleWatch(at: fixture.time)
        }
        #expect(recorder.question == .longest(stopsAt: Date(timeIntervalSince1970: 7200)))

        for _ in 0..<30 {
            fixture.time.addTimeInterval(20)
            recorder.sampleWatch(at: fixture.time)
        }
        #expect(recorder.started == nil)
        #expect(recorder.stoppedBecause == .longest)
        #expect(try fixture.sidecar()["stopped_by"] as? String == "longest_recording")
    }

    @Test func anInterruptedRecordingIsNotJudgedSilent() async throws {
        let fixture = Fixture()
        let recorder = fixture.recorder
        await recorder.start()
        fixture.audio.decibels = -160
        fixture.audio.onEvent?(.interrupted)
        #expect(recorder.interrupted)

        for _ in 0..<450 {
            fixture.time.addTimeInterval(2)
            recorder.sampleWatch(at: fixture.time)
        }
        #expect(recorder.question == nil)
        #expect(fixture.questionNotifications.isEmpty)
        #expect(recorder.started != nil)
        recorder.stop()
    }

    /// A phone call seconds before the longest recording's end must not end the meeting: it goes on after the call,
    /// with the whole notice again (review 2026-12-22).
    @Test func aPhoneCallNearTheLimitDoesNotEndTheMeeting() async throws {
        let fixture = Fixture()
        fixture.interruptionLimit = .seconds(3600)
        fixture.defaults.set(1, forKey: MeetingEndRules.longestKey)
        fixture.defaults.set(false, forKey: MeetingEndRules.silenceKey)
        let recorder = fixture.recorder
        await recorder.start()
        for _ in 0..<178 {
            fixture.time.addTimeInterval(20)
            recorder.sampleWatch(at: fixture.time)
        }
        #expect(recorder.question == .longest(stopsAt: Date(timeIntervalSince1970: 3600)))
        fixture.audio.canResume = false
        fixture.audio.onEvent?(.interrupted)
        for _ in 0..<30 {
            fixture.time.addTimeInterval(20)
            recorder.sampleWatch(at: fixture.time)
        }
        #expect(recorder.started != nil)
        #expect(recorder.question == nil)
        #expect(fixture.questionNotifications.last == .some(nil))
        fixture.audio.canResume = true
        recorder.updateUploadContext(foreground: true, client: nil)      // back on screen: it resumes
        #expect(!recorder.interrupted)
        fixture.time.addTimeInterval(2)
        recorder.sampleWatch(at: fixture.time)
        #expect(recorder.question == .longest(stopsAt: fixture.time.addingTimeInterval(600)))
        recorder.stop()
    }

    /// "Stopped and saved" is not said of a recording that lost its microphone on the way.
    @Test func anAutomaticStopWithProblemsSaysThem() async throws {
        let fixture = Fixture()
        fixture.defaults.set(1, forKey: MeetingEndRules.longestKey)
        let recorder = fixture.recorder
        await recorder.start()
        fixture.audio.currentInput = MeetingInput(id: "iphone", name: "iPhone Microphone")
        fixture.audio.onEvent?(.routeChanged(disconnected: true, recording: true))
        for _ in 0..<185 {
            fixture.time.addTimeInterval(20)
            recorder.sampleWatch(at: fixture.time)
        }
        #expect(recorder.started == nil)
        #expect(recorder.stoppedBecause == nil)
        #expect(recorder.problem?.contains("Audio input disconnected.") == true)
        #expect(fixture.stoppedNotifications.isEmpty)
        #expect(try fixture.sidecar()["stopped_by"] as? String == "longest_recording")
    }

    @Test func aLateAnswerDoesNotTouchTheNextRecording() async throws {
        let fixture = Fixture()
        let recorder = fixture.recorder
        await recorder.start()
        let content = MeetingEndNotification.content(for: .silence, recording: fixture.time)
        let stop = try #require(MeetingEndNotification.Answer(actionIdentifier: MeetingEndNotification.stopAction, content: content))
        recorder.stop()
        fixture.time.addTimeInterval(60)
        await recorder.start()
        recorder.answer(stop)
        #expect(recorder.started != nil)
        let now = MeetingEndNotification.content(for: .silence, recording: fixture.time)
        recorder.answer(try #require(.init(actionIdentifier: MeetingEndNotification.stopAction, content: now)))
        #expect(recorder.started == nil)
    }

    private func acceptWatchRecording(in fixture: Fixture, ended: Bool) throws {
        try FileManager.default.createDirectory(at: fixture.folder, withIntermediateDirectories: true)
        let source = fixture.folder.appendingPathComponent("incoming.caf")
        let start = Date(timeIntervalSince1970: 123)
        var sidecar = MeetingSidecar(started: start, mode: "inperson", inputDevice: "Microphone", device: "Apple Watch")
        if ended {
            sidecar.ended = start.addingTimeInterval(10)
            try Data("before".utf8).write(to: source)
        } else {
            var settings = IOSMeetingRecorder.recordingSettings
            settings[AVSampleRateKey] = 16_000
            let audio = try AVAudioFile(forWriting: source, settings: settings)
            let buffer = try #require(AVAudioPCMBuffer(pcmFormat: audio.processingFormat, frameCapacity: 16_000))
            buffer.frameLength = 16_000
            buffer.floatChannelData?[0].update(repeating: 0, count: 16_000)
            try audio.write(from: buffer)
        }
        try sidecar.save(for: source)
        let details = MeetingSidecar.url(for: source)
        let transfer = WatchMeetingTransfer(name: "meeting.caf", sidecar: try Data(contentsOf: details))
        try WatchMeetingInbox.accept(source, transfer: transfer, into: fixture.folder)
        try FileManager.default.removeItem(at: details)
    }

    private nonisolated static func watchUploadAnswer(_ request: StubServer.Request) -> StubServer.Response {
        switch (request.method, request.path) {
        case ("POST", "/app/v1/meetings"):
            return .json(201, #"{"id":"m-example","chunk_size":1048576,"received":[]}"#)
        case ("PUT", "/app/v1/meetings/m-example/chunk/0"):
            return .json(200, #"{"received":[0]}"#)
        default:
            return answer(request, retry: true)
        }
    }

    private nonisolated static func answer(_ request: StubServer.Request, retry: Bool) -> StubServer.Response {
        let detail = "/app/v1/meetings/m-example"
        switch (request.method, request.path) {
        case ("GET", "/app/v1/instances"):
            return .json(200, #"{"instances":[],"paused":[{"name":"example","since":null}],"badge":0}"#)
        case ("GET", "/app/v1/access/example"):
            return .json(200, """
                {"instance":"example","browser":{"installed":null,"run":true},"web_search":false,"telegram":false,
                 "mail":[],"calendar":[],"drive":[],"chat":[],"google_accounts":[{"alias":"work","address":"","scopes":[]}]}
                """)
        case ("POST", "/app/v1/meetings") where !retry:
            return .json(201, #"{"id":"m-example","chunk_size":3,"received":[]}"#)
        case ("GET", "\(detail)/upload") where retry:
            return .json(200, #"{"chunk_size":3,"received":[0]}"#)
        case ("PUT", "\(detail)/chunk/0") where !retry:
            return .json(200, #"{"received":[0]}"#)
        case ("PUT", "\(detail)/chunk/1") where retry:
            return .json(200, #"{"received":[0,1]}"#)
        case ("PUT", "\(detail)/chunk/1"):
            return .json(400, #"{"error":{"code":"bad_request","message":"Example upload failed."}}"#)
        case ("POST", "\(detail)/finish") where retry:
            return .json(200, """
                {"id":"m-example","title":"Meeting","created":"2026-11-25T14:02:31Z","started":"2026-11-25T14:02:31Z",
                 "mode":"inperson","device":"Example device","ext":"m4a","state":"queued","chunk_size":3,
                 "chunks_received":[0,1]}
                """)
        default:
            return .json(400, #"{"error":{"code":"bad_request","message":"Unexpected request."}}"#)
        }
    }
}
