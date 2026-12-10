import Foundation

/// Sends a recording's chunks through a background `URLSession`: the system keeps sending them while the app is
/// suspended, or after it ended the app, and wakes the app when they are through. The uploader then finishes the
/// meeting. Swiping SHAFT away in the app switcher cancels them: the next launch sends what is missing.
///
/// The system may put off what an app queues from the background ("discretionary"), for hours. So from the background the
/// uploader first sends chunks itself for the short while iOS lets the app run (`sendsDirectly`) and leaves only the rest
/// here, and what was queued from the background is queued again, to go at once, when the app comes back on screen.
@MainActor
public final class MeetingTransfer: NSObject {
    /// The app is on screen.
    public var active = false {
        didSet { if active, !oldValue { Task { await expedite() } } }
    }

    private let folder: URL
    private let directTime: Duration
    private var directUntil = ContinuousClock.now
    private var batch: Batch?
    private var bodies: [Int: Data] = [:]
    private let configuration: URLSessionConfiguration
    private lazy var session = URLSession(configuration: configuration, delegate: self, delegateQueue: .main)

    /// The chunks one `send` waits for.
    private struct Batch {
        let meeting: String
        var waiting: Set<Int>
        var outcomes: [(index: Int, error: APIError?)] = []
        var wake: CheckedContinuation<Void, Never>?
    }

    /// A task's `taskDescription`: which chunk it carries, and whether it was queued from the background.
    private struct Label {
        let meeting: String
        let index: Int
        var deferred: Bool

        init(meeting: String, index: Int, deferred: Bool) {
            self.meeting = meeting
            self.index = index
            self.deferred = deferred
        }

        init?(_ text: String?) {
            let parts = (text ?? "").split(separator: "/")
            guard parts.count == 3, let index = Int(parts[1]) else { return nil }
            self.init(meeting: String(parts[0]), index: index, deferred: parts[2] == "deferred")
        }

        var text: String { "\(meeting)/\(index)/\(deferred ? "deferred" : "now")" }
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
    public func passStarted() { directUntil = ContinuousClock.now + directTime }

    /// How long the app should still send by itself before it leaves the rest to the system. Nil: queue at once.
    var sendsDirectly: Duration? {
        let left = directUntil - ContinuousClock.now
        return !active && left > .zero ? left : nil
    }

    /// Send these chunks and return when the server has them all. Chunks still on their way from an earlier call, or from
    /// before the app was ended, are waited for, not sent twice. Cancelling leaves them on their way.
    func send(_ chunks: [Int], of meeting: String, client: APIClient, read: (Int) throws -> Data,
              arrived: (Int) -> Void) async throws {
        guard batch == nil else { throw CancellationError() }
        batch = Batch(meeting: meeting, waiting: Set(chunks))
        defer { batch = nil }
        let running = Set(await session.allTasks.filter { $0.state == .running || $0.state == .suspended }
            .compactMap { Label($0.taskDescription) }.filter { $0.meeting == meeting }.map(\.index))
        try Task.checkCancellation()
        for index in chunks where !running.contains(index) && batch?.outcomes.contains(where: { $0.index == index }) == false {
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
                batch?.waiting.remove(outcome.index)
                arrived(outcome.index)
                continue
            }
            guard error.isRetryable || error.status == 408 else { throw error }
            try await Task.sleep(for: .seconds(delay))
            delay = min(delay * 2, 60)
            try start(outcome.index, of: meeting, client: client, data: read(outcome.index))
        }
    }

    /// Give up everything on its way: the app was unpaired, or paired with another server.
    public func cancelAll() async {
        for task in await session.allTasks { task.cancel() }
    }

    private func start(_ index: Int, of meeting: String, client: APIClient, data: Data) throws {
        let label = Label(meeting: meeting, index: index, deferred: !active)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        // A background upload reads a file, and reads it after the app is gone.
        try data.write(to: file(label), options: .atomic)
        queue(client.meetingChunkRequest(meeting, index: index, length: data.count), label)
    }

    private func queue(_ request: URLRequest, _ label: Label) {
        let task = session.uploadTask(with: request, fromFile: file(label))
        task.taskDescription = label.text
        task.resume()
    }

    /// The app is on screen: what was queued from the background goes now.
    private func expedite() async {
        for task in await session.allTasks where task.state == .running {
            guard active, var label = Label(task.taskDescription), label.deferred, let request = task.originalRequest,
                  FileManager.default.fileExists(atPath: file(label).path) else { continue }
            label.deferred = false
            // Out of the old task's description, so its end is nobody's news and leaves the chunk's file alone.
            task.taskDescription = nil
            task.cancel()
            queue(request, label)
        }
    }

    private func file(_ label: Label) -> URL { folder.appending(path: "\(label.meeting)-\(label.index)") }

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
        guard batch?.meeting == label.meeting, batch?.waiting.contains(label.index) == true else { return }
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
}
