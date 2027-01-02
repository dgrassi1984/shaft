#if os(macOS)
import Darwin
import Foundation

struct MacCommandHistory {
    let file: URL

    func load() throws -> [MacCommandHost.Run] {
        do {
            return try JSONDecoder().decode([MacCommandHost.Run].self, from: Data(contentsOf: file))
        } catch let error as CocoaError where error.code == .fileReadNoSuchFile {
            return []
        }
    }

    /// Keep the previous history until the complete replacement has been made private.
    func save(_ runs: [MacCommandHost.Run]) throws {
        let data = try JSONEncoder().encode(runs)
        let folder = file.deletingLastPathComponent()
        let fm = FileManager.default
        try fm.createDirectory(at: folder, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        try fm.setAttributes([.posixPermissions: 0o700], ofItemAtPath: folder.path)
        let temp = folder.appending(path: ".mac-commands-" + UUID().uuidString)
        let fd = open(temp.path, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0o600)
        guard fd >= 0 else { throw fileError() }
        defer {
            close(fd)
            unlink(temp.path)
        }
        try data.withUnsafeBytes { bytes in
            guard let start = bytes.baseAddress else { return }
            var written = 0
            while written < bytes.count {
                let count = Darwin.write(fd, start.advanced(by: written), bytes.count - written)
                if count < 0, errno == EINTR { continue }
                guard count > 0 else { throw fileError() }
                written += count
            }
        }
        guard fsync(fd) == 0, rename(temp.path, file.path) == 0 else { throw fileError() }
    }

    private func fileError() -> POSIXError { POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO) }
}
#endif
