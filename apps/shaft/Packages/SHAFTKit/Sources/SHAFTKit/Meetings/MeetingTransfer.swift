import Foundation

/// Sends a recording's chunks through a background `URLSession`: the system keeps sending them while the app is
/// suspended, or after it ended the app, and wakes the app when they are through. The uploader then finishes the
/// meeting. Swiping SHAFT away in the app switcher cancels them: the next launch sends what is missing.
///
/// The system may put off what it was given for hours, and when a connection dies it tries again when it sees fit, a
/// minute to half an hour later, without telling the app, also with the app on screen: the bar stood still at 14 chunks of
/// 15 with nothing on its way (2026-12-22). So the uploader sends the chunks itself while the app is on screen and for the
/// short while iOS lets it run after that (`sendsDirectly`), and leaves only the rest here; back on screen it takes them
/// back (`cancelAll`). Background sessions follow redirects without asking: the server has no such answer for a chunk.
@MainActor
public final class MeetingTransfer: NSObject {
    /// The app is on screen. Leaving it, the app goes on sending by itself for `directTime`.
    public var active = false {
        didSet { if oldValue, !active { passStarted() } }
    }

    private let folder: URL
    private let directTime: Duration
    var directNow: () -> ContinuousClock.Instant = { ContinuousClock.now }
    private var directUntil = ContinuousClock.now
    private var batch: Batch?
    private var bodies: [Int: Data] = [:]
    private var eventsDelivered = false
    private var waitingForEvents: CheckedContinuation<Void, Never>?
    private let configuration: URLSessionConfiguration
    private lazy var session = URLSession(configuration: configuration, delegate: self, delegateQueue: .main)

    /// The chunks one `send` waits for.
    private struct Batch {
        let meeting: String
        /// Each chunk not yet there, and the attempt whose end counts: an earlier one, cancelled, may still report.
        var waiting: [Int: String]
        var outcomes: [(index: Int, error: APIError?)] = []
        var wake: CheckedContinuation<Void, Never>?
    }

    /// A task's `taskDescription`: which chunk it carries, and in which attempt (its file's name).
    private struct Label {
        let meeting: String
        let index: Int
        let attempt: String

        init(meeting: String, index: Int, attempt: String = UUID().uuidString) {
            self.meeting = meeting
            self.index = index
            self.attempt = attempt
        }

        init?(_ text: String?) {
            let parts = (text ?? "").split(separator: "/")
            // Up to 1.0.77 a field stood before the attempt: such a task may still be on its way after the update.
            guard parts.count >= 3, let index = Int(parts[1]), let attempt = parts.last else { return nil }
            self.init(meeting: String(parts[0]), index: index, attempt: String(attempt))
        }

        var text: String { "\(meeting)/\(index)/\(attempt)" }
    }

    public static func background(identifier: String) -> URLSessionConfiguration {
        let configuration = URLSessionConfiguration.background(withIdentifier: identifier)
        configuration.sessionSendsLaunchEvents = true
        configuration.isDiscretionary = false
        // One at a time: the server takes a meeting's chunks one by one.
        configuration.httpMaximumConnectionsPerHost = 1
        return configuration
    }

    public init(configuration: URLSessionConfiguration,
                folder: URL = URL.applicationSupportDirectory.appending(path: "SHAFT/MeetingChunks", directoryHint: .isDirectory),
                directTime: Duration = .seconds(20)) {
        self.configuration = configuration
        self.folder = folder
        self.directTime = directTime
        super.init()
    }

    /// An upload pass starts: from the background, the app sends by itself from now for `directTime`.
    public func passStarted() { directUntil = directNow() + directTime }

    /// The app should send by itself; when not, it leaves the rest to the system.
    var sendsDirectly: Bool { active || directLeft > .zero }

    /// How long until `sendsDirectly` may have changed: on screen, the app can leave it at any moment.
    var directCheck: Duration { active ? .seconds(1) : directLeft }

    private var directLeft: Duration { directUntil - directNow() }

    /// An upload pass waits for chunks the system has.
    public var waitsForSystem: Bool { batch != nil }

