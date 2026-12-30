import Foundation
import Synchronization

/// State, including the disk queue, is serialized by `lock`.
public final class UXLog: @unchecked Sendable {
    public static let shared = UXLog(directory: nil, defaults: .standard, controlled: true)

    static let overrideKey = "uxlog.override"
    static let defaultKey = "uxlog.serverDefault"
    private static let originKey = "uxlog.origin"
    private static let pendingKey = "uxlog.purgePending"

    private struct Screen {
        let name: UXWord
        let surface: UXSurface
        let opened: TimeInterval
        var entered: TimeInterval
        var tokens: Set<UUID>
    }

    private let lock = NSLock()
    private let recording = Atomic(false)
    private lazy var writer = DispatchQueue(label: "SHAFT.UXLog")
    private let defaults: UserDefaults
    private let now: @Sendable () -> Date
    private let uptime: @Sendable () -> TimeInterval
    private let controlled: Bool
    private let diskLimit: Int
    private var directory: URL?
    private var origin: String?
    private var storedSurface: UXSurface = {
        #if os(macOS)
        .mac
        #else
        .iphone
        #endif
    }()
    /// Whether the system stops the app behind others: a reply seen on return may be long finished. The Mac app goes on
    /// following its chat there while the window shows; `stoppedFollowing` says when it does not.
    var pausesInBackground: Bool = {
        #if os(macOS)
        false
        #else
        true
        #endif
    }()
    private var foregroundSurface: UXSurface?
    private var currentSurface: UXSurface { foregroundSurface ?? storedSurface }

    private var session: String?
    private var seq = 0
    private var activeAt: TimeInterval?
    private var foregroundAt: TimeInterval?
    private var backgroundAt: TimeInterval?
    private var activeTotal: TimeInterval = 0
    private var screens: [Screen] = []
    private var rows: [UXEvent] = []
    private var writeTask: DispatchWorkItem?
    private var change: (@Sendable () -> Void)?
    private var becameActive: (@Sendable () -> Void)?
    private var segments: [Segment]?
    /// The segment rows are still added to; sending closes it first.
    private var open: URL?
    private var lastBatch = 0
    private var purgePending = false
    private var revision = 0
    private var unreachableSince: TimeInterval?

