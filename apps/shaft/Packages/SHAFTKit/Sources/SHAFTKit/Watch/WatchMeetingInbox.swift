import Foundation

/// Saves audio from WatchConnectivity before it removes its temporary file on return from the delegate.
public enum WatchMeetingInbox {
    private static let lock = NSLock()

    public static func accept(_ file: URL, transfer: WatchMeetingTransfer, into folder: URL) throws {
        guard WatchMeetingTransfer.isAudioName(transfer.name) else { throw CocoaError(.fileWriteInvalidFileName) }
        let manager = FileManager.default
        let audio = folder.appendingPathComponent(transfer.name)
        try lock.withLock {
            let record = audio.appendingPathExtension(MeetingUploader.recordExtension)
            if manager.fileExists(atPath: audio.path) || manager.fileExists(atPath: record.path) {
                if file.standardizedFileURL != audio.standardizedFileURL { try? manager.removeItem(at: file) }
                return
            }
            _ = try MeetingSidecar.decode(transfer.sidecar)
            try manager.createDirectory(at: folder, withIntermediateDirectories: true)
            let sidecar = MeetingSidecar.url(for: audio)
            let previous = try? Data(contentsOf: sidecar)
            // The uploader scans for audio. Publish the sidecar first so a scan never recovers an unfinished copy.
            try transfer.sidecar.write(to: sidecar, options: .atomic)
            do {
                try manager.moveItem(at: file, to: audio)
            } catch {
                if let previous { try previous.write(to: sidecar, options: .atomic) }
                else { try manager.removeItem(at: sidecar) }
                throw error
            }
        }
    }
}
