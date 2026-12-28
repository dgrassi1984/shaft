import SHAFTKit
import UIKit
import WatchConnectivity

/// The iPhone end of the Apple Watch app. The watch has no way to the server of its own (no VPN on watchOS, so no
/// tailnet) and no credential: it sends its requests here over WatchConnectivity (SHAFTKit WatchProtocol.swift), and
/// this app answers them with its own pairing (SHAFTKit WatchDesk.swift). Without the iPhone, the Mac does the same
/// through the iCloud mailbox (SHAFTKit MailboxCourier.swift).
///
/// iOS wakes this app in the background for a watch message and gives it a short while: the follow of a `send` runs
/// inside a background task. The watch checks its saved turn with `latestTurn` if the reply outlasts that task.
@MainActor
final class WatchRelay: NSObject {
    private let model: AppModel
    private let meetings: IOSMeetingRecorder
    private let uploadMeetings: @MainActor () async -> Void
    private var voiceClips = WatchVoiceClips()
    /// The last utterance's words, for the watch that asks again because they did not reach it.
    private var voiceWords: Task<WatchVoiceAnswer, Never>?
    /// How the last thing said on the watch to each instance was said, until those very words come back to be sent.
    private var mannerListeners: [String: MannerListener] = [:]
    private var lastManner: [String: (text: String, manner: SpokenManner)] = [:]
    private static let pairFirst = "Open SHAFT on your iPhone and pair it first."

    init(model: AppModel, meetings: IOSMeetingRecorder, uploadMeetings: @escaping @MainActor () async -> Void) {
        self.model = model
        self.meetings = meetings
        self.uploadMeetings = uploadMeetings
    }

    /// Activate the session at launch, so a message that woke the app in the background is delivered.
    func start() {
        guard WCSession.isSupported() else { return }
        WCSession.default.delegate = self
        WCSession.default.activate()
    }

    private var keyUpdate: Task<Void, Never>?
    // A check after iOS ends this process must be able to render the clips again.
    private var renderedMids: [String] = []

    func updateMailboxKey() {
        keyUpdate?.cancel()
        guard WCSession.isSupported() else { return }
        let session = WCSession.default
        guard session.activationState == .activated, session.isPaired else { return }
        let client = model.session?.isDemo == false ? model.session?.store?.client : nil
        let receiptPairing = client?.credential.device ?? ""
        keyUpdate = Task {
            let key: MailboxKey?
            do {
                key = try await client?.mailboxKey()
            } catch let error as APIError where error.isUnpaired || error.status == 404 {
                key = nil
            } catch {
                return
            }
            guard !Task.isCancelled else { return }
            let encoded = key.flatMap { try? JSONEncoder().encode($0) } ?? Data()
            if session.applicationContext["mailboxKey"] as? Data != encoded
                || session.applicationContext["receiptPairing"] as? String != receiptPairing {
                var context = session.applicationContext
                context["mailboxKey"] = encoded
                context["receiptPairing"] = receiptPairing
                try? session.updateApplicationContext(context)
            }
        }
    }

    private func handle(_ request: WatchRequest, answer: ReplyHandler) {
        guard let client = model.session?.store?.client else {
            answer(.failed(Self.pairFirst))
            return
        }
        let demo = model.session?.isDemo == true
        if case .receipt = request, demo {
            answer(WatchAnswer())
            return
        }
        let task: BackgroundTask?
        switch request {
        case .instances: task = nil
        case .send, .latest, .latestTurn, .receipt: task = BackgroundTask(name: "Watch turn")
        }
        Task {
            defer { task?.end() }
            var clips: WatchReplyPayload?
            if var reply = await WatchDesk.handle(request, client: client,
                                                 language: { VoicePreferences.language(for: $0) },
                                                 manner: { instance, text in
                                                     let last = self.lastManner.removeValue(forKey: instance)
                                                     return last?.text == text ? last?.manner.fitted(to: text) : nil
                                                 },
                                                 answer: { value in
                var value = value
                if var reply = value.reply {
                    if demo { reply.cid = nil; reply.k = nil }
                    reply = reply.fittingMessage()
                    if case .latestTurn = request, self.prepareClips(&reply) { clips = reply }
                    value.reply = reply
                }
                answer(value)
            }) {
                if demo { reply.cid = nil; reply.k = nil }
                reply = reply.fittingMessage()
                if prepareClips(&reply) { clips = reply }
                Self.push(.reply(reply), over: .default)
            }
            if let clips { await Self.sendClips(of: clips, client: client) }
        }
    }

