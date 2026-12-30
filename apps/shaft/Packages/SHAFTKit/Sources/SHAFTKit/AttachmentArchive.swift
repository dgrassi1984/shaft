import Foundation

/// A message's files as one zip, made on this device from the same downloads that open them one by one.
public enum AttachmentArchive {
    public struct Archive: Sendable {
        public let data: Data
        public let name: String
        public let missing: [Missing]
    }

    public struct Missing: Sendable {
        public let name: String
        public let message: String
    }

    public struct AllRefused: LocalizedError {
        public let missing: [Missing]
        public var errorDescription: String? {
            AttachmentArchive.details(missing)
        }
    }

    /// Each missing file with why, one per line.
    public static func details(_ missing: [Missing]) -> String {
        missing.map { "\($0.name): \($0.message)" }.joined(separator: "\n")
    }

    /// The files' names inside the zip: each a plain file name, no two the same on a Mac's disk.
    public static func names(_ names: [String]) -> [String] {
        let cleaned = names.map(clean)
        let natural = Set(cleaned.map { comparisonKey(fit($0)) })
        var used: Set<String> = []
        return cleaned.map { name in
            var candidate = fit(name)
            if used.insert(comparisonKey(candidate)).inserted { return candidate }
            var number = 2
            repeat {
                candidate = fit(name, suffix: " \(number)")
                number += 1
            } while natural.contains(comparisonKey(candidate)) || !used.insert(comparisonKey(candidate)).inserted
            return candidate
        }
    }

    public static func title(instance: String, at date: Date, timeZone: TimeZone) -> String {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.calendar = Calendar(identifier: .gregorian)
        formatter.timeZone = timeZone
        formatter.dateFormat = "yyyy-MM-dd HH.mm"
        return fit(clean("\(instance) \(formatter.string(from: date))"))
    }

    public static func make(_ attachments: [Attachment], title: String, client: APIClient,
                            progress: @escaping @Sendable (Int) -> Void) async throws -> Archive {
        let base = FileManager.default.temporaryDirectory.appending(path: "SHAFT-files", directoryHint: .isDirectory)
        return try await make(attachments, title: title, client: client, base: base, progress: progress)
    }

    static func make(_ attachments: [Attachment], title: String, client: APIClient, base: URL,
                     progress: @escaping @Sendable (Int) -> Void) async throws -> Archive {
        let files = FileManager.default
        let root = base.appending(path: "zip-\(UUID())", directoryHint: .isDirectory)
        let title = fit(clean(title), limit: 255 - ".zip".utf8.count)
        let folder = root.appending(path: title, directoryHint: .isDirectory)
        let name = "\(title).zip"
        defer { try? files.removeItem(at: root) }
        try Task.checkCancellation()
        try files.createDirectory(at: folder, withIntermediateDirectories: true)
        var missing: [Missing] = []
        for (index, pair) in zip(attachments, names(attachments.map(\.name))).enumerated() {
            try Task.checkCancellation()
            let (attachment, entry) = pair
            do {
                try await client.download(attachment.url, to: folder.appending(path: entry, directoryHint: .notDirectory))
            } catch let error as APIError {
                guard let status = error.status, status != 401 else { throw error }
                missing.append(Missing(name: entry, message: error.message))
            }
            progress(index + 1)
        }
        try Task.checkCancellation()
        guard missing.count < attachments.count else { throw AllRefused(missing: missing) }
        let data = try await archive(folder, to: root.appending(path: name))
        try Task.checkCancellation()
        return Archive(data: data, name: name, missing: missing)
    }

    private static let zipQueue = DispatchQueue(label: "shaft.attachment-archive", qos: .userInitiated,
                                                attributes: .concurrent)

    private static func archive(_ folder: URL, to zip: URL) async throws -> Data {
        try await withCheckedThrowingContinuation { continuation in
            zipQueue.async {
                continuation.resume(with: Result {
                    var coordinationError: NSError?
                    var moveError: (any Error)?
                    NSFileCoordinator().coordinate(readingItemAt: folder, options: .forUploading,
                                                    error: &coordinationError) { uploaded in
                        do {
                            try FileManager.default.moveItem(at: uploaded, to: zip)
                        } catch {
                            moveError = error
                        }
                    }
                    if let coordinationError { throw coordinationError }
                    if let moveError { throw moveError }
                    // Mapped pages remain readable after the temporary archive is unlinked.
                    return try Data(contentsOf: zip, options: .alwaysMapped)
                })
            }
        }
    }

    private static func clean(_ name: String) -> String {
        let forbidden = CharacterSet(charactersIn: "/\\:").union(.controlCharacters).union(.newlines)
        var safe = ""
        for scalar in name.precomposedStringWithCanonicalMapping.unicodeScalars {
            if forbidden.contains(scalar) || scalar.properties.generalCategory == .format {
                safe.append("_")
            } else {
                safe.unicodeScalars.append(scalar)
            }
        }
        safe = safe.trimmingCharacters(in: .whitespacesAndNewlines)
        return safe.isEmpty || safe == "." || safe == ".." ? "file" : safe
    }

    private static func comparisonKey(_ name: String) -> String {
        name.folding(options: .caseInsensitive, locale: Locale(identifier: "en_US_POSIX"))
            .precomposedStringWithCanonicalMapping
    }

    private static func fit(_ name: String, suffix: String = "", limit: Int = 255) -> String {
        if suffix.isEmpty, name.utf8.count <= limit { return name }
        let budget = limit - suffix.utf8.count
        var stem = name
        var ext = ""
        if let dot = name.lastIndex(of: "."), dot != name.startIndex, dot != name.index(before: name.endIndex) {
            stem = String(name[..<dot])
            ext = String(name[dot...])
            if stem.utf8.count > budget - ext.utf8.count {
                ext = prefix(ext, bytes: budget - 4)
                if ext == "." { ext = "" }
            }
        }
        let base = prefix(stem, bytes: budget - ext.utf8.count)
        let fitted = ((base.isEmpty ? "file" : base) + suffix + ext).trimmingCharacters(in: .whitespacesAndNewlines)
        return fitted.isEmpty || fitted == "." || fitted == ".." ? "file" : fitted
    }

    private static func prefix(_ value: String, bytes: Int) -> String {
        var remaining = bytes
        return String(value.prefix { character in
            remaining -= String(character).utf8.count
            return remaining >= 0
        })
    }
}
