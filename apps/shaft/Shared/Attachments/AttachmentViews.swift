import ImageIO
#if os(iOS)
import PDFKit
#endif
import SHAFTKit
import SwiftUI

/// Files the chat shows (§4.4 attachments, §8): thumbnails request a server preview and decode it at display size.
/// Originals open as Markdown pages, in the file preview sheet on macOS, or in Quick Look on iOS.
@MainActor
final class AttachmentLoader {
    static let shared = AttachmentLoader()
    private let data = NSCache<NSString, NSData>()
    private var files: [String: URL] = [:]
    private let thumbnails = NSCache<NSString, CGImage>()
    private var generation = UUID()
    private var running: [String: Task<Data, any Error>] = [:]

    private init() {
        data.totalCostLimit = 32 * 1024 * 1024
        thumbnails.totalCostLimit = 16 * 1024 * 1024
    }

    func clear() {
        generation = UUID()
        running.values.forEach { $0.cancel() }
        running.removeAll()
        data.removeAllObjects()
        files.removeAll()
        thumbnails.removeAllObjects()
        try? FileManager.default.removeItem(at: FileManager.default.temporaryDirectory.appending(path: "SHAFT-files"))
    }

    private func key(_ url: String, client: APIClient) -> String {
        let base = client.credential.baseURL
        let scheme = base.scheme?.lowercased() ?? ""
        return "\(scheme)://\(base.host?.lowercased() ?? ""):\(base.port ?? (scheme == "https" ? 443 : 80))|\(url)"
    }

    /// The bytes of a server-relative URL, from memory after the first fetch.
    func data(_ url: String, client: APIClient) async throws -> Data {
        let key = key(url, client: client)
        if let cached = data.object(forKey: key as NSString) { return cached as Data }
        return try await fetch(url, client: client, key: key, cacheBytes: true)
    }

    private func fetch(_ url: String, client: APIClient, key: String, cacheBytes: Bool) async throws -> Data {
        let generation = generation
        if let task = running[key] { return try await task.value }
        let task = Task { try await client.download(url).data }
        running[key] = task
        defer { if self.generation == generation { running[key] = nil } }
        let fetched = try await task.value
        guard self.generation == generation else { throw CancellationError() }
        if cacheBytes {
            data.setObject(fetched as NSData, forKey: key as NSString, cost: fetched.count)
        }
        return fetched
    }

    /// The thumbnail's frame: the picture's own shape within `side`, never narrower or lower than a finger. A square
    /// frame around a portrait screenshot left margins beside it where a tap did nothing.
    static func thumbnailSize(width: Int, height: Int, side: CGFloat) -> CGSize {
        guard width > 0, height > 0 else { return CGSize(width: side, height: side) }
        let scale = side / CGFloat(max(width, height))
        return CGSize(width: max(44, CGFloat(width) * scale), height: max(44, CGFloat(height) * scale))
    }

    /// A picture at most `side` points wide or tall, decoded off the main thread.
    func thumbnail(_ url: String, client: APIClient, side: CGFloat, scale: CGFloat) async throws -> CGImage {
        let generation = generation
        let pixels = Int(side * scale)
        let originalKey = key(url, client: client)
        let key = "\(originalKey)#\(pixels)"
        if let cached = thumbnails.object(forKey: key as NSString) { return cached }
        let bytes: Data
        if let original = data.object(forKey: originalKey as NSString) {
            bytes = original as Data
        } else {
            let preview = APIClient.attachmentPreviewURL(url, pixels: max(1, pixels))
            // Older servers can answer with the original. Keep only the decoded thumbnail from this fetch.
            bytes = try await fetch(preview, client: client, key: "preview|\(key)", cacheBytes: false)
        }
        let image = try await Task.detached(priority: .userInitiated) { () throws -> CGImage in
            guard let source = CGImageSourceCreateWithData(bytes as CFData, nil),
                  let image = CGImageSourceCreateThumbnailAtIndex(source, 0, [
                      kCGImageSourceCreateThumbnailFromImageAlways: true,
                      kCGImageSourceCreateThumbnailWithTransform: true,
                      kCGImageSourceThumbnailMaxPixelSize: pixels,
                  ] as CFDictionary) else {
                throw APIError.decoding(path: url, message: "not a picture")
            }
            return image
        }.value
        guard self.generation == generation else { throw CancellationError() }
        thumbnails.setObject(image, forKey: key as NSString, cost: image.bytesPerRow * image.height)
        return image
    }

    #if os(macOS)
    /// The thumbnail already displayed in the feed, if it is still cached.
    func cachedThumbnail(_ url: String, client: APIClient, side: CGFloat, scale: CGFloat) -> CGImage? {
        thumbnails.object(forKey: "\(key(url, client: client))#\(Int(side * scale))" as NSString)
    }
    #endif

    /// The local copy, if it has already been written.
    func cachedFile(_ url: String, client: APIClient) -> URL? {
        guard let local = files[key(url, client: client)],
              FileManager.default.fileExists(atPath: local.path) else { return nil }
        return local
    }

    /// A local copy under its own name, for file preview, Share and drag out.
    func file(_ url: String, name: String, client: APIClient) async throws -> URL {
        let generation = generation
        if let local = cachedFile(url, client: client) { return local }
        let bytes = try await data(url, client: client)
        guard self.generation == generation else { throw CancellationError() }
        // Concurrent callers share the fetch through data(). Only the first needs to write the file.
        if let local = cachedFile(url, client: client) { return local }
        let key = key(url, client: client)
        let local = try Self.write(bytes, name: name, key: key)
        files[key] = local
        return local
    }

