#if os(macOS)
import Darwin
import Foundation

@MainActor
protocol MacCommandRunning {
    func start(_ request: MacCommandGate.Run) throws -> Task<MacCommandResult, any Error>
    func stop(_ id: String)
    func stop(instance: String)
    func shutDown()
    /// At quit, after `shutDown`.
    func waitUntilEnded()
    func process(of id: String) -> ProcessIdentity?
    func endLeftovers(_ shells: [ProcessIdentity])
}

@MainActor
final class MacCommandRunner: MacCommandRunning {
    private var children: [String: MacCommandChild] = [:]
    private var ending: [MacCommandChild] = []

    func start(_ request: MacCommandGate.Run) throws -> Task<MacCommandResult, any Error> {
        children = children.filter { $0.value.hasProcesses }
        guard children[request.id] == nil else { throw MacCommandLaunchError("This command is already known.") }
        let child = try MacCommandChild(request)
        children[request.id] = child
        return Task { try await child.result() }
    }

    func stop(_ id: String) { children[id]?.stop() }

    func stop(instance: String) {
        for child in children.values where child.instance == instance { child.stop() }
    }

    func shutDown() {
        for child in children.values { child.stop() }
        // Turned off a moment before quitting: those of then are still waited for.
        ending = ending.filter { !$0.isCleanedUp } + children.values
        children.removeAll()
    }

    func waitUntilEnded() {
        // On the main thread: a process the system holds must not hold the app.
        let end = DispatchTime.now() + 2
        for child in ending { child.waitForCleanup(until: end) }
        ending.removeAll()
    }

    func process(of id: String) -> ProcessIdentity? { children[id]?.shell }

    /// What ran when SHAFT was killed. Only a shell that is still the same process is ended, with what it started: when
    /// it is gone, its number may be another program's by now.
    func endLeftovers(_ shells: [ProcessIdentity]) {
        guard !shells.isEmpty else { return }
        DispatchQueue.global(qos: .userInitiated).async {
            for shell in shells {
                var tree = ProcessTree(pid: shell.pid, root: shell)
                tree.end()
            }
        }
    }
}

private struct MacCommandLaunchError: LocalizedError {
    let errorDescription: String?

    init(_ message: String) { errorDescription = message }
    init(_ operation: String, _ code: Int32) {
        self.init("\(operation) failed (\(String(cString: strerror(code)))).")
    }
}

/// Each pipe has one owner after spawn. The lock protects process identity and stop state across the worker and UI.
private final class MacCommandChild: @unchecked Sendable {
    let instance: String
    /// Read while the process is not yet waited for, so its number is its own.
    let shell: ProcessIdentity?
    private let pid: pid_t
    private let started = ContinuousClock.now
    private let deadline: ContinuousClock.Instant
    private let lock = NSLock()
    private let cleanedUp = DispatchGroup()
    private var tree: ProcessTree
    private var reaped = false
    private var stopReason = MacCommandResult.Stop.none
    private var finished: Result<MacCommandResult, any Error>?
    private var waiter: CheckedContinuation<MacCommandResult, any Error>?

    init(_ request: MacCommandGate.Run) throws {
        instance = request.instance
        deadline = started + .seconds(request.timeout)
        let pipes = try SpawnPipes()
        pid = try Self.spawn(request.command, pipes: pipes)
        let descriptors = pipes.takeParentEnds()
        shell = ProcessIdentity.of(pid)
        tree = ProcessTree(pid: pid, root: shell)

        cleanedUp.enter()
        cleanedUp.enter()
        Thread.detachNewThread { [self] in
            defer { cleanedUp.leave() }
            writeInput(Data(request.input.utf8), to: descriptors.input)
        }
        Thread.detachNewThread { [self] in
            defer { cleanedUp.leave() }
            let result = Result { try collect(out: descriptors.out, err: descriptors.err) }
            let continuation = lock.withLock {
                finished = result
                defer { waiter = nil }
                return waiter
            }
            continuation?.resume(with: result)
        }
    }

    var hasProcesses: Bool {
        lock.withLock { !reaped || tree.isAlive }
    }

    func result() async throws -> MacCommandResult {
        try await withCheckedThrowingContinuation { continuation in
            let result = lock.withLock {
                if finished == nil { waiter = continuation }
                return finished
            }
            if let result { continuation.resume(with: result) }
        }
    }

    var isCleanedUp: Bool { cleanedUp.wait(timeout: .now()) == .success }

    func waitForCleanup(until end: DispatchTime) { _ = cleanedUp.wait(timeout: end) }

    /// Not on the caller's thread, the main one: it looks through every process of the Mac.
    func stop() {
        cleanedUp.enter()
        DispatchQueue.global(qos: .userInitiated).async { [self] in
            end(.operatorStop)
            cleanedUp.leave()
        }
    }

