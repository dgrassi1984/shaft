import Foundation
import Observation
#if !os(watchOS)
import SHAFTKit
#endif

/// Records the device's microphone and keeps the recording details beside the audio.
@MainActor
@Observable
final class DeviceMeetingCapture {
    private struct Recording {
        let file: URL
        var sidecar: MeetingSidecar
        var watch: MeetingEndWatch
        var interruption: (start: TimeInterval, deadline: ContinuousClock.Instant, began: Date)?

        mutating func endGap(at audioTime: TimeInterval, now: Date) {
            guard let interruption else { return }
            // Paused time is absent from the file, so both ends may mark the same audio position: the clock time
            // says how long it lasted.
            sidecar.gaps.append(.init(start: interruption.start, end: max(interruption.start, audioTime),
                                      reason: "Audio session interruption",
                                      wallSeconds: max(0, now.timeIntervalSince(interruption.began))))
            self.interruption = nil
        }
    }

    private(set) var starting = false
    private(set) var problem: String?
    private(set) var question: MeetingEndQuestion?
    private(set) var stoppedBecause: MeetingEndReason?
    private(set) var inputs: [MeetingInput] = []
    private(set) var currentInput: MeetingInput?
    private(set) var inputChoiceProblem: String?
    private var recording: Recording?
    var file: URL? { recording?.file }
    var started: Date? { recording?.sidecar.started }
    var interrupted: Bool { recording?.interruption != nil }
    /// The microphone's level while recording (0–1), polled by the meter.
    var level: Float { recording == nil ? 0 : audio.level }

    nonisolated static let folder = URL.applicationSupportDirectory.appending(path: "SHAFT/Meetings", directoryHint: .isDirectory)
    static let recordingExtension = "caf"

    @ObservationIgnored var onStart: ((Date) -> Void)?
    @ObservationIgnored var onInterruption: ((Bool) -> Void)?
    @ObservationIgnored var onQuestion: ((MeetingEndQuestion?) -> Void)?
    @ObservationIgnored var onFinish: ((URL, MeetingSidecar, String?) -> Void)?
    @ObservationIgnored private let audio: any IOSMeetingAudio
    @ObservationIgnored private let folder: URL
    @ObservationIgnored private let now: @MainActor () -> Date
    @ObservationIgnored private let device: String?
    @ObservationIgnored private let interruptionLimit: Duration
    @ObservationIgnored private let retryInterval: Duration
    @ObservationIgnored private let defaults: UserDefaults
    @ObservationIgnored private var interruptionTask: Task<Void, Never>?
    @ObservationIgnored private var watchTask: Task<Void, Never>?
    @ObservationIgnored private var choiceTask: Task<Void, Never>?
    @ObservationIgnored private let choiceCheck: Duration
    /// The microphone chosen, until the route names it or the check says it was not granted.
    @ObservationIgnored private var wantedInput: String?

    init(audio: any IOSMeetingAudio, folder: URL, now: @escaping @MainActor () -> Date = { Date() },
         device: String? = nil, interruptionLimit: Duration = .seconds(3 * 3600),
         retryInterval: Duration = .seconds(1), choiceCheck: Duration = .seconds(2),
         defaults: UserDefaults = .standard) {
        self.audio = audio
        self.folder = folder
        self.now = now
        self.device = device
        self.interruptionLimit = interruptionLimit
        self.retryInterval = retryInterval
        self.choiceCheck = choiceCheck
        self.defaults = defaults
        audio.onEvent = { [weak self] in self?.handle($0) }
    }