    private func handle(_ part: WatchVoicePart, answer: ReplyHandler) {
        guard model.session?.isDemo == false, let client = model.session?.store?.client else {
            voiceClips = WatchVoiceClips()
            answer(WatchVoiceAnswer(error: Self.pairFirst))
            return
        }
        let taken = voiceClips.take(part, at: Date())
        if case .refused(let error) = taken {
            answer(WatchVoiceAnswer(error: error))
            return
        }
        if taken == .again, let voiceWords {
            Task { answer(await voiceWords.value) }
            return
        }
        if part.index == 0 {
            lastManner[part.instance] = nil
            Task { await client.warmTranscription() }
            if client.knownVoices(part.instance) == nil { Task { _ = await client.voices(part.instance, within: .seconds(5)) } }
        }
        guard case .whole(let pcm) = taken else {
            answer(WatchVoiceAnswer())
            return
        }

        let background = BackgroundTask(name: "Watch transcription")
        let instance = part.instance
        let transcribe = Task { @MainActor () -> WatchVoiceAnswer in
            defer {
                background.onExpiration = nil
                background.end()
            }
            let late = WatchVoiceAnswer(error: "Your iPhone ran out of time.")
            guard !Task.isCancelled else { return late }
            var clip = DictationClip()
            let samples = pcm.withUnsafeBytes { bytes in
                stride(from: 0, to: bytes.count, by: 2).map {
                    Int16(littleEndian: bytes.loadUnaligned(fromByteOffset: $0, as: Int16.self))
                }
            }
            clip.append(int16: samples)
            guard let wav = clip.wavData() else {
                answer(WatchVoiceAnswer(text: ""))
                return WatchVoiceAnswer(text: "")
            }
            let result: WatchVoiceAnswer
            do {
                let text = try await client.transcribe(clip: wav, language: VoicePreferences.language(for: instance),
                                                       instance: instance)
                let listener = mannerListeners[instance] ?? MannerListener()
                mannerListeners[instance] = listener
                listener.enable(client.hearsManner(instance))
                if !part.over, let manner = await Task.detached(operation: { listener.manner(of: samples, saying: text) }).value {
                    lastManner[instance] = (text, manner)
                }
                result = WatchVoiceAnswer(text: text)
            } catch let error as APIError where error.isUnpaired {
                result = WatchVoiceAnswer(error: Self.pairFirst)
            } catch APIError.server(_, let error) {
                result = WatchVoiceAnswer(error: error.message)
            } catch {
                result = WatchVoiceAnswer(error: "Could not transcribe the watch recording.")
            }
            // Expiration already answered if it cancelled this task.
            guard !Task.isCancelled else { return late }
            answer(result)
            return result
        }
        voiceWords = transcribe
        background.onExpiration = {
            transcribe.cancel()
            answer(WatchVoiceAnswer(error: "Your iPhone ran out of time."))
        }
    }

    /// Both a recovered reply and a push advertise the same clips, but only the first starts rendering.
    private func prepareClips(_ reply: inout WatchReplyPayload) -> Bool {
        reply.speechFollows = reply.hasServerVoice && !reply.spoken.isEmpty
        guard reply.speechFollows, WatchTurnRecovery.firstDelivery(reply.mid, seen: &renderedMids) else { return false }
        return true
    }

    /// The reply's sentences in the server voice, each pushed as it is made. When iOS ends the app's background time
    /// first, the sentences not yet made go as empty clips, so the watch says them in its own voice at once instead of
    /// waiting for clips that will not come.
    private static func sendClips(of reply: WatchReplyPayload, client: APIClient) async {
        let task = BackgroundTask(name: "Watch speech")
        defer { task.end() }
        let next = ClipProgress()
        let render = Task { @MainActor in
            await WatchSpeech.clips(for: reply, client: client) { index, audio in
                guard !Task.isCancelled else { return false }
                push(.clip(WatchSpeechClip(instance: reply.instance, mid: reply.mid, index: index, audio: audio)),
                     over: .default)
                next.index = index + 1
                return true
            }
        }
        let giveUp: @MainActor @Sendable () -> Void = {
            render.cancel()
            for index in next.index..<max(next.index, reply.spoken.count) {
                push(.clip(WatchSpeechClip(instance: reply.instance, mid: reply.mid, index: index, audio: Data())),
                     over: .default)
            }
            next.index = reply.spoken.count
        }
        // The main-actor render task cannot start until this method suspends.
        task.onExpiration = giveUp
        await render.value
        task.onExpiration = nil
        if next.index < reply.spoken.count { giveUp() }
    }

    private enum Push: Sendable {
        case reply(WatchReplyPayload)
        case clip(WatchSpeechClip)
        case receipt(WatchMeetingReceipt)

        var dictionary: [String: Any] {
            switch self {
            case .reply(let reply): reply.dictionary
            case .clip(let clip): clip.dictionary
            case .receipt(let receipt): receipt.dictionary
            }
        }
    }

    /// A reply or receipt to the watch: at once while its app is reachable, else queued for when it is. A clip too big
    /// for a message (WatchConnectivity refuses one over 64 KB, queued or not) goes as a file.
    private nonisolated static func push(_ message: Push, over session: WCSession) {
        guard session.activationState == .activated, session.isPaired, session.isWatchAppInstalled else { return }
        if case .clip(let clip) = message, !clip.fitsAMessage {
            sendFile(clip, over: session)
            return
        }
        if session.isReachable {
            // Called on WatchConnectivity's queue: @Sendable, never a main-actor closure (Swift 6 traps on that).
            session.sendMessage(message.dictionary, replyHandler: nil) { @Sendable _ in
                // It went out of reach meanwhile: queue it instead.
                WCSession.default.transferUserInfo(message.dictionary)
            }
        } else {
            session.transferUserInfo(message.dictionary)
        }
    }
}

