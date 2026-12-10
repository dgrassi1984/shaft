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
    @ObservationIgnored var onFinish: ((URL, MeetingSidecar, String?) -> Void)?
    @ObservationIgnored private let audio: any IOSMeetingAudio
    @ObservationIgnored private let folder: URL
    @ObservationIgnored private let now: @MainActor () -> Date
    @ObservationIgnored private let device: String?
    @ObservationIgnored private let interruptionLimit: Duration
    @ObservationIgnored private let retryInterval: Duration
    @ObservationIgnored private var interruptionTask: Task<Void, Never>?

    init(audio: any IOSMeetingAudio, folder: URL, now: @escaping @MainActor () -> Date = { Date() },
         device: String? = nil, interruptionLimit: Duration = .seconds(3 * 3600),
         retryInterval: Duration = .seconds(1)) {
        self.audio = audio
        self.folder = folder
        self.now = now
        self.device = device
        self.interruptionLimit = interruptionLimit
        self.retryInterval = retryInterval
        audio.onEvent = { [weak self] in self?.handle($0) }
    }

    func start() async {
        guard recording == nil, !starting else { return }
        starting = true
        problem = nil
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
            recording = Recording(file: file, sidecar: sidecar)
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
            interruptionTask = Task { [weak self, retryInterval] in
                while !Task.isCancelled {
                    do { try await Task.sleep(for: retryInterval) } catch { return }
                    guard let self else { return }
                    self.tryResume()
                }
            }
        case .interruptionEnded(let shouldResume):
            if shouldResume { tryResume() }
        case .routeChanged(let input, let stillRecording):
            let time = max(audio.currentTime, recording.interruption?.start ?? 0)
            let note = "Audio input disconnected. Current input: \(input)."
            recording.sidecar.inputDevice = input
            recording.sidecar.gaps.append(.init(start: time, end: time, reason: note))
            recording.sidecar.problems.append(note)
            self.recording = recording
            if stillRecording { problem = note }
            else { finish(problem: "The microphone stopped recording after the input changed.") }
        case .failed(let problem):
            finish(problem: problem)
        }
    }

    func tryResume() {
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
        onInterruption?(false)
        interruptionTask?.cancel()
        interruptionTask = nil
    }

    private func finish(problem failure: String? = nil) {
        guard var recording else { return }
        let ended = now()
        recording.endGap(at: audio.currentTime, now: ended)
        interruptionTask?.cancel()
        interruptionTask = nil
        audio.stop()
        self.recording = nil
        recording.sidecar.ended = ended
        if let failure { recording.sidecar.problems.append(failure) }
        let stoppedEarly = failure.map { "Recording stopped early. \($0)" }
        problem = stoppedEarly
        do {
            try recording.sidecar.save(for: recording.file)
        } catch {
            problem = [problem, "Could not save recording details. \(error.localizedDescription)"]
                .compactMap { $0 }.joined(separator: " ")
        }
        onFinish?(recording.file, recording.sidecar, stoppedEarly)
    }

    private static let stamp: DateFormatter = {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = "yyyy-MM-dd'T'HH-mm-ss"
        return formatter
    }()
}