    public convenience init(directory: URL?, defaults: UserDefaults,
                            now: @escaping @Sendable () -> Date = { Date() },
                            uptime: @escaping @Sendable () -> TimeInterval = { Double(clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW)) / 1e9 }) {
        self.init(directory: directory, defaults: defaults, controlled: false, now: now, uptime: uptime)
    }

    init(directory: URL?, defaults: UserDefaults, controlled: Bool, diskLimit: Int = 20_000_000,
                 now: @escaping @Sendable () -> Date = { Date() },
                 uptime: @escaping @Sendable () -> TimeInterval = { Double(clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW)) / 1e9 }) {
        self.directory = directory
        self.defaults = defaults
        self.controlled = controlled
        self.diskLimit = diskLimit
        purgePending = defaults.bool(forKey: Self.pendingKey)
        self.now = now
        self.uptime = uptime
        if !controlled, !purgePending, defaults.object(forKey: Self.overrideKey) as? Bool ?? defaults.bool(forKey: Self.defaultKey) {
            let at = uptime()
            activeAt = at
            foregroundAt = at
            recording.store(true, ordering: .relaxed)
        }
    }

    public var isOn: Bool { recording.load(ordering: .relaxed) }

    public var surface: UXSurface {
        get { lock.withLock { storedSurface } }
        set { lock.withLock { storedSurface = newValue } }
    }

    public func record(_ kind: UXKind, _ name: UXWord, ms: Int? = nil, title: UXTitle? = nil, at: UXPlace? = nil,
                       surface: UXSurface? = nil, _ fields: KeyValuePairs<UXWord, UXValue> = [:]) {
        guard isOn else { return }
        lock.withLock {
            guard isOn else { return }
            append(kind, name.text, ms: ms, title: title, at: at, surface: surface, fields)
        }
    }

    /// A main-thread stall, while the app is in front: behind other windows the Mac gives it little time, and nobody
    /// waits for it.
    func recordStall(ms: Int, startedAt: TimeInterval) {
        guard isOn else { return }
        lock.withLock {
            guard isOn, let foregroundAt, startedAt >= foregroundAt else { return }
            append(.stall, "main", ms: ms)
        }
    }

    public func screenIn(_ name: UXWord, surface: UXSurface? = nil) -> UUID? {
        lock.withLock {
            guard UXWire.matches(name.text, UXWire.name) else { return nil }
            let surface = surface ?? currentSurface
            let id = UUID()
            let at = uptime()
            if let index = screens.lastIndex(where: {
                $0.name == name && $0.surface == surface && at - $0.opened < 1
            }) {
                screens[index].tokens.insert(id)
                return id
            }
            screens.append(Screen(name: name, surface: surface, opened: at, entered: activeTime(at: at), tokens: [id]))
            if isOn { append(.screen, name.text, surface: surface, ["phase": .word("in")]) }
            return id
        }
    }

    public func screenOut(_ token: UUID?) {
        guard let token else { return }
        lock.withLock {
            guard let index = screens.firstIndex(where: { $0.tokens.contains(token) }) else { return }
            screens[index].tokens.remove(token)
            guard screens[index].tokens.isEmpty else { return }
            let screen = screens.remove(at: index)
            guard isOn else { return }
            let ms = UXWire.milliseconds(activeTime(at: uptime()) - screen.entered)
            append(.screen, screen.name.text, ms: ms, surface: screen.surface, ["phase": .word("out")])
        }
    }

    public func foreground() { enterForeground(surface: nil) }

    public func foreground(on surface: UXSurface) { enterForeground(surface: surface) }

    private func enterForeground(surface: UXSurface?) {
        let callback = lock.withLock { () -> (@Sendable () -> Void)? in
            let at = uptime()
            if let surface, let activeAt {
                guard surface != currentSurface else { return nil }
                closeForeground(since: activeAt, at: at)
                foregroundSurface = surface
                self.activeAt = at
                if isOn { append(.session, "foreground") }
                return nil
            }
            let entering = activeAt == nil
            if let backgroundAt, at - backgroundAt >= 300 {
                session = nil
                seq = 0
            }
            if let surface { foregroundSurface = surface }
            if entering {
                activeAt = at
                foregroundAt = at
            }
            if isOn, entering { append(.session, "foreground") }
            backgroundAt = nil
            return becameActive
        }
        callback?()
    }

    public func background() {
        lock.withLock {
            guard backgroundAt == nil else { return }
            let at = uptime()
            if let activeAt { closeForeground(since: activeAt, at: at) }
            activeAt = nil
            foregroundAt = nil
            foregroundSurface = nil
            backgroundAt = at
            if pausesInBackground { for mid in sends.keys { sends[mid]?.wasAway = true } }
            writeRows()
        }
    }

    private func closeForeground(since started: TimeInterval, at: TimeInterval) {
        activeTotal += max(0, at - started)
        if isOn { append(.session, "background", ms: UXWire.milliseconds(at - started)) }
    }

    public func flush() { lock.withLock { writeRows() } }

    func observe(change: @escaping @Sendable () -> Void, foreground: @escaping @Sendable () -> Void) {
        lock.withLock {
            self.change = change
            becameActive = foreground
        }
    }

    func attach(origin newOrigin: String?) -> Bool {
        lock.withLock {
            #if os(watchOS)
            return false
            #else
            if controlled, directory == nil {
                directory = try? LocalFiles.root().appending(path: "ux", directoryHint: .isDirectory)
            }
            let oldOrigin = defaults.string(forKey: Self.originKey)
            let savedOrigin = directory.flatMap { try? String(contentsOf: Self.originFile(in: $0), encoding: .utf8) }
            let hasFolder = directory.map { FileManager.default.fileExists(atPath: $0.path) } == true
            let differentServer = newOrigin == nil || oldOrigin != newOrigin
            if differentServer { defaults.removeObject(forKey: Self.defaultKey) }
            if differentServer || purgePending || (hasFolder && savedOrigin != newOrigin) {
                turnOff()
                origin = nil
                guard !purgePending else { return false }
                defaults.set(newOrigin, forKey: Self.originKey)
            }
            origin = newOrigin
            return newOrigin != nil
            #endif
        }
    }

    func setOn(_ enabled: Bool) {
        lock.withLock {
            guard enabled else { turnOff(); return }
            if purgePending { turnOff() }
            guard !isOn, !purgePending, !controlled || (origin != nil && directory != nil) else { return }
            recording.store(true, ordering: .relaxed)
            if activeAt == nil, backgroundAt == nil {
                let at = uptime()
                activeAt = at
                foregroundAt = at
            }
            append(.session, "enabled")
            let entered = activeTime(at: uptime())
            for index in screens.indices {
                screens[index].entered = entered
                let screen = screens[index]
                append(.screen, screen.name.text, surface: screen.surface, ["phase": .word("in")])
            }
        }
    }

    private func turnOff() {
        recording.store(false, ordering: .relaxed)
        revision += 1
        rows.removeAll()
        sends.removeAll()
        unreachableSince = nil
        streamTimings.removeAll()
        stopWrite()
        purgePending = false
        if let directory {
            do {
                try FileManager.default.removeItem(at: directory)
            } catch let error as CocoaError where error.code == .fileNoSuchFile || error.code == .fileReadNoSuchFile {
                // A fresh install has no queue.
            } catch {
                purgePending = true
            }
        }
        if defaults.bool(forKey: Self.pendingKey) != purgePending { defaults.set(purgePending, forKey: Self.pendingKey) }
        segments = nil
        open = nil
    }

    private func activeTime(at time: TimeInterval) -> TimeInterval {
        activeTotal + (activeAt.map { max(0, time - $0) } ?? 0)
    }

    private func append(_ kind: UXKind, _ name: String, ms: Int? = nil, title: UXTitle? = nil, at: UXPlace? = nil,
                        surface: UXSurface? = nil, _ fields: KeyValuePairs<UXWord, UXValue> = [:]) {
        guard UXWire.matches(name, UXWire.name) else { return }
        let time = Int64(now().timeIntervalSince1970 * 1000)
        let surface = surface ?? currentSurface
        if session == nil {
            let cold = !hasStarted
            hasStarted = true
            session = String(format: "%016llx", UInt64.random(in: .min ... .max))
            rows.append(UXEvent(s: session!, q: 0, t: time, k: .session, n: "start", srf: surface,
                                scr: nil, at: nil, title: nil, ms: nil, f: ["cold": UXFieldValue(value: .flag(cold))]))
            seq = 1
        }
        var values: [String: UXFieldValue] = [:]
        for (key, value) in fields where values.count < 12 {
            if UXWire.matches(key.text, UXWire.field), value.fitsWire { values[key.text] = UXFieldValue(value: value) }
        }
        rows.append(UXEvent(s: session!, q: seq, t: time, k: kind, n: name, srf: surface,
                            scr: screens.last(where: { $0.surface == surface })?.name.text,
                            at: at?.text, title: title?.text,
                            ms: ms.map { min(86_400_000, max(0, $0)) }, f: values.isEmpty ? nil : values))
        seq += 1
        scheduleWrite()
    }

    private var hasStarted = false
    private var sends: [String: UXSendTiming] = [:]
    private var streamTimings: [String: UXStreamTiming] = [:]

    private func scheduleWrite() {
        if rows.count == 50 { stopWrite() }
        guard writeTask == nil, directory != nil else { return }
        let work = DispatchWorkItem { [weak self] in self?.flush() }
        writeTask = work
        writer.asyncAfter(deadline: .now() + (rows.count >= 50 ? 0 : 2), execute: work)
    }

    private func stopWrite() {
        writeTask?.cancel()
        writeTask = nil
    }
}