    func start() async {
        guard recording == nil, !starting else { return }
        starting = true
        problem = nil
        stoppedBecause = nil
        defer { starting = false }
        guard await audio.requestPermission() else {
            problem = "Microphone access is off. Allow SHAFT to use the microphone in Settings."
            return
        }
        let file = folder.appendingPathComponent("\(Self.stamp.string(from: now()))-\(UUID().uuidString.prefix(8).lowercased()).\(Self.recordingExtension)")
        do {
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            // Beside the audio from its first byte: the watch can't hand over a recording without its details.
            var sidecar = MeetingSidecar(started: now(), mode: "inperson", inputDevice: "Microphone", device: device)
            try sidecar.save(for: file)
            sidecar.inputDevice = try audio.start(at: file)
            try sidecar.save(for: file)
            recording = Recording(file: file, sidecar: sidecar, watch: MeetingEndWatch(started: sidecar.started))
            inputs = audio.inputs
            currentInput = audio.currentInput
            watchTask = Task { [weak self] in
                while !Task.isCancelled {
                    do { try await Task.sleep(for: .seconds(2)) } catch { return }
                    guard let self, !Task.isCancelled else { return }
                    self.sampleWatch()
                }
            }
            onStart?(sidecar.started)
        } catch {
            audio.stop()
            try? FileManager.default.removeItem(at: file)
            try? FileManager.default.removeItem(at: MeetingSidecar.url(for: file))
            problem = "Could not start recording. \(error.localizedDescription)"
        }
    }

    func stop() {
        finish()
    }

    func chooseInput(_ id: String) {
        guard recording != nil, !interrupted else { return }
        choiceTask?.cancel()
        inputChoiceProblem = nil
        wantedInput = nil
        do {
            try audio.select(id)
            wantedInput = id
            refreshInputs()
            checkChoice()
        } catch {
            refreshInputs()
            inputChoiceProblem = "Could not switch microphones. Recording continues. \(error.localizedDescription)"
        }
    }

    /// iOS takes a choice as a wish: a moment later the route says whether it was granted. A call in between puts the
    /// question off until the recording goes on.
    private func checkChoice() {
        choiceTask?.cancel()
        guard wantedInput != nil else { return }
        choiceTask = Task { [weak self, choiceCheck] in
            do { try await Task.sleep(for: choiceCheck) } catch { return }
            guard let self, recording != nil, !interrupted else { return }
            refreshInputs()
            guard wantedInput != nil else { return }
            wantedInput = nil
            inputChoiceProblem = "The microphone you chose is not in use. Recording continues from \(currentInput?.name ?? "the same one")."
        }
    }

    func keepRecording() {
        guard var recording else { return }
        let hadQuestion = question != nil
        recording.watch.keep()
        self.recording = recording
        question = recording.watch.question
        if hadQuestion { onQuestion?(nil) }
    }

    /// Feed one sample into the end-of-meeting rules; tests call this with an explicit clock so they never sleep.
    func sampleWatch(at date: Date? = nil) {
        guard var recording else { return }
        let at = date ?? now()
        let before = question
        // Paused by a phone call or Siri: `interruptionLimit` alone ends it, so the meeting can go on after the call.
        guard recording.interruption == nil else {
            recording.watch.pause()
            self.recording = recording
            question = nil
            if before != nil { onQuestion?(nil) }
            return
        }
        let reason = recording.watch.sample(level: audio.decibels, rules: MeetingEndRules(defaults: defaults), at: at)
        let updated = recording.watch.question
        self.recording = recording
        if let reason {
            finish(stoppedBy: reason, at: at)
            return
        }
        question = updated
        if updated != before { onQuestion?(updated) }       // also a new stop time after a pause
    }

    private func handle(_ event: IOSMeetingAudioEvent) {
        guard var recording else { return }
        switch event {
        case .interrupted:
            guard !interrupted else { return }
            // A phone call holds the microphone for as long as it lasts: wait for it (review 2026-11-27: after 30 s
            // the rest of the meeting was not recorded), up to the limit.
            recording.interruption = (audio.currentTime, ContinuousClock.now + interruptionLimit, now())
            self.recording = recording
            audio.pause()
            onInterruption?(true)
            restartInterruptionRetries()
        case .interruptionEnded(let shouldResume):
            if shouldResume { tryResume() }
            else { restartInterruptionRetries() }
        case .routeChanged(let disconnected, let stillRecording):
            refreshInputs(disconnected: disconnected)
            // Paused by a call, it is not recording and will go on after it.
            if !stillRecording, !interrupted {
                finish(problem: "The microphone stopped recording after the input changed.")
            }
        case .failed(let problem):
            finish(problem: problem)
        }
    }

