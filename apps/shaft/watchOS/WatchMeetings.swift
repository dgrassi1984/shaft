import AVFoundation
import Foundation
import Observation
import WatchConnectivity
import WatchKit

/// Records on the watch and keeps each file until the iPhone app confirms it saved it.
@MainActor
@Observable
final class WatchMeetings {
    struct Pending: Identifiable {
        let file: URL
        let started: Date?
        var id: String { file.lastPathComponent }
    }

    /// µ-law in CAF: watchOS has no IMA4 encoder (the recorder refuses it with 'fmt?'), and this too has fixed-size packets
    /// and no index, so a recording cut short stays readable. 16 kHz is what transcription uses; about 1 MB a minute.
    private let capture = DeviceMeetingCapture(
        audio: SystemMeetingAudio(settings: [
            AVFormatIDKey: kAudioFormatULaw, AVSampleRateKey: 16_000, AVNumberOfChannelsKey: 1
        ]),
        folder: DeviceMeetingCapture.folder, device: "Apple Watch")

    var started: Date? { capture.started }
    var starting: Bool { capture.starting }
    var recordingAudio: Bool { starting || started != nil }
    var interrupted: Bool { capture.interrupted }
    var level: Float { capture.level }
    var problem: String? { capture.problem ?? storageProblem }

    private(set) var pending: [Pending] = []
    private var storageProblem: String?
    private var failures: [String: String] = [:]
    private var transfers: [String: WCSessionFileTransfer] = [:]
    private var delivered: Set<String> = []

    init() {
        capture.onStart = { _ in WKInterfaceDevice.current().play(.start) }
        // watchOS lets an app take the microphone back only on screen, so the wrist says the recording stopped for now:
        // raise it, and opening SHAFT goes on recording (`becameActive`).
        capture.onInterruption = { paused in WKInterfaceDevice.current().play(paused ? .notification : .start) }
        capture.onFinish = { [weak self] _, _, _ in
            guard let self else { return }
            WKInterfaceDevice.current().play(capture.problem == nil ? .stop : .failure)
            scan()
        }
    }

    func start(stopping speaker: WatchSpeaker) async {
        guard !recordingAudio else { return }
        speaker.stop()
        await capture.start()
        if started == nil { WKInterfaceDevice.current().play(.failure) }
    }

    func stop() { capture.stop() }

    /// The first launch asks for the microphone, so the first meeting does not open on a permission question. Answered or
    /// put off, it is not asked again at launch: **Record** asks then.
    private(set) var offersMicrophone = AVAudioApplication.shared.recordPermission == .undetermined
        && !FileManager.default.fileExists(atPath: WatchMeetings.microphoneOffered.path)
    private static let microphoneOffered = URL.applicationSupportDirectory.appending(path: "SHAFT/microphone-offered")

    func answerMicrophoneOffer(allow: Bool) async {
        offersMicrophone = false
        let mark = Self.microphoneOffered
        try? FileManager.default.createDirectory(at: mark.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? Data().write(to: mark)
        if allow { _ = await AVAudioApplication.requestRecordPermission() }
    }

    func becameActive() { capture.tryResume() }

    func scan() {
        let folder = DeviceMeetingCapture.folder
        let manager = FileManager.default
        do {
            let files = manager.fileExists(atPath: folder.path)
                ? try manager.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil) : []
            pending = files.filter {
                // contentsOfDirectory resolves /var to /private/var.
                $0.lastPathComponent != capture.file?.lastPathComponent
                    && WatchMeetingTransfer.isAudioName($0.lastPathComponent)
            }.sorted { $0.lastPathComponent > $1.lastPathComponent }.map {
                Pending(file: $0, started: (try? MeetingSidecar.read(for: $0))?.started)
            }
            delivered = Set(pending.filter { manager.fileExists(atPath: marker(for: $0.file).path) }.map(\.id))
            storageProblem = nil
            guard let session = activeSession else { return }
            for transfer in session.outstandingFileTransfers {
                guard let metadata = transfer.file.metadata, let meeting = WatchMeetingTransfer(metadata) else { continue }
                transfers[meeting.name] = transfer
            }
            for item in pending where state(of: item).shouldQueue { queue(item, over: session) }
        } catch {
            storageProblem = "Could not read saved recordings. \(error.localizedDescription)"
        }
    }

    func state(of item: Pending) -> WatchMeetingPending {
        WatchMeetingPending(progress: transfers[item.id]?.progress.fractionCompleted,
                            delivered: delivered.contains(item.id), failure: failures[item.id])
    }

    func canSendAgain(_ item: Pending) -> Bool { transfers[item.id] == nil && activeSession != nil }

    func sendAgain(_ item: Pending) {
        guard canSendAgain(item), let session = activeSession else { return }
        do {
            try removeIfPresent(marker(for: item.file))
            delivered.remove(item.id)
            failures[item.id] = nil
            queue(item, over: session)
        } catch {
            fail(item.id, error.localizedDescription)
        }
    }

    func delete(_ item: Pending) {
        transfers.removeValue(forKey: item.id)?.cancel()
        do {
            try removeIfPresent(item.file)
            try removeIfPresent(MeetingSidecar.url(for: item.file))
            try removeIfPresent(marker(for: item.file))
            failures[item.id] = nil
            delivered.remove(item.id)
            pending.removeAll { $0.id == item.id }
        } catch {
            storageProblem = "Could not delete the recording. \(error.localizedDescription)"
            if FileManager.default.fileExists(atPath: item.file.path) { fail(item.id, error.localizedDescription) }
            else { pending.removeAll { $0.id == item.id } }
        }
    }

    func transferFinished(name: String, error: String?) {
        guard let item = pending.first(where: { $0.id == name }) else { return }
        transfers[name] = nil
        if let error {
            fail(name, error)
            return
        }
        do {
            try Data().write(to: marker(for: item.file), options: .atomic)
            delivered.insert(name)
        } catch {
            fail(name, "Could not mark the recording as delivered. \(error.localizedDescription)")
        }
    }

    func received(_ receipt: WatchMeetingReceipt) {
        guard let item = pending.first(where: { $0.id == receipt.name }) else { return }
        if let error = receipt.error { fail(item.id, error) }
        else { delete(item) }
    }

    private var activeSession: WCSession? {
        guard WCSession.isSupported() else { return nil }
        let session = WCSession.default
        guard session.activationState == .activated, session.isCompanionAppInstalled else { return nil }
        return session
    }

    private func queue(_ item: Pending, over session: WCSession) {
        do {
            let sidecar = try Data(contentsOf: MeetingSidecar.url(for: item.file))
            let metadata = WatchMeetingTransfer(name: item.id, sidecar: sidecar)
            transfers[item.id] = session.transferFile(item.file, metadata: metadata.dictionary)
        } catch {
            fail(item.id, "Could not read recording details. \(error.localizedDescription)")
        }
    }

    private func marker(for file: URL) -> URL { file.appendingPathExtension("delivered") }

    private func removeIfPresent(_ file: URL) throws {
        if FileManager.default.fileExists(atPath: file.path) { try FileManager.default.removeItem(at: file) }
    }

    private func fail(_ name: String, _ message: String) {
        failures[name] = message
        WKInterfaceDevice.current().play(.failure)
    }
}
