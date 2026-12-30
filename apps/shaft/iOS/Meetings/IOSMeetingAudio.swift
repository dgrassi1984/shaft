import AVFoundation
#if os(watchOS)
import WatchKit
#else
import UIKit
#endif

struct MeetingInput: Identifiable, Hashable, Sendable {
    let id: String
    let name: String
}

enum IOSMeetingAudioEvent: Sendable {
    case interrupted
    case interruptionEnded(shouldResume: Bool)
    case routeChanged(disconnected: Bool, recording: Bool)
    case failed(String)
}

@MainActor
protocol IOSMeetingAudio: AnyObject {
    var onEvent: ((IOSMeetingAudioEvent) -> Void)? { get set }
    var currentTime: TimeInterval { get }
    /// The microphone's level now, 0 (silence or below −60 dBFS) to 1 (full scale).
    var level: Float { get }
    /// The microphone's raw average power in dBFS.
    var decibels: Float { get }
    var inputs: [MeetingInput] { get }
    var currentInput: MeetingInput? { get }
    func select(_ id: String) throws
    func requestPermission() async -> Bool
    func start(at url: URL) throws -> String
    func pause()
    func resume() throws -> Bool
    func stop()
}

@MainActor
final class SystemMeetingAudio: NSObject, IOSMeetingAudio, AVAudioRecorderDelegate {
    var onEvent: ((IOSMeetingAudioEvent) -> Void)?
    private let session = AVAudioSession.sharedInstance()
    private var recorder: AVAudioRecorder?
    var currentTime: TimeInterval { recorder?.currentTime ?? 0 }
    var decibels: Float {
        guard let recorder, recorder.isRecording else { return -160 }
        recorder.updateMeters()
        return recorder.averagePower(forChannel: 0)
    }
    var level: Float {
        max(0, min(1, (decibels + 60) / 60))
    }
    var inputs: [MeetingInput] {
        #if os(watchOS)
        []
        #else
        (session.availableInputs ?? []).map { MeetingInput(id: $0.uid, name: $0.portName) }
        #endif
    }

    var currentInput: MeetingInput? {
        session.currentRoute.inputs.first.map { MeetingInput(id: $0.uid, name: $0.portName) }
    }

    private var previousCategory: (AVAudioSession.Category, AVAudioSession.Mode, AVAudioSession.CategoryOptions)?

    private let settings: [String: Any]

    init(settings: [String: Any]) {
        self.settings = settings
        super.init()
        NotificationCenter.default.addObserver(self, selector: #selector(interruption(_:)),
                                               name: AVAudioSession.interruptionNotification, object: nil)
        NotificationCenter.default.addObserver(self, selector: #selector(mediaServicesReset(_:)),
                                               name: AVAudioSession.mediaServicesWereResetNotification, object: nil)
        NotificationCenter.default.addObserver(self, selector: #selector(routeChanged(_:)),
                                               name: AVAudioSession.routeChangeNotification, object: nil)
    }

    func requestPermission() async -> Bool {
        await AVAudioApplication.requestRecordPermission()
    }

    func start(at url: URL) throws -> String {
        #if os(watchOS)
        let inBackground = WKApplication.shared().applicationState == .background
        #else
        let inBackground = UIApplication.shared.applicationState == .background
        #endif
        guard !inBackground else { throw CaptureError.background }
        previousCategory = (session.category, session.mode, session.categoryOptions)
        try session.setCategory(.record, mode: .measurement)
        try session.setActive(true)
        // IMA4 in CAF: fixed-size packets and no index written at the end, so audio stays readable up to its last
        // packet if the system ends the app. AAC in .m4a is unreadable without the index written on close
        // (2026-11-26: "Recording damaged").
        let audio = try AVAudioRecorder(url: url, settings: settings)
        audio.delegate = self
        audio.isMeteringEnabled = true
        recorder = audio
        guard audio.record() else { throw CaptureError.startFailed }
        return currentInput?.name ?? "Microphone"
    }

    func select(_ id: String) throws {
        #if os(watchOS)
        throw CaptureError.inputUnavailable
        #else
        guard recorder != nil, let port = session.availableInputs?.first(where: { $0.uid == id }) else {
            throw CaptureError.inputUnavailable
        }
        // The recorder keeps its open file. If the change stops it, that is a failure: `record()` on a finished recorder
        // starts the file again and would erase the meeting.
        try session.setPreferredInput(port)
        #endif
    }

    func pause() { recorder?.pause() }

    func resume() throws -> Bool {
        try session.setActive(true)
        return recorder?.record() == true
    }

    func stop() {
        recorder?.delegate = nil
        recorder?.stop()
        recorder = nil
        if let (category, mode, options) = previousCategory {
            previousCategory = nil
            #if !os(watchOS)
            try? session.setPreferredInput(nil)
            #endif
            try? session.setActive(false, options: .notifyOthersOnDeactivation)
            try? session.setCategory(category, mode: mode, options: options)
        }
    }

    @objc private nonisolated func interruption(_ notification: Notification) {
        guard let raw = notification.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt,
              let type = AVAudioSession.InterruptionType(rawValue: raw) else { return }
        let options = notification.userInfo?[AVAudioSessionInterruptionOptionKey] as? UInt ?? 0
        let shouldResume = AVAudioSession.InterruptionOptions(rawValue: options).contains(.shouldResume)
        let event: IOSMeetingAudioEvent
        switch type {
        case .began: event = .interrupted
        case .ended: event = .interruptionEnded(shouldResume: shouldResume)
        @unknown default: return
        }
        Task { @MainActor [weak self] in self?.onEvent?(event) }
    }

    @objc private nonisolated func routeChanged(_ notification: Notification) {
        guard let raw = notification.userInfo?[AVAudioSessionRouteChangeReasonKey] as? UInt,
              let reason = AVAudioSession.RouteChangeReason(rawValue: raw), reason != .categoryChange else { return }
        let disconnected = reason == .oldDeviceUnavailable
        Task { @MainActor [weak self] in
            guard let self, let recorder else { return }
            // The recorder can be between two inputs for a moment: only one that stays stopped has stopped.
            if !recorder.isRecording {
                try? await Task.sleep(for: .seconds(1))
                guard self.recorder === recorder else { return }
            }
            onEvent?(.routeChanged(disconnected: disconnected, recording: recorder.isRecording))
        }
    }

    @objc private nonisolated func mediaServicesReset(_: Notification) {
        Task { @MainActor [weak self] in self?.onEvent?(.failed("The audio service restarted.")) }
    }

    nonisolated func audioRecorderDidFinishRecording(_ recorder: AVAudioRecorder, successfully flag: Bool) {
        reportFailure(recorder, flag ? "The microphone stopped recording unexpectedly."
                                    : "The microphone could not finish recording.")
    }

    nonisolated func audioRecorderEncodeErrorDidOccur(_ recorder: AVAudioRecorder, error: (any Error)?) {
        reportFailure(recorder, error?.localizedDescription ?? "The recording could not be encoded.")
    }

    private nonisolated func reportFailure(_ recorder: AVAudioRecorder, _ problem: String) {
        let id = ObjectIdentifier(recorder)
        Task { @MainActor [weak self] in
            guard let self, let current = self.recorder, ObjectIdentifier(current) == id else { return }
            onEvent?(.failed(problem))
        }
    }

    private enum CaptureError: LocalizedError {
        case background
        case startFailed
        case inputUnavailable

        var errorDescription: String? {
            switch self {
            case .background: "Bring SHAFT to the foreground to record."
            case .startFailed: "The microphone could not start recording."
            case .inputUnavailable: "That microphone is no longer available."
            }
        }
    }
}
