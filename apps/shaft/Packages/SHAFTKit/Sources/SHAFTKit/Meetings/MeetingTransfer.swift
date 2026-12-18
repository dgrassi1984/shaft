import Foundation

/// Sends a recording's chunks through a background `URLSession`: the system keeps sending them while the app is
/// suspended, or after it ended the app, and wakes the app when they are through. The uploader then finishes the
/// meeting. Swiping SHAFT away in the app switcher cancels them: the next launch sends what is missing.
///
/// The system may put off what an app queues from the background ("discretionary"), for hours. So from the background the
/// uploader first sends chunks itself for the short while iOS lets the app run (`sendsDirectly`) and leaves only the rest
/// here, and what was queued from the background is queued again, to go at once, when the app comes back on screen
/// (`reconcile`). Background sessions follow redirects without asking: the server has no such answer for a chunk.
@MainActor
public final class MeetingTransfer: NSObject {
    /// The app is on screen.
    public var active = false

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

    /// A task's `taskDescription`: which chunk it carries, in which attempt (its file's name), and whether it was queued
    /// from the background.
    private struct Label {
        let meeting: String
        let index: Int
        let deferred: Bool
        let attempt: String

        init(meeting: String, index: Int, deferred: Bool, attempt: String = UUID().uuidString) {
            self.meeting = meeting
            self.index = index
            self.deferred = deferred
            self.attempt = attempt
        }

        init?(_ text: String?) {
            let parts = (text ?? "").split(separator: "/")
            guard parts.count == 4, let index = Int(parts[1]) else { return nil }
            self.init(meeting: String(parts[0]), index: index, deferred: parts[2] == "deferred", attempt: String(parts[3]))
        }

        var text: String { "\(meeting)/\(index)/\(deferred ? "deferred" : "now")/\(attempt)" }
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

    /// How long the app should still send by itself before it leaves the rest to the system. Nil: queue at once.
    var sendsDirectly: Duration? {
        let left = directUntil - directNow()
        return !active && left > .zero ? left : nil
    }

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

    /// Give up everything on its way: the app was unpaired, or paired with another server.
    public func cancelAll() async {
        for task in await session.allTasks { task.cancel() }
    }

    private func start(_ index: Int, of meeting: String, client: APIClient, data: Data) throws {
        let label = Label(meeting: meeting, index: index, deferred: !active)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        // A background upload reads a file, and reads it after the app is gone.
        try data.write(to: file(label), options: .atomic)
        batch?.waiting[index] = label.attempt
        queue(client.meetingChunkRequest(meeting, index: index, length: data.count), label)
    }

    private func queue(_ request: URLRequest, _ label: Label) {
        let task = session.uploadTask(with: request, fromFile: file(label))
        task.taskDescription = label.text
        task.resume()
    }

    /// The app came on screen, or was paired: what is on its way for another pairing stops, and what was queued from the
    /// background goes now.
    public func reconcile(with client: APIClient) async {
        for task in await session.allTasks where task.state == .running || task.state == .suspended {
            guard let label = Label(task.taskDescription), let request = task.originalRequest else { continue }
            guard client.sends(request) else {
                task.cancel()
                continue
            }
            let now = Label(meeting: label.meeting, index: label.index, deferred: false)
            guard active, label.deferred, (try? FileManager.default.moveItem(at: file(label), to: file(now))) != nil
            else { continue }
            if batch?.meeting == label.meeting, batch?.waiting[label.index] == label.attempt {
                batch?.waiting[label.index] = now.attempt
            }
            task.cancel()
            queue(request, now)
        }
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