    private func end(_ reason: MacCommandResult.Stop) {
        lock.withLock {
            if stopReason == .none { stopReason = reason }
            tree.end(leaderIsOurs: !reaped)
        }
    }

    private func collect(out: Int32, err: Int32) throws -> MacCommandResult {
        var streams = [pollfd(fd: out, events: Int16(POLLIN), revents: 0),
                       pollfd(fd: err, events: Int16(POLLIN), revents: 0)]
        defer { for stream in streams where stream.fd >= 0 { close(stream.fd) } }
        var output = [Data(), Data()]
        var buffer = [UInt8](repeating: 0, count: 32_768)
        var status: Int32 = 0
        var exitedAt: ContinuousClock.Instant?
        var nextSample = started
        var failure: MacCommandLaunchError?

        while true {
            let now = ContinuousClock.now
            if now >= nextSample {
                lock.withLock { tree.sample(leaderIsOurs: !reaped) }
                nextSample = now + .milliseconds(250)
            }
            if exitedAt == nil {
                let waited = lock.withLock {
                    // Inspect the session while its leader still owns the PID, even for short-lived shells.
                    var info = siginfo_t()
                    if waitid(P_PID, id_t(pid), &info, WEXITED | WNOHANG | WNOWAIT) == 0 {
                        guard info.si_pid == pid else { return false }
                        tree.sample(leaderIsOurs: true)
                    } else if errno == EINTR {
                        return false
                    }
                    let waited = waitpid(pid, &status, WNOHANG)
                    if waited == pid || (waited == -1 && errno != EINTR) {
                        reaped = true
                        if waited != pid { failure = MacCommandLaunchError("Waiting for the command", errno) }
                    }
                    return reaped
                }
                if waited { exitedAt = now }
                if !waited, now >= deadline { end(.timeout) }
            }

            let stopped = lock.withLock { stopReason != .none }
            if let exitedAt, stopped || now >= exitedAt + .seconds(1) || streams.allSatisfy({ $0.fd < 0 }) {
                break
            }

            let streamCount = nfds_t(streams.count)
            let nextDeadline = exitedAt.map { $0 + .seconds(1) } ?? deadline
            let timeLeft = (nextDeadline - .now).components
            let milliseconds = timeLeft.seconds * 1_000 + timeLeft.attoseconds / 1_000_000_000_000_000
            let wait = stopped ? 20 : Int32(max(0, min(20, milliseconds)))
            let ready = poll(&streams, streamCount, wait)
            if ready == -1, errno != EINTR {
                failure = MacCommandLaunchError("Reading command output", errno)
                end(.operatorStop)
            }
            if ready <= 0 || stopped || ContinuousClock.now >= nextDeadline { continue }

            for index in streams.indices where streams[index].revents != 0 {
                let capacity = buffer.count
                let count = Darwin.read(streams[index].fd, &buffer, capacity)
                if count > 0 {
                    let remaining = 2_000_000 - output[0].count - output[1].count
                    output[index].append(contentsOf: buffer.prefix(min(count, remaining)))
                    if count > remaining {
                        end(.output)
                        break
                    }
                } else if count == 0 {
                    close(streams[index].fd)
                    streams[index].fd = -1
                } else if errno != EAGAIN && errno != EINTR {
                    failure = MacCommandLaunchError("Reading command output", errno)
                    end(.operatorStop)
                    break
                }
            }
        }

        if let failure { throw failure }
        let elapsed = (exitedAt ?? .now) - started
        let parts = elapsed.components
        let seconds = Double(parts.seconds) + Double(parts.attoseconds) / 1e18
        // Darwin's WIFEXITED/WTERMSIG macros are not imported into Swift.
        let signal = status & 0x7f
        let code = signal == 0 ? (status >> 8) & 0xff : 128 + signal
        return MacCommandResult(exit: Int(code), out: output[0], err: output[1], seconds: seconds,
                                stopped: lock.withLock { stopReason })
    }

    private func writeInput(_ data: Data, to fd: Int32) {
        defer { close(fd) }
        data.withUnsafeBytes { bytes in
            guard let start = bytes.baseAddress else { return }
            var offset = 0
            while offset < bytes.count {
                if lock.withLock({ reaped || stopReason != .none }) { return }
                let count = Darwin.write(fd, start.advanced(by: offset), bytes.count - offset)
                if count > 0 {
                    offset += count
                } else if count == -1, errno == EAGAIN || errno == EINTR {
                    var writable = pollfd(fd: fd, events: Int16(POLLOUT), revents: 0)
                    _ = poll(&writable, 1, 50)
                } else {
                    return
                }
            }
        }
    }

