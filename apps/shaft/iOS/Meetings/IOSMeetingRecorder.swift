import AVFoundation
import Foundation
import Observation
import SHAFTKit
import UserNotifications

@MainActor
protocol IOSMeetingActivity: AnyObject {
    func setInterrupted(_ interrupted: Bool)
    func end(at date: Date, problem: String?)
    /// Returns once every update so far has reached the system.
    func settle() async
}

@MainActor
@Observable
final class IOSMeetingRecorder {
    var starting: Bool { capture.starting }
    var problem: String? { claimProblem ?? capture.problem }
    /// A recording stopped early and the operator has not opened Meetings since: the chat keeps a banner for it.
    private(set) var problemUnseen = false
    private var claimProblem: String?
    var started: Date? { capture.started }
    var interrupted: Bool { capture.interrupted }
    var inputs: [MeetingInput] { capture.inputs }
    var currentInput: MeetingInput? { capture.currentInput }
    var inputChoiceProblem: String? { capture.inputChoiceProblem }
    /// The microphone's level while recording (0–1), polled by the meter.
    var level: Float { capture.level }
    var question: MeetingEndQuestion? { capture.question }
    var stoppedBecause: MeetingEndReason? { capture.stoppedBecause }

    private(set) var uploader: MeetingUploader?
    private(set) var uploadProblem: String?
    private(set) var lastSent: String?
    private(set) var damagedRecordings: [URL] = []

    /// Recordings are IMA4 in CAF, which survives the app being ended mid-recording; .m4a files from older builds
    /// are still sent.
    static let recordingExtension = DeviceMeetingCapture.recordingExtension
    static let audioExtensions: Set<String> = ["caf", "m4a"]
    static let recordingSettings: [String: Any] = [
        AVFormatIDKey: kAudioFormatAppleIMA4, AVSampleRateKey: 24_000, AVNumberOfChannelsKey: 1
    ]

    @ObservationIgnored private let capture: DeviceMeetingCapture
    @ObservationIgnored private let audioUse: IOSAudioUse
    nonisolated static let folder = DeviceMeetingCapture.folder
    @ObservationIgnored let folder: URL
    @ObservationIgnored private let now: @MainActor () -> Date
    @ObservationIgnored private let device: @MainActor () -> String
    @ObservationIgnored private let notify: @MainActor (String) -> Void
    @ObservationIgnored private let notifyQuestion: @MainActor (MeetingEndQuestion?, Date?) -> Void
    @ObservationIgnored private let notifyStopped: @MainActor (MeetingEndReason) -> Void
    @ObservationIgnored private var questionNotified = false
    @ObservationIgnored private var activity: (any IOSMeetingActivity)?
    /// The activity just ended, until its end has reached the system.
    @ObservationIgnored private var endingActivity: (any IOSMeetingActivity)?
    @ObservationIgnored private var client: APIClient?
    @ObservationIgnored private let transfer: MeetingTransfer?
    /// Asks iOS for time to run until the closure it returns is called: an upload pass may go on after the app left the
    /// screen, or start without it.
    @ObservationIgnored private let holdAwake: @MainActor () -> (@MainActor () -> Void)
    @ObservationIgnored private var foreground = false
    @ObservationIgnored private var scanRequested = false
    @ObservationIgnored private(set) var uploadTask: Task<Void, Never>?
    /// Ends the time asked for with `holdAwake`.
    @ObservationIgnored private var release: (@MainActor () -> Void)?

