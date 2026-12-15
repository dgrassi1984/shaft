import SHAFTKit
import UIKit
import WatchConnectivity

/// The iPhone end of the Apple Watch app. The watch has no way to the server of its own (no VPN on watchOS, so no
/// tailnet) and no credential: it sends its requests here over WatchConnectivity (SHAFTKit WatchProtocol.swift), and
/// this app answers them with its own pairing (SHAFTKit WatchDesk.swift). Without the iPhone, the Mac does the same
/// through the iCloud mailbox (SHAFTKit MailboxCourier.swift).
///
/// iOS wakes this app in the background for a watch message and gives it a short while: the follow of a `send` runs
/// inside a background task, and a reply that outlasts it still reaches the watch as the usual notification and through
/// `latest`.
@MainActor
final class WatchRelay: NSObject {
    private let model: AppModel
    private let meetings: IOSMeetingRecorder
    private let uploadMeetings: @MainActor () async -> Void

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

    func updateMailboxKey() {
        keyUpdate?.cancel()
        guard WCSession.isSupported() else { return }
        let session = WCSession.default
        guard session.activationState == .activated, session.isPaired else { return }
        let client = model.session?.isDemo == false ? model.session?.store?.client : nil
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
            if session.applicationContext["mailboxKey"] as? Data != encoded {
                var context = session.applicationContext
                context["mailboxKey"] = encoded
                try? session.updateApplicationContext(context)
            }
        }
    }

    private func handle(_ request: WatchRequest, answer: ReplyHandler) {
        guard let client = model.session?.store?.client else {
            answer(.failed("Open SHAFT on your iPhone and pair it first."))
            return
        }
        let task: BackgroundTask?
        if case .send = request { task = BackgroundTask(name: "Watch turn") }
        else { task = nil }
        Task {
            defer { task?.end() }
            if var reply = await WatchDesk.handle(request, client: client,
                                                 language: { VoicePreferences.language(for: $0) },
                                                 answer: { answer($0) }) {
                // A voice of the server's reaches the watch as clips, sentence by sentence after the reply, so it
                // speaks in the same voice as this iPhone and the Mac.
                reply.speechFollows = reply.hasServerVoice && !reply.spoken.isEmpty
                Self.push(.reply(reply), over: .default)
                if reply.speechFollows {
                    await WatchSpeech.clips(for: reply, client: client) { index, audio in
                        Self.push(.clip(WatchSpeechClip(instance: reply.instance, mid: reply.mid, index: index,
                                                        audio: audio)), over: .default)
                    }
                }
            }
        }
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

    /// A reply or receipt to the watch: at once while its app is reachable, else queued for when it is.
    private nonisolated static func push(_ message: Push, over session: WCSession) {
        guard session.activationState == .activated, session.isPaired, session.isWatchAppInstalled else { return }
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

    nonisolated func session(_ session: WCSession, didReceiveMessage message: [String: Any],
                             replyHandler: @escaping ([String: Any]) -> Void) {
        let answer = ReplyHandler(replyHandler)
        guard let request = WatchRequest(message) else {
            answer(.failed("This iPhone app is older than the watch app: update it."))
            return
        }
        Task { @MainActor in self.handle(request, answer: answer) }
    }
}

/// WatchConnectivity's reply handler, carried to the main actor. It is called once, from there.
private struct ReplyHandler: @unchecked Sendable {
    let reply: ([String: Any]) -> Void
    init(_ reply: @escaping ([String: Any]) -> Void) { self.reply = reply }
    func callAsFunction(_ answer: WatchAnswer) { reply(answer.dictionary) }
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