    /// Send these chunks and return when the server has them all. Chunks still on their way from an earlier call, or from
    /// before the app was ended, are waited for, not sent twice. Cancelling leaves them on their way.
    func send(_ chunks: [Int], of meeting: String, client: APIClient, read: (Int) throws -> Data,
              arrived: (Int) -> Void) async throws {
        guard batch == nil else { throw CancellationError() }
        batch = Batch(meeting: meeting, waiting: [:])
        defer { batch = nil }
        let tasks = await session.allTasks
        try Task.checkCancellation()
        for task in tasks where task.state == .running || task.state == .suspended {
            // A pairing forgotten while the system still held its chunks: they do not go on with the old credential.
            if let request = task.originalRequest, !client.sends(request) {
                task.cancel()
                continue
            }
            guard let label = Label(task.taskDescription), label.meeting == meeting, chunks.contains(label.index),
                  batch?.waiting[label.index] == nil else { continue }
            batch?.waiting[label.index] = label.attempt
            task.resume()   // the app may have been ended between making the task and starting it
        }
        for index in chunks where batch?.waiting[index] == nil {
            try start(index, of: meeting, client: client, data: read(index))
        }
        var delay = 1
        while batch?.waiting.isEmpty == false {
            try Task.checkCancellation()
            guard let outcome = batch?.outcomes.first else {
                await wait()
                continue
            }
            batch?.outcomes.removeFirst()
            guard let error = outcome.error else {
                batch?.waiting[outcome.index] = nil
                arrived(outcome.index)
                continue
            }
            guard error.isRetryable || error.status == 408 else { throw error }
            try await Task.sleep(for: .seconds(delay))
            delay = min(delay * 2, 60)
            try start(outcome.index, of: meeting, client: client, data: read(outcome.index))
        }
    }

    /// Tests use this to know when a new pass has adopted the tasks already on their way.
    var waitingChunks: Set<Int> { Set(batch?.waiting.keys.map { $0 } ?? []) }

    /// Give up everything the system has: the app is on screen and sends it itself, was unpaired, or was paired with
    /// another server.
    public func cancelAll() async {
        for task in await session.allTasks { task.cancel() }
    }

    private func start(_ index: Int, of meeting: String, client: APIClient, data: Data) throws {
        let label = Label(meeting: meeting, index: index)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        // A background upload reads a file, and reads it after the app is gone.
        try data.write(to: file(label), options: .atomic)
        batch?.waiting[index] = label.attempt
        let request = client.meetingChunkRequest(meeting, index: index, length: data.count)
        let task = session.uploadTask(with: request, fromFile: file(label))
        task.taskDescription = label.text
        task.resume()
    }

    /// iOS woke the app for this session: returns once it told everything that happened meanwhile.
    public func deliverEvents() async {
        _ = session   // made again under its identifier, it gets the events
        if !eventsDelivered {
            await withCheckedContinuation { waitingForEvents = $0 }
        }
        eventsDelivered = false
    }

    private func file(_ label: Label) -> URL { folder.appending(path: label.attempt) }

    private func wait() async {
        await withTaskCancellationHandler {
            await withCheckedContinuation { continuation in
                if Task.isCancelled || batch?.outcomes.isEmpty == false { continuation.resume() }
                else { batch?.wake = continuation }
            }
        } onCancel: {
            Task { @MainActor in self.wake() }
        }
    }

    private func wake() {
        let waiting = batch?.wake
        batch?.wake = nil
        waiting?.resume()
    }

    private func ended(_ task: URLSessionTask, error: (any Error)?) {
        let body = bodies.removeValue(forKey: task.taskIdentifier) ?? Data()
        guard let label = Label(task.taskDescription) else { return }
        try? FileManager.default.removeItem(at: file(label))
        guard batch?.meeting == label.meeting, batch?.waiting[label.index] == label.attempt else { return }
        var failure: APIError?
        do {
            if let error { throw error }
            _ = try APIClient.checked(body, task.response, path: task.originalRequest?.url?.path ?? "")
        } catch {
            // Cancelled by the system or by `cancelAll`, not by the caller: a pass still waiting sends it again.
            failure = APIError.from(error) ?? .transport(code: URLError.cancelled.rawValue, message: "The upload was cancelled.")
        }
        batch?.outcomes.append((label.index, failure))
        wake()
    }
}

// The session's delegate queue is the main queue. No `didSendBodyData`: with it, an upload stopped as soon as iOS
// suspended the app and went on only when the app came back (seen in the simulator, 2026-12-10). Progress goes chunk by chunk.
extension MeetingTransfer: URLSessionDataDelegate {
    public nonisolated func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        MainActor.assumeIsolated { bodies[dataTask.taskIdentifier, default: Data()].append(data) }
    }

    public nonisolated func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: (any Error)?) {
        MainActor.assumeIsolated { ended(task, error: error) }
    }

    public nonisolated func urlSessionDidFinishEvents(forBackgroundURLSession session: URLSession) {
        MainActor.assumeIsolated {
            eventsDelivered = true
            waitingForEvents?.resume()
            waitingForEvents = nil
        }
    }
}
