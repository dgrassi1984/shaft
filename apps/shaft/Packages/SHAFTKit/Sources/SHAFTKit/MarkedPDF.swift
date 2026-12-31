import CryptoKit
import Foundation

/// The ink the operator put on a PDF, on its way back to the instance. The app never sends a PDF: the server
/// puts each page's picture on the file it has, so what comes back is that file and nothing else.
public struct MarkedPDF: Sendable, Equatable {
    /// The app shows a page at most this many pixels wide or tall when it sends its ink (the server's limit).
    public static let maxPixels = 4096

    public var mid: String
    public var text: String
    public var cid: String?
    /// The server-relative URL the PDF was opened at.
    public var source: String
    /// Of the bytes the ink was drawn on: a file that changed since is refused.
    public var sha256: String
    public var pageCount: Int
    /// Transparent PNGs by page number, from 1.
    public var pages: [Int: Data]

    public init(mid: String, text: String, cid: String?, source: String, sha256: String, pageCount: Int,
                pages: [Int: Data]) {
        self.mid = mid
        self.text = text
        self.cid = cid
        self.source = source
        self.sha256 = sha256
        self.pageCount = pageCount
        self.pages = pages
    }

    public static func digest(_ data: Data) -> String {
        SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
    }

    /// Pixels per point for a page's picture: three, or fewer where a large sheet would pass the limit.
    public static func scale(width: Double, height: Double) -> Double {
        min(3, Double(maxPixels) / max(width, height, 1))
    }

    /// How a page `width` by `height` points looks once turned `turned` degrees clockwise, as its file says: its size,
    /// and where a point of the unturned page goes (both measured down from the top left).
    public static func shown(width: Double, height: Double, turned: Int) -> (size: CGSize, turn: CGAffineTransform) {
        switch ((turned % 360) + 360) % 360 {
        case 90: (CGSize(width: height, height: width), CGAffineTransform(a: 0, b: 1, c: -1, d: 0, tx: height, ty: 0))
        case 180: (CGSize(width: width, height: height), CGAffineTransform(a: -1, b: 0, c: 0, d: -1, tx: width, ty: height))
        case 270: (CGSize(width: height, height: width), CGAffineTransform(a: 0, b: -1, c: 1, d: 0, tx: 0, ty: width))
        default: (CGSize(width: width, height: height), .identity)
        }
    }
}

extension APIClient {
    /// The URL of a file in an instance's folder, as `MarkedPDF.source` names it.
    public static func instanceFileURL(_ instance: String, path: String) -> String {
        var url = URLComponents()
        url.path = "/app/v1/file/instance/\(instance)"
        url.queryItems = [URLQueryItem(name: "path", value: path)]
        // The server reads "+" in a query as a space.
        url.percentEncodedQuery = url.percentEncodedQuery?.replacingOccurrences(of: "+", with: "%2B")
        return url.string ?? url.path
    }

    /// Send the ink on a PDF back (§6). The same `mid` again never sends twice.
    public func sendMarked(_ instance: String, _ marked: MarkedPDF) async throws -> SendResponse {
        let path = "/app/v1/chat/\(instance)/marked"
        var form = MultipartForm()
        form.addField("mid", marked.mid)
        form.addField("text", marked.text)
        if let cid = marked.cid, !cid.isEmpty { form.addField("cid", cid) }
        form.addField("source", marked.source)
        form.addField("sha256", marked.sha256)
        form.addField("page_count", String(marked.pageCount))
        form.addField("surface", String(decoding: try Self.encode(MessageSurface.device, path: path), as: UTF8.self))
        for (number, png) in marked.pages.sorted(by: { $0.key < $1.key }) {
            form.addFile("file", filename: "page-\(number).png", mimeType: "image/png", data: png)
        }
        var request = makeRequest("POST", path)
        request.setValue(form.contentType, forHTTPHeaderField: "Content-Type")
        request.httpBody = form.body()
        request.timeoutInterval = 300
        let (data, _) = try await send(request, path: path)
        return try Self.decode(data, path: path)
    }
}