extension WatchRelay {
    /// Clips sent as files wait here until WatchConnectivity has carried them; an hour later they go.
    private nonisolated static var clipFolder: URL {
        FileManager.default.temporaryDirectory.appending(path: "watch-speech", directoryHint: .isDirectory)
    }

    private nonisolated static func sendFile(_ clip: WatchSpeechClip, over session: WCSession) {
        let folder = clipFolder
        let files = (try? FileManager.default.contentsOfDirectory(at: folder,
                                                                  includingPropertiesForKeys: [.contentModificationDateKey])) ?? []
        for file in files {
            let date = (try? file.resourceValues(forKeys: [.contentModificationDateKey]))?.contentModificationDate
            if let date, -date.timeIntervalSinceNow > 3600 { try? FileManager.default.removeItem(at: file) }
        }
        let url = folder.appending(path: UUID().uuidString + ".m4a")
        do {
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            try clip.audio.write(to: url)
        } catch {
            // The watch says this sentence in its own voice.
            var empty = clip
            empty.audio = Data()
            push(.clip(empty), over: session)
            return
        }
        session.transferFile(url, metadata: clip.fileMetadata)
    }
}

extension WatchRelay: WCSessionDelegate {
    nonisolated func session(_ session: WCSession, activationDidCompleteWith activationState: WCSessionActivationState,
                             error: (any Error)?) {
        if activationState == .activated { Task { @MainActor in self.updateMailboxKey() } }
    }

    nonisolated func sessionDidBecomeInactive(_ session: WCSession) {}

    /// The operator switched watches: activate again for the new one.
    nonisolated func sessionDidDeactivate(_ session: WCSession) {
        session.activate()
    }

    nonisolated func session(_ session: WCSession, didReceive file: WCSessionFile) {
        guard let metadata = file.metadata, let transfer = WatchMeetingTransfer(metadata) else { return }
        do {
            // WatchConnectivity removes its temporary file as soon as this callback returns.
            try WatchMeetingInbox.accept(file.fileURL, transfer: transfer, into: meetings.folder)
        } catch {
            Self.push(.receipt(.init(name: transfer.name, error: error.localizedDescription)), over: session)
            return
        }
        Self.push(.receipt(.init(name: transfer.name)), over: session)
        Task { @MainActor in await self.uploadMeetings() }
    }

    /// The watch's conversation lost its sound: kept in the interaction log, when that is on.
    nonisolated func session(_ session: WCSession, didReceiveUserInfo userInfo: [String: Any]) {
        guard let report = WatchSoundReport(userInfo) else { return }
        UXLog.shared.record(.notice, "watch_sound", ms: report.openMs, surface: .iphone, [
            "loss": .word(report.loss.word), "code": .int(report.code), "tries": .int(report.tries),
            "echo_cancelled": .flag(report.echoCancelled), "rate": .int(report.rate), "paused": .flag(report.paused),
        ])
    }

    nonisolated func session(_ session: WCSession, didReceiveMessage message: [String: Any],
                             replyHandler: @escaping ([String: Any]) -> Void) {
        let answer = ReplyHandler(replyHandler)
        if let part = WatchVoicePart(message) {
            Task { @MainActor in self.handle(part, answer: answer) }
            return
        }
        guard let request = WatchRequest(message) else {
            answer(.failed(WatchAnswer.olderPhone))
            return
        }
        Task { @MainActor in self.handle(request, answer: answer) }
    }
}

private extension WatchSoundRecovery.Loss {
    var word: UXWord {
        switch self {
        case .stopped: "stopped"
        case .silent: "silent"
        case .interrupted: "interrupted"
        case .reset: "reset"
        case .failed: "failed"
        }
    }
}

/// The next sentence of a reply whose clip has not gone to the watch yet.
@MainActor
private final class ClipProgress {
    var index = 0
}

/// WatchConnectivity's reply handler, carried to the main actor. It is called once, from there.
private struct ReplyHandler: @unchecked Sendable {
    let reply: ([String: Any]) -> Void
    init(_ reply: @escaping ([String: Any]) -> Void) { self.reply = reply }
    func callAsFunction(_ answer: WatchAnswer) { reply(answer.dictionary) }
    func callAsFunction(_ answer: WatchVoiceAnswer) { reply(answer.dictionary) }
}

/// Time to finish a watch turn after iOS woke the app in the background for it.
@MainActor
final class BackgroundTask {
    private var id: UIBackgroundTaskIdentifier = .invalid
    var onExpiration: (@MainActor @Sendable () -> Void)?

    init(name: String) {
        id = UIApplication.shared.beginBackgroundTask(withName: name) { @Sendable [weak self] in
            Task { @MainActor in
                self?.onExpiration?()
                self?.end()
            }
        }
    }

    func end() {
        guard id != .invalid else { return }
        UIApplication.shared.endBackgroundTask(id)
        id = .invalid
    }
}