    private static func spawn(_ command: String, pipes: SpawnPipes) throws -> pid_t {
        let account = getpwuid(getuid())?.pointee
        let home = account?.pw_dir.map { String(cString: $0) } ?? NSHomeDirectory()
        let user = account?.pw_name.map { String(cString: $0) } ?? NSUserName()
        let preferred = account?.pw_shell.map { String(cString: $0) } ?? ""
        var shellInfo = stat()
        let usable = preferred.hasPrefix("/") && stat(preferred, &shellInfo) == 0
            && (Int32(shellInfo.st_mode) & Int32(S_IFMT)) == Int32(S_IFREG) && access(preferred, X_OK) == 0
        let shell = usable ? preferred : "/bin/zsh"
        let env = ["HOME=\(home)", "USER=\(user)", "LOGNAME=\(user)", "SHELL=\(shell)",
                   "PATH=/usr/bin:/bin:/usr/sbin:/sbin", "TMPDIR=\(NSTemporaryDirectory())", "LANG=en_US.UTF-8"]
        let args = ["-" + URL(fileURLWithPath: shell).lastPathComponent, "-c", command]

        var actions: posix_spawn_file_actions_t?
        try check(posix_spawn_file_actions_init(&actions), "Preparing command pipes")
        defer { posix_spawn_file_actions_destroy(&actions) }
        for (fd, target) in zip(pipes.childEnds, [Int32(0), 1, 2]) {
            try check(posix_spawn_file_actions_adddup2(&actions, fd, target), "Preparing command pipes")
            try check(posix_spawn_file_actions_addclose(&actions, fd), "Closing the original command pipe")
        }
        try check(posix_spawn_file_actions_addchdir_np(&actions, home), "Setting the command folder")

        var attributes: posix_spawnattr_t?
        try check(posix_spawnattr_init(&attributes), "Preparing command attributes")
        defer { posix_spawnattr_destroy(&attributes) }
        var defaults = sigset_t()
        var mask = sigset_t()
        sigfillset(&defaults)
        sigemptyset(&mask)
        try check(posix_spawnattr_setsigdefault(&attributes, &defaults), "Setting command signal defaults")
        try check(posix_spawnattr_setsigmask(&attributes, &mask), "Setting the command signal mask")
        let flags = POSIX_SPAWN_SETSID | POSIX_SPAWN_CLOEXEC_DEFAULT | POSIX_SPAWN_SETSIGDEF | POSIX_SPAWN_SETSIGMASK
        try check(posix_spawnattr_setflags(&attributes, Int16(truncatingIfNeeded: flags)), "Setting command flags")

        // RTLD_DEFAULT is a C pointer macro. Command launch requires privacy responsibility to be disclaimed.
        let defaultSymbols = UnsafeMutableRawPointer(bitPattern: -2)
        guard let symbol = dlsym(defaultSymbols, "responsibility_spawnattrs_setdisclaim") else {
            throw MacCommandLaunchError("The Mac cannot start a command without inheriting SHAFT's permissions.")
        }
        typealias Disclaim = @convention(c) (UnsafeMutablePointer<posix_spawnattr_t?>, Int32) -> Int32
        try check(unsafeBitCast(symbol, to: Disclaim.self)(&attributes, 1), "Disclaiming command permissions")

        var pid: pid_t = 0
        try withCStringArray(args) { argv in
            try withCStringArray(env) { envp in
                try check(posix_spawn(&pid, shell, &actions, &attributes, argv, envp), "Starting the command")
            }
        }
        return pid
    }

    private static func check(_ code: Int32, _ operation: String) throws {
        if code != 0 { throw MacCommandLaunchError(operation, code) }
    }

    private static func withCStringArray<T>(
        _ strings: [String], _ body: (UnsafeMutablePointer<UnsafeMutablePointer<CChar>?>) throws -> T
    ) throws -> T {
        var pointers = strings.map { strdup($0) }
        defer { for pointer in pointers { free(pointer) } }
        guard pointers.allSatisfy({ $0 != nil }) else { throw MacCommandLaunchError("Preparing command text", ENOMEM) }
        pointers.append(nil)
        return try pointers.withUnsafeMutableBufferPointer { try body($0.baseAddress!) }
    }
}

private final class SpawnPipes {
    private var fds: [Int32] = []
    var childEnds: [Int32] { [fds[0], fds[3], fds[5]] }