/// Ink not sent yet, kept on the device by the file it was drawn on and the chat it goes back to: closing the screen, a call or a crash loses
/// nothing. It holds what the operator wrote, a signature included, so it goes as soon as the server has the marks,
/// when they discard it, and after 30 days.
public struct MarkDraft: Sendable {
    private struct Sending: Codable { var mid: String; var digest: String; var text: String }

    static let keep: TimeInterval = 30 * 24 * 3600
    private let folder: URL

    public init(origin: URL, instance: String, cid: String?, sha256: String, directory: URL? = nil) throws {
        try LocalFiles.checkInstance(instance)
        let all = try LocalFiles.namespaced((directory ?? LocalFiles.root()).appending(path: "marks"), origin: origin)
        Self.prune(all, before: Date(timeIntervalSinceNow: -Self.keep))
        folder = all.appending(path: "\(instance)-\(sha256)-\(MarkedPDF.digest(Data((cid ?? "").utf8)).prefix(16))",
                               directoryHint: .isDirectory)
    }

    /// The ink by page number, as `save` got it.
    public func load() -> [Int: Data] {
        let files = (try? FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil)) ?? []
        return files.reduce(into: [:]) { pages, file in
            guard file.pathExtension == "ink", let number = Int(file.deletingPathExtension().lastPathComponent),
                  let data = try? Data(contentsOf: file) else { return }
            pages[number] = data
        }
    }

    /// Keep a page's ink; nil when it has none left.
    public func save(_ ink: Data?, page: Int) throws {
        let file = folder.appending(path: "\(page).ink")
        guard let ink else {
            if FileManager.default.fileExists(atPath: file.path) { try FileManager.default.removeItem(at: file) }
            return
        }
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        #if os(iOS)
        try ink.write(to: file, options: [.atomic, .completeFileProtection])
        #else
        try ink.write(to: file, options: .atomic)
        #endif
    }

    /// The words of the last try, so another after reopening starts from the same.
    public var lastText: String? { last?.text }

    private var last: Sending? {
        (try? Data(contentsOf: folder.appending(path: "sending.json"))).flatMap { try? JSONDecoder().decode(Sending.self, from: $0) }
    }

    /// The id to send `ink` with: the same for the same ink and words, so a try whose answer was lost is not sent
    /// twice. The ink is the caller's, never what is on disk: a page that could not be kept would pass for sent.
    public func mid(text: String, ink: [Int: Data]) throws -> String {
        var hash = SHA256()
        hash.update(data: Data("\(text)\u{0}".utf8))
        for (number, data) in ink.sorted(by: { $0.key < $1.key }) {
            hash.update(data: Data("\(number):\(data.count):".utf8))
            hash.update(data: data)
        }
        let digest = hash.finalize().map { String(format: "%02x", $0) }.joined()
        if let last, last.digest == digest { return last.mid }
        let next = Sending(mid: OutgoingMessage.newMid(), digest: digest, text: text)
        try LocalFiles.write(JSONEncoder().encode(next), to: folder.appending(path: "sending.json"))
        return next.mid
    }

    public func clear() throws {
        if FileManager.default.fileExists(atPath: folder.path) { try FileManager.default.removeItem(at: folder) }
    }

    private static func prune(_ all: URL, before date: Date) {
        let folders = (try? FileManager.default.contentsOfDirectory(at: all, includingPropertiesForKeys: nil)) ?? []
        for folder in folders {
            let files = (try? FileManager.default.contentsOfDirectory(
                at: folder, includingPropertiesForKeys: [.contentModificationDateKey])) ?? []
            let last = files.compactMap { try? $0.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate }.max()
            if (last ?? .distantPast) < date { try? FileManager.default.removeItem(at: folder) }
        }
    }
}