    init(audio: any IOSMeetingAudio, audioUse: IOSAudioUse,
         folder: URL = IOSMeetingRecorder.folder,
         now: @escaping @MainActor () -> Date = { Date() }, device: @escaping @MainActor () -> String,
         interruptionLimit: Duration = .seconds(3 * 3600), retryInterval: Duration = .seconds(1),
         transfer: MeetingTransfer? = nil, holdAwake: @escaping @MainActor () -> (@MainActor () -> Void) = { {} },
         notify: @escaping @MainActor (String) -> Void = IOSMeetingRecorder.postNotification,
         startActivity: @escaping @MainActor (Date) -> (any IOSMeetingActivity)? = { _ in nil },
         defaults: UserDefaults = .standard,
         notifyQuestion: @escaping @MainActor (MeetingEndQuestion?, Date?) -> Void = IOSMeetingRecorder.postQuestionNotification,
         notifyStopped: @escaping @MainActor (MeetingEndReason) -> Void = IOSMeetingRecorder.postStoppedNotification) {
        self.notify = notify
        self.notifyQuestion = notifyQuestion
        self.notifyStopped = notifyStopped
        self.transfer = transfer
        self.holdAwake = holdAwake
        self.audioUse = audioUse
        self.folder = folder
        self.now = now
        self.device = device
        capture = DeviceMeetingCapture(audio: audio, folder: folder, now: now,
                                       interruptionLimit: interruptionLimit, retryInterval: retryInterval,
                                       defaults: defaults)
        capture.onStart = { [weak self] date in self?.activity = startActivity(date) }
        capture.onInterruption = { [weak self] in self?.activity?.setInterrupted($0) }
        capture.onQuestion = { [weak self] in self?.questionChanged($0) }
        capture.onFinish = { [weak self] _, sidecar, problem in
            self?.finished(sidecar, problem: problem)
        }
    }

    func start() async {
        guard started == nil, !starting else { return }
        guard audioUse.claim(.meeting) else {
            claimProblem = switch audioUse.owner {
            case .readAloud: "Read-aloud is still stopping. Tap Record again in a moment."
            case .dictation: "Stop dictating before recording a meeting."
            default: "End voice mode before recording a meeting."
            }
            return
        }
        claimProblem = nil
        problemUnseen = false
        await capture.start()
        if started == nil { audioUse.release(.meeting) }
    }

    func stop() { capture.stop() }

    func chooseInput(_ id: String) { capture.chooseInput(id) }

    func keepRecording() { capture.keepRecording() }

    /// Keep or Stop pressed in the notification.
    func answer(_ answer: MeetingEndNotification.Answer) {
        guard answer.fits(recording: started, question: question) else { return }
        if answer.action == .keep { keepRecording() } else { stop() }
    }

    func sampleWatch(at date: Date? = nil) { capture.sampleWatch(at: date) }

    /// The question is a notification while SHAFT is off screen, also when it was first asked on screen and nobody
    /// answered before the iPhone locked.
    private func questionChanged(_ question: MeetingEndQuestion?) {
        if let question, !foreground {
            questionNotified = true
            notifyQuestion(question, started)
        } else if questionNotified {
            questionNotified = false
            notifyQuestion(nil, nil)
        }
    }

    private func finished(_ sidecar: MeetingSidecar, problem stoppedEarly: String?) {
        audioUse.release(.meeting)
        activity?.end(at: sidecar.ended ?? now(), problem: stoppedEarly)
        endingActivity = activity
        activity = nil
        if let stoppedEarly {
            problemUnseen = true
            if !foreground { notify(stoppedEarly) }
        } else if let reason = capture.stoppedBecause, !foreground {
            notifyStopped(reason)
        }
        if client == nil { uploadProblem = "Pair with SHAFT to send this recording." }
        requestUpload()
    }

    /// Delete a recording that holds no readable audio, with its sidecar (the operator chose to, in Meetings).
    func deleteDamaged(_ file: URL) {
        guard damagedRecordings.contains(file) else { return }
        try? FileManager.default.removeItem(at: file)
        try? FileManager.default.removeItem(at: MeetingSidecar.url(for: file))
        damagedRecordings.removeAll { $0 == file }
    }

    /// Wait until the Lock Screen shows the recording ended (Stop from a Live Activity or Siri).
    func settleActivity() async {
        await endingActivity?.settle()
        endingActivity = nil
    }