extension UXLog {
    private static let appVersion = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "0.0.0"
    private static let appBuild = Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String ?? "0"

    struct Segment {
        let url: URL
        let count: Int
        let bytes: Int

        var batch: String { String(url.deletingPathExtension().lastPathComponent.prefix { $0 != "_" }) }

        var release: (version: String, build: String) {
            let parts = url.deletingPathExtension().lastPathComponent.split(separator: "_", omittingEmptySubsequences: false)
            guard parts.count == 3, !parts[1].isEmpty, !parts[2].isEmpty else {
                return (UXLog.appVersion, UXLog.appBuild)
            }
            return (String(parts[1]), String(parts[2]))
        }
    }

    var waitingCount: Int {
        lock.withLock {
            guard isOn else { return 0 }
            return rows.count + loadSegments().reduce(0) { $0 + $1.count }
        }
    }

    var oldestSegment: Segment? {
        lock.withLock { isOn ? loadSegments().first : nil }
    }

    /// Write what is in memory and close the segment: what is sent and then deleted never gets another row. The
    /// newest closed batch, nil with nothing to send.
    func closeSegment() -> String? {
        lock.withLock {
            writeRows()
            open = nil
            return isOn ? loadSegments().last?.batch : nil
        }
    }

    func remove(_ segment: Segment) -> Bool {
        lock.withLock {
            let removed = removeFile(segment.url)
            if removed { change?() }
            return removed
        }
    }