    init() throws {
        do {
            for _ in 0..<3 {
                var pipeFDs = [Int32](repeating: -1, count: 2)
                guard pipe(&pipeFDs) == 0 else { throw MacCommandLaunchError("Opening command pipes", errno) }
                fds.append(contentsOf: pipeFDs)
                for index in (fds.count - 2)..<fds.count {
                    let fd = fds[index]
                    if fd < 3 {
                        let moved = fcntl(fd, F_DUPFD_CLOEXEC, 3)
                        guard moved >= 0 else { throw MacCommandLaunchError("Moving a command pipe", errno) }
                        close(fd)
                        fds[index] = moved
                    } else if fcntl(fd, F_SETFD, FD_CLOEXEC) == -1 {
                        throw MacCommandLaunchError("Protecting a command pipe", errno)
                    }
                }
            }
            for fd in [fds[1], fds[2], fds[4]] {
                guard fcntl(fd, F_SETFL, O_NONBLOCK) != -1 else {
                    throw MacCommandLaunchError("Setting up command pipes", errno)
                }
            }
            guard fcntl(fds[1], F_SETNOSIGPIPE, 1) != -1 else {
                throw MacCommandLaunchError("Setting up command input", errno)
            }
        } catch {
            for fd in fds { close(fd) }
            fds.removeAll()
            throw error
        }
    }

    deinit { for fd in fds { close(fd) } }

    func takeParentEnds() -> (input: Int32, out: Int32, err: Int32) {
        for fd in childEnds { close(fd) }
        let ends = (fds[1], fds[2], fds[4])
        fds.removeAll()
        return ends
    }
}

/// A command's shell and all it started that can still be told to be its own.
private struct ProcessTree {
    let pid: pid_t
    private var known: Set<ProcessIdentity>

    init(pid: pid_t, root: ProcessIdentity?) {
        self.pid = pid
        known = root.map { [$0] } ?? []
    }

    var isAlive: Bool { known.contains { $0.isCurrent } }

    mutating func end(leaderIsOurs: Bool = false) {
        var signalled = Set<ProcessIdentity>()
        for _ in 0..<10 {
            sample(leaderIsOurs: leaderIsOurs)
            let targets = known.subtracting(signalled).filter { $0.isCurrent }
            if targets.isEmpty { break }
            for target in targets where target.isCurrent { _ = kill(target.pid, SIGKILL) }
            signalled.formUnion(targets)
        }
    }

    /// `leaderIsOurs`: the shell was not waited for yet, so nothing else can have its number. Later its session counts
    /// only while a process known to be of it lives: macOS gives no process the number of a session still in use.
    /// A child that ends by itself between the last look and `kill` leaves an instant in which its number could be
    /// another's: macOS has no call that signals a process by more than its number.
    mutating func sample(leaderIsOurs: Bool) {
        let processes = ProcessIdentity.snapshot()
        known = known.filter { $0.isCurrent }
        if leaderIsOurs, let root = processes.first(where: { $0.identity.pid == pid }) {
            known.insert(root.identity)
        }
        var parents = Dictionary(uniqueKeysWithValues: known.map { ($0.pid, $0) })
        let hasSession = leaderIsOurs || known.contains { getsid($0.pid) == pid }
        var changed = true
        while changed {
            changed = false
            for process in processes where parents[process.identity.pid] == nil {
                let identity = process.identity
                let child = parents[process.parent].map { identity.startedAfterOrWith($0) } ?? false
                if child || (hasSession && getsid(identity.pid) == pid) {
                    parents[identity.pid] = identity
                    changed = true
                }
            }
        }
        known = Set(parents.values)
    }
}

struct ProcessIdentity: Codable, Hashable, Sendable {
    let pid: pid_t
    let seconds: UInt64
    let microseconds: UInt64

    var isCurrent: Bool { Self.read(pid)?.identity == self }

    static func of(_ pid: pid_t) -> Self? { read(pid)?.identity }

    func startedAfterOrWith(_ other: Self) -> Bool {
        (seconds, microseconds) >= (other.seconds, other.microseconds)
    }

    static func snapshot() -> [(identity: Self, parent: pid_t)] {
        let size = proc_listpids(UInt32(PROC_ALL_PIDS), 0, nil, 0)
        guard size > 0 else { return [] }
        var pids = [pid_t](repeating: 0, count: Int(size) / MemoryLayout<pid_t>.stride + 256)
        let copied = pids.withUnsafeMutableBytes {
            proc_listpids(UInt32(PROC_ALL_PIDS), 0, $0.baseAddress, Int32($0.count))
        }
        guard copied > 0 else { return [] }
        return pids.prefix(Int(copied) / MemoryLayout<pid_t>.stride).compactMap(read)
    }

    private static func read(_ pid: pid_t) -> (identity: Self, parent: pid_t)? {
        guard pid > 0 else { return nil }
        var info = proc_bsdinfo()
        let size = Int32(MemoryLayout<proc_bsdinfo>.size)
        guard proc_pidinfo(pid, PROC_PIDTBSDINFO, 0, &info, size) == size, info.pbi_uid == getuid() else {
            return nil
        }
        return (Self(pid: pid, seconds: info.pbi_start_tvsec, microseconds: info.pbi_start_tvusec),
                pid_t(info.pbi_ppid))
    }
}
#endif