    private func refreshInputs(disconnected: Bool = false) {
        guard var recording else { return }
        inputs = audio.inputs
        let input = audio.currentInput
        let previous = currentInput
        currentInput = input
        if let input, input.id == wantedInput { wantedInput = nil }
        if input != nil, input != previous {        // what was said names the microphone before
            inputChoiceProblem = nil
            problem = nil
        }
        guard disconnected || (input != nil && input != previous) else { return }
        let name = input?.name ?? "Microphone"
        let time = max(audio.currentTime, recording.interruption?.start ?? 0)
        let note = disconnected ? "Audio input disconnected. Current input: \(name)." : "Microphone changed to \(name)"
        recording.sidecar.inputDevice = name
        recording.sidecar.gaps.append(.init(start: time, end: time, reason: note))
        if disconnected {
            recording.sidecar.problems.append(note)
            problem = note
        }
        self.recording = recording
        // Keep the new route with the audio if the system ends the app. Finish retries the save.
        try? recording.sidecar.save(for: recording.file)
    }

    func tryResume() {
        resumeRecording()
        restartInterruptionRetries()
    }

    static func interruptionRetryDelay(_ interval: Duration, attempt: Int) -> Duration {
        interval * [1, 2, 4, 5][min(attempt, 3)]
    }

    private func restartInterruptionRetries() {
        interruptionTask?.cancel()
        interruptionTask = nil
        guard let deadline = recording?.interruption?.deadline else { return }
        interruptionTask = Task { [weak self, retryInterval] in
            var attempt = 0
            while !Task.isCancelled {
                let retryAt = ContinuousClock.now + Self.interruptionRetryDelay(retryInterval, attempt: attempt)
                do { try await Task.sleep(until: min(retryAt, deadline), clock: .continuous) } catch { return }
                guard let self, !Task.isCancelled else { return }
                self.resumeRecording()
                attempt += 1
            }
        }
    }

    private func resumeRecording() {
        guard var recording, let interruption = recording.interruption else { return }
        // Past the limit the meeting is over, even if the microphone is free again (review 2026-11-27: an app
        // suspended for hours resumed the old meeting when brought back).
        guard ContinuousClock.now < interruption.deadline else {
            finish(problem: "The microphone could not resume recording after an audio interruption.")
            return
        }
        guard (try? audio.resume()) == true else { return }
        recording.endGap(at: audio.currentTime, now: now())
        self.recording = recording
        refreshInputs()
        checkChoice()
        interruptionTask?.cancel()
        interruptionTask = nil
        onInterruption?(false)
    }

    private func finish(problem failure: String? = nil, stoppedBy reason: MeetingEndReason? = nil, at date: Date? = nil) {
        guard var recording else { return }
        let ended = date ?? now()
        recording.endGap(at: audio.currentTime, now: ended)
        interruptionTask?.cancel()
        interruptionTask = nil
        watchTask?.cancel()
        watchTask = nil
        audio.stop()
        self.recording = nil
        choiceTask?.cancel()
        choiceTask = nil
        wantedInput = nil
        inputs = []
        currentInput = nil
        inputChoiceProblem = nil
        let hadQuestion = question != nil
        question = nil
        // "Stopped and saved" would claim too much for a recording with problems: the problem says why it stopped.
        let incomplete = reason != nil && !recording.sidecar.problems.isEmpty
        stoppedBecause = incomplete ? nil : reason
        recording.sidecar.ended = ended
        recording.sidecar.stoppedBy = reason?.rawValue
        if let failure { recording.sidecar.problems.append(failure) }
        var stoppedEarly = failure.map { "Recording stopped early. \($0)" }
        if incomplete, let reason {
            stoppedEarly = "SHAFT stopped the recording because \(reason.cause). It may be incomplete: "
                + recording.sidecar.problems.joined(separator: " ")
        }
        problem = stoppedEarly
        do {
            try recording.sidecar.save(for: recording.file)
        } catch {
            problem = [problem, "Could not save recording details. \(error.localizedDescription)"]
                .compactMap { $0 }.joined(separator: " ")
            stoppedBecause = nil
        }
        if hadQuestion { onQuestion?(nil) }
        onFinish?(recording.file, recording.sidecar, stoppedEarly)
    }

    private static let stamp: DateFormatter = {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = "yyyy-MM-dd'T'HH-mm-ss"
        return formatter
    }()
}