    private static let segmentRows = 200

    private static func originFile(in directory: URL) -> URL { directory.appending(path: "origin") }

    private func loadSegments() -> [Segment] {
        if let segments { return segments }
        guard let directory else { return [] }
        guard let files = try? FileManager.default.contentsOfDirectory(at: directory, includingPropertiesForKeys: nil)
        else { return [] }
        let ordered = files.filter { $0.pathExtension == "jsonl" }.sorted { $0.lastPathComponent < $1.lastPathComponent }
        var found: [Segment] = []
        for url in ordered {
            guard let data = try? Data(contentsOf: url) else { return [] }
            // One row a line. Counted, not split: the whole queue (20 MB at most) is read once, as the app opens.
            let count = data.withUnsafeBytes { $0.reduce(0) { $1 == 10 ? $0 + 1 : $0 } }
            found.append(Segment(url: url, count: count, bytes: data.count))
        }
        segments = found
        if let last = found.last, let serial = Int(last.batch.prefix(19)) { lastBatch = max(lastBatch, serial) }
        return found
    }

    private func writeRows() {
        stopWrite()
        guard isOn, let directory, !rows.isEmpty else { return }
        do {
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
            var folder = directory
            var values = URLResourceValues()
            values.isExcludedFromBackup = true
            try folder.setResourceValues(values)
            if let origin {
                let marker = Self.originFile(in: directory)
                if (try? String(contentsOf: marker, encoding: .utf8)) != origin {
                    try Data(origin.utf8).write(to: marker, options: .atomic)
                }
            }
            _ = loadSegments()
            guard segments != nil else { throw CocoaError(.fileReadUnknown) }
            let encoder = JSONEncoder()
            while !rows.isEmpty {
                // One request for up to 200 rows, not one for each write.
                let filling = segments?.last.flatMap { $0.url == open && $0.count < Self.segmentRows ? $0 : nil }
                let batch = rows.prefix(Self.segmentRows - (filling?.count ?? 0))
                var data = Data()
                for row in batch {
                    data.append(try encoder.encode(row))
                    data.append(10)
                }
                if let filling {
                    let handle = try FileHandle(forWritingTo: filling.url)
                    defer { try? handle.close() }
                    try handle.seekToEnd()
                    try handle.write(contentsOf: data)
                    segments?.removeLast()
                    segments?.append(Segment(url: filling.url, count: filling.count + batch.count,
                                             bytes: filling.bytes + data.count))
                    rows.removeFirst(batch.count)
                    trimSegments()
                    continue
                }
                lastBatch = max(lastBatch + 1, Int(now().timeIntervalSince1970 * 1000))
                let name = String(format: "%019lld", Int64(lastBatch)) + "-" + UUID().uuidString.lowercased()
                let url = directory.appending(path: "\(name)_\(Self.appVersion)_\(Self.appBuild).jsonl")
                #if os(iOS)
                try data.write(to: url, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
                #else
                try data.write(to: url, options: .atomic)
                #endif
                open = url
                segments?.append(Segment(url: url, count: batch.count, bytes: data.count))
                rows.removeFirst(batch.count)
                trimSegments()
            }
        } catch {
            open = nil                    // a write cut short is never continued
            // Keep a bounded buffer if the storage is temporarily unavailable.
            if rows.count > 200 { rows.removeFirst(rows.count - 200) }
            let work = DispatchWorkItem { [weak self] in self?.flush() }
            writeTask = work
            writer.asyncAfter(deadline: .now() + 2, execute: work)
        }
        change?()
    }

    private func trimSegments() {
        let retained = loadSegments()
        var bytes = retained.reduce(0) { $0 + $1.bytes }
        for segment in retained {
            guard bytes > diskLimit, segment.url != open, removeFile(segment.url) else { break }
            bytes -= segment.bytes
        }
    }

    private func removeFile(_ url: URL) -> Bool {
        do {
            try FileManager.default.removeItem(at: url)
        } catch let error as CocoaError where error.code == .fileNoSuchFile || error.code == .fileReadNoSuchFile {
            // The cap may already have removed an in-flight batch.
        } catch {
            return false
        }
        segments?.removeAll { $0.url == url }
        return true
    }
}

extension UXLog {
    func requestRevision(for url: URL?) -> Int? {
        guard isOn else { return nil }
        return lock.withLock {
            guard isOn, let url, !controlled || LocalFiles.serverOrigin(url) == origin else { return nil }
            return revision
        }
    }