    /// An instance can edit a linked file between taps.
    func instanceFile(_ path: String, instance: String, client: APIClient) async throws -> URL {
        let generation = generation
        let file = try await client.instanceFile(instance, path: path)
        guard generation == self.generation else { throw CancellationError() }
        let name = file.filename ?? (path as NSString).lastPathComponent
        return try Self.write(file.data, name: name, key: UUID().uuidString)
    }

    static func safeName(_ name: String) -> String {
        let safe = name.replacingOccurrences(of: "/", with: "_")
        return safe.isEmpty || safe == "." || safe == ".." ? "file" : safe
    }

    /// Bytes the app holds as a file named `name`.
    static func write(_ bytes: Data, name: String, key: String) throws -> URL {
        let folder = FileManager.default.temporaryDirectory
            .appending(path: "SHAFT-files", directoryHint: .isDirectory)
            .appending(path: String(UInt64(bitPattern: Int64(key.hashValue))), directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let local = folder.appending(path: safeName(name))
        try bytes.write(to: local, options: .atomic)
        return local
    }
}

/// Where the feed's file taps go: the file preview of the chat screen. A Markdown file opens as a page of its own
/// (`page`), any other in the system's preview (`url`): the choice is made here, since iOS presents the two differently.
@MainActor
@Observable
final class FilePreview {
    let zipper = AttachmentZipper()
    /// Whether this screen can send ink back on a PDF: a chat's can, on iPhone and iPad.
    private let marksPDFs: Bool
    var url: URL?
    var pdf: PDFToMark?
    var page: MarkdownPage?
    var mail: MailPreviewRequest?
    var loading: String?
    private(set) var downloadingLink = false
    var error: String? { didSet { wordFallback = nil } }
    private(set) var wordFallback: Attachment?

    var showing: Bool { url != nil || page != nil || mail != nil || pdf != nil }

    init(marksPDFs: Bool = false) {
        self.marksPDFs = marksPDFs
    }

    func open(_ attachment: Attachment, client: APIClient, request: PDFMarkRequest? = nil) {
        guard !downloadingLink, pdf == nil else { return }
        loading = attachment.name
        Task {
            do {
                let file = try await AttachmentLoader.shared.file(attachment.url, name: attachment.name, client: client)
                error = nil
                // A slow download must not take the place of a PDF opened meanwhile, which may have ink on it.
                if pdf == nil { show(file, source: attachment.url, request: request) }
            } catch {
                // The pairing changed and the loader dropped its files (it throws a cancellation): nothing failed.
                if let failure = APIError.from(error) { self.error = "Could not open \(attachment.name): \(failure.message)" }
            }
            loading = nil
        }
    }

    func openMail(_ url: URL, instance: String, client: APIClient, openGmail: @escaping @MainActor (URL) -> Void) {
        guard !showing, !downloadingLink else { return }
        mail = MailPreviewRequest(url: url, instance: instance, client: client, openGmail: openGmail)
    }

    func openInstanceFile(_ path: String, instance: String, client: APIClient) {
        guard loading == nil, !showing else { return }
        loading = (path as NSString).lastPathComponent
        downloadingLink = true
        error = nil
        Task {
            defer {
                loading = nil
                downloadingLink = false
            }
            do {
                show(try await AttachmentLoader.shared.instanceFile(path, instance: instance, client: client),
                     source: APIClient.instanceFileURL(instance, path: path))
            } catch {
                if let failure = APIError.from(error) { self.error = failure.message }
            }
        }
    }

    func openWord(_ attachment: Attachment, instance: String, client: APIClient, opened: @escaping (String) -> Void) {
        guard loading == nil else { return }
        loading = attachment.name
        Task {
            do {
                let answer = try await client.openWord(instance, attachment: attachment.url)
                loading = nil
                error = nil
                opened(answer.slug)
            } catch {
                loading = nil
                guard let failure = APIError.from(error) else { return }
                if failure.status == 404 || failure.status == 405 {
                    open(attachment, client: client)
                } else {
                    self.error = failure.message
                    if failure.status == 409 { wordFallback = attachment }
                }
            }
        }
    }

    func open(local: URL) {
        show(local)
    }

    func close() {
        url = nil
        page = nil
        mail = nil
        pdf = nil
    }

    /// `source`: the server's URL for the file, nil for one only this device has.
    private func show(_ file: URL, source: String? = nil, request: PDFMarkRequest? = nil) {
        #if os(iOS)
        // One with a password, or that PDFKit cannot read, opens in Quick Look, which asks for the password.
        // A request is answered from an ended chat too: the server takes it to Main.
        if marksPDFs || request != nil, let source, file.pathExtension.lowercased() == "pdf",
           let document = PDFDocument(url: file), !document.isLocked, document.pageCount > 0 {
            pdf = PDFToMark(file: file, source: source, request: request)
            return
        }
        #endif
        if let text = MarkdownFile.text(at: file) {
            page = MarkdownPage(file: file, text: text)
        } else {
            url = file
        }
    }
}

/// Context when `PDFMarkScreen` is opened to answer a file-request card.
struct PDFMarkRequest: Equatable, Sendable {
    let card: String
    let purpose: String?
    let pages: [Int]

    var isSignature: Bool { purpose == "signature" }
    var firstPage: Int? { pages.first }
}

/// A PDF the operator can write on and send back.
struct PDFToMark: Identifiable, Sendable {
    let file: URL
    let source: String
    var request: PDFMarkRequest? = nil
    var id: String { "\(file.path)|\(request?.card ?? "")" }
}

/// A Markdown file, read, to show.
struct MarkdownPage: Identifiable, Equatable {
    let file: URL
    let text: String
    var id: URL { file }
}


struct MailPreviewRequest: Identifiable {
    let id = UUID()
    let url: URL
    let instance: String
    let client: APIClient
    let openGmail: @MainActor (URL) -> Void
}