    /// Meetings was opened: the chat's banner about a recording that stopped early goes.
    func markProblemSeen() {
        problemUnseen = false
    }

    /// Said on the lock screen when the recording stopped early with the app in the background.
    static func postNotification(_ problem: String) {
        let content = UNMutableNotificationContent()
        content.title = "Meeting recording stopped"
        content.body = problem
        content.sound = .default
        UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: "meeting-stopped-" + UUID().uuidString,
                                                                     content: content, trigger: nil))
    }

    /// Asks on the lock screen when a recording question appears in the background; nil removes it.
    static func postQuestionNotification(_ question: MeetingEndQuestion?, recording: Date?) {
        let center = UNUserNotificationCenter.current()
        let id = MeetingEndNotification.requestIdentifier
        guard let question, let recording else {
            center.removePendingNotificationRequests(withIdentifiers: [id])
            center.removeDeliveredNotifications(withIdentifiers: [id])
            return
        }
        center.add(UNNotificationRequest(identifier: id, content: MeetingEndNotification.content(for: question, recording: recording),
                                         trigger: nil))
    }

    /// Said on the lock screen when the longest recording limit stopped and saved the recording in the background.
    static func postStoppedNotification(_ reason: MeetingEndReason) {
        UNUserNotificationCenter.current().add(UNNotificationRequest(
            identifier: "meeting-stopped-" + UUID().uuidString,
            content: MeetingEndNotification.stoppedContent(), trigger: nil))
    }

    /// Leaving the screen stops nothing: the app goes on for a short while, then iOS sends the rest (MeetingTransfer).
    /// Back on screen, a pass that waits for iOS or for its next try starts again: it asks the server what it has, so the
    /// bar says what is there, and sends the rest itself.
    func updateUploadContext(foreground: Bool, client: APIClient?) {
        let returned = foreground && !self.foreground
        let left = !foreground && self.foreground
        self.foreground = foreground
        if returned || (left && question != nil) { questionChanged(question) }
        transfer?.active = foreground
        if returned { capture.tryResume() }
        let changed = use(client)
        guard changed || returned else { return }
        if returned, let uploadTask {
            if transfer?.waitsForSystem == true || uploader?.waiting == true { uploadTask.cancel() }
            // The time asked for may have run out in the background; the pass needs it again when the app leaves.
            release?()
            release = holdAwake()
        }
        requestUpload()
    }

    /// Send what is saved, and return when nothing is left to do: a recording came from the watch, or iOS finished
    /// sending chunks. Either can start the app with no scene to give it its client.
    func upload(client: APIClient) async {
        _ = use(client)
        requestUpload()
        while let pass = uploadTask { await pass.value }
    }

    /// Another client is another pairing: what is on its way to the old one stops. True when it changed.
    private func use(_ client: APIClient?) -> Bool {
        guard self.client !== client else { return false }
        if self.client != nil {
            scanRequested = false
            uploadTask?.cancel()
            if let transfer { Task { await transfer.cancelAll() } }
        }
        self.client = client
        return true
    }

    private func requestUpload() {
        scanRequested = true
        guard uploadTask == nil else { return }
        uploadTask = Task {
            release?()      // asked for already when the app came back before this task ran
            release = holdAwake()
            transfer?.passStarted()
            defer {
                uploadTask = nil
                release?()
                release = nil
                if scanRequested { requestUpload() }
            }
            // Also with nothing to send or no pairing: what iOS still has may carry a forgotten pairing's credential.
            if let transfer, transfer.active { await transfer.cancelAll() }
            while scanRequested, !Task.isCancelled {
                scanRequested = false
                await sendPending(client)
            }
        }
    }

    private func sendPending(_ client: APIClient?) async {
        let manager = FileManager.default
        guard manager.fileExists(atPath: folder.path) else {
            damagedRecordings = []
            return
        }
        do {
            let files = try manager.contentsOfDirectory(at: folder, includingPropertiesForKeys: [.creationDateKey])
                .filter { Self.audioExtensions.contains($0.pathExtension) }
                .sorted { $0.lastPathComponent < $1.lastPathComponent }
            try? MeetingUploader.pruneUploaded(in: folder)
            if client != nil { uploadProblem = nil }
            var damaged: [URL] = []
            var pending: [(URL, MeetingSidecar)] = []
            for file in files {
                try Task.checkCancellation()
                // contentsOfDirectory resolves /var to /private/var.
                guard file.lastPathComponent != capture.file?.lastPathComponent else { continue }
                guard manager.fileExists(atPath: file.path) else {
                    // pruneUploaded owns the audio and upload record. The app owns the sidecar.
                    try? manager.removeItem(at: MeetingSidecar.url(for: file))
                    continue
                }
                guard let sidecar = try finishedSidecar(for: file) else {
                    damaged.append(file)
                    continue
                }
                pending.append((file, sidecar))
            }
            damagedRecordings = damaged
            if let client {
                for (file, sidecar) in pending {
                    try Task.checkCancellation()
                    await send(file, sidecar: sidecar, client: client)
                }
            }
        } catch where !Task.isCancelled {
            uploadProblem = "Could not read saved recordings. \(error.localizedDescription)"
        } catch {
            // The next pass resumes from the uploader's saved chunk indices.
        }
    }

    private func finishedSidecar(for file: URL) throws -> MeetingSidecar? {
        let existing = try? MeetingSidecar.read(for: file)
        if let existing, existing.ended != nil { return existing }
        try? MeetingFiles.trimPartialPacket(of: file)
        guard let duration = try? Self.playableDuration(of: file) else { return nil }
        let dates = try? file.resourceValues(forKeys: [.creationDateKey])
        let started = existing?.started ?? dates?.creationDate ?? now()
        var recovered = existing ?? MeetingSidecar(started: started, mode: "inperson", inputDevice: "Microphone")
        recovered.ended = started.addingTimeInterval(duration)
        recovered.duration = duration
        recovered.problems.append("The app stopped before the recording ended.")
        try recovered.save(for: file)
        return recovered
    }

    private static func playableDuration(of file: URL) throws -> TimeInterval? {
        let audio = try AVAudioFile(forReading: file)
        let duration = Double(audio.length) / audio.processingFormat.sampleRate
        guard duration.isFinite, duration > 0,
              let buffer = AVAudioPCMBuffer(pcmFormat: audio.processingFormat, frameCapacity: 1024) else { return nil }
        try audio.read(into: buffer)
        guard buffer.frameLength > 0 else { return nil }
        audio.framePosition = max(0, audio.length - 1024)
        try audio.read(into: buffer)
        return buffer.frameLength > 0 ? duration : nil
    }

    private func send(_ file: URL, sidecar: MeetingSidecar, client: APIClient) async {
        let started = sidecar.started
        let uploader = MeetingUploader(client: client, audioURL: file, transfer: transfer)
        self.uploader = uploader
        defer { self.uploader = nil }
        let aliases = try? await client.meetingAccountAliases()
        guard !Task.isCancelled else { return }
        let account = aliases?.count == 1 ? aliases?.first : nil
        let create = MeetingCreate(title: "",  // the server names it from the calendar, else by date
                                   mode: "inperson", started: started, ended: sidecar.ended,
                                   device: sidecar.device ?? device(), ext: file.pathExtension, account: account)
        do {
            try await uploader.upload(create, sidecarJSON: Data(contentsOf: MeetingSidecar.url(for: file)))
        } catch {
            uploadProblem = "Could not read recording details. \(error.localizedDescription)"
            return
        }
        switch uploader.state {
        case .done(let id): lastSent = id
        case .failed(let message): uploadProblem = "Recording saved. Upload failed. \(message)"
        default: break
        }
    }
}