    func recordRequest(method: String, path: String, ms: Int, status: Int?, bytes: Int) {
        recordRequest(method: method, path: path, ms: ms, status: status, bytes: bytes, revision: nil)
    }

    func recordRequest(method: String, path: String, ms: Int, status: Int?, bytes: Int, revision: Int?) {
        lock.withLock {
            guard isOn, revision == nil || revision == self.revision else { return }
            // Without its server the app asks again every few seconds: the first failure is recorded, then how long it
            // lasted. What the operator does meanwhile (not a GET) is recorded each time.
            let known = unreachableSince != nil
            if status == nil {
                unreachableSince = unreachableSince ?? uptime()
                if known, method == "GET" { return }
            } else if let since = unreachableSince {
                unreachableSince = nil
                append(.wait, "offline", ms: UXWire.milliseconds(uptime() - since))
            }
            guard let event = UXRequest.event(method: method, path: path, ms: ms, status: status, bytes: bytes)
            else { return }
            append(.request, event.name, ms: ms, event.fields)
        }
    }
}

extension UXLog {
    func beginSend(_ message: OutgoingMessage, instance: String, server: URL, surface: UXSurface? = nil) {
        guard isOn else { return }
        lock.withLock {
            guard isOn, matches(server) else { return }
            let at = uptime()
            sends = sends.filter { at - $0.value.started < 86_400 }
            if sends.count >= 256, let oldest = sends.min(by: { $0.value.started < $1.value.started }) {
                sends[oldest.key] = nil
            }
            sends[message.mid] = UXSendTiming(instance: instance, started: at,
                                              expectsReply: message.mode != .background, surface: surface,
                                              wasAway: pausesInBackground && backgroundAt != nil)
        }
    }

    /// The chat left the screen or its window was covered: what its feed says later was not seen when it happened.
    func stoppedFollowing(_ instance: String, server: URL) {
        guard isOn else { return }
        lock.withLock {
            guard matches(server) else { return }
            for (mid, send) in sends where send.instance == instance { sends[mid]?.wasAway = true }
        }
    }

    func acceptedSend(_ mid: String, server: URL) {
        guard isOn else { return }
        lock.withLock {
            guard isOn, matches(server), var send = sends[mid], !send.accepted else { return }
            append(.wait, "send", ms: UXWire.milliseconds(uptime() - send.started), surface: send.surface)
            send.accepted = true
            sends[mid] = send.ended || !send.expectsReply ? nil : send
        }
    }

    /// The message's own id finds its reply: the chat's would not do (the main one is "from" where it is sent to, and
    /// has another id in its feed).
    func observeReply(_ feed: Feed, server: URL) {
        guard isOn else { return }
        lock.withLock {
            guard isOn, matches(server) else { return }
            let observed = uptime()
            for (mid, var send) in sends where send.expectsReply && !send.ended && send.instance == feed.instance {
                if observed - send.started >= 86_400 { sends[mid] = nil; continue }
                let match = feed.uxReply(to: mid)
                if let reply = match.live {
                    if let id = reply.streamId { send.streamID = id }
                    markReply(&send, streamed: send.streamID.flatMap { streamTimings[$0] },
                              observed: UXStreamTiming(firstText: reply.answer.isEmpty ? nil : observed))
                } else if let reply = match.final {
                    let seen = UXStreamTiming(firstText: reply.content.isEmpty ? nil : observed, ended: observed)
                    markReply(&send, streamed: send.streamID.flatMap { streamTimings[$0] },
                              observed: seen)
                }
                sends[mid] = send.accepted && send.ended ? nil : send
            }
        }
    }

    /// The stream's ID joins it to the feed. A recent observation can precede the feed that establishes the link.
    func observeStream(_ event: ChatStreamEvent, instance: String, server: URL) -> Bool {
        guard isOn, event.type == .draft || event.type == .answer || event.type == .end else { return false }
        let hasText = event.type != .end && event.text?.isEmpty == false
        guard hasText || event.type == .end else { return false }
        return lock.withLock {
            guard isOn, matches(server) else { return false }
            let candidates = sends.filter { $0.value.instance == instance && $0.value.expectsReply && !$0.value.ended }
            guard !candidates.isEmpty else { return false }
            let at = uptime()
            if streamTimings.count >= 256, streamTimings[event.reply] == nil { streamTimings.removeAll() }
            var timing = streamTimings[event.reply] ?? UXStreamTiming()
            if hasText, timing.firstText == nil { timing.firstText = at }
            if event.type == .end, timing.ended == nil { timing.ended = at }
            streamTimings[event.reply] = timing
            var linked = false
            for (mid, var send) in candidates where send.streamID == event.reply {
                linked = true
                markReply(&send, streamed: timing)
                sends[mid] = send.accepted && send.ended ? nil : send
            }
            return !linked
        }
    }

    private func markReply(_ send: inout UXSendTiming, streamed: UXStreamTiming?,
                           observed: UXStreamTiming = UXStreamTiming()) {
        let text = streamed?.firstText
        let end = streamed?.ended
        let seenTogether = !send.firstText && text == nil && end == nil
            && observed.firstText != nil && observed.ended != nil
        let late = send.wasAway || seenTogether
        if let textAt = text ?? observed.firstText, textAt >= send.started, !send.firstText {
            append(.wait, "first_text", ms: UXWire.milliseconds(textAt - send.started), surface: send.surface,
                   late && text == nil ? ["late": .flag(true)] : [:])
            send.firstText = true
        }
        if let endAt = end ?? observed.ended, endAt >= send.started {
            append(.wait, "reply", ms: UXWire.milliseconds(endAt - send.started), surface: send.surface,
                   late && end == nil ? ["late": .flag(true)] : [:])
            send.ended = true
        }
    }

    private func matches(_ server: URL) -> Bool { !controlled || LocalFiles.serverOrigin(server) == origin }
}
