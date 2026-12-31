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
    /// The question card's `file` when answering a file-request card; nil for an ordinary marked PDF.
    public var card: String?
    /// True only when the operator chose to send a signature request as signed.
    public var signed: Bool?

    public init(mid: String, text: String, cid: String?, source: String, sha256: String, pageCount: Int,
                pages: [Int: Data], card: String? = nil, signed: Bool? = nil) {
        self.mid = mid
        self.text = text
        self.cid = cid
        self.source = source
        self.sha256 = sha256
        self.pageCount = pageCount
        self.pages = pages
        self.card = card
        self.signed = signed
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
        if let card = marked.card, !card.isEmpty { form.addField("card", card) }
        if marked.signed == true { form.addField("signed", "1") }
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

/// Ink not sent yet, kept on the device by PDF source, contents and chat. Sent pages are removed after delivery.
/// Discarding, unpairing and expiry remove kept ink, which may include signatures.
public struct MarkDraft: Sendable {
    private struct Sending: Codable { var mid: String; var digest: String; var text: String }

    static let keep: TimeInterval = 30 * 24 * 3600
    // The startup sweep runs off the main actor. It must see a draft before or after a write.
    private static let disk = NSLock()
    private let folder: URL

    public init(origin: URL, instance: String, cid: String?, source: String, sha256: String, card: String? = nil,
                directory: URL? = nil) throws {
        try LocalFiles.checkInstance(instance)
        let all = try Self.marks(origin: origin, directory: directory)
        try FileManager.default.createDirectory(at: all, withIntermediateDirectories: true)
        try Self.excludeFromBackup(all)
        Self.prune(all, before: Date(timeIntervalSinceNow: -Self.keep))
        let chat = cid ?? ""
        // A card's ink is its own: opened later from the closed card, the PDF must not bring back a signature.
        let asked = card.map { "\u{0}\($0)" } ?? ""
        let key = MarkedPDF.digest(Data("\(chat.utf8.count):\(chat)\(source)\(asked)".utf8)).prefix(16)
        folder = all.appending(path: "\(instance)-\(sha256)-\(key)",
                               directoryHint: .isDirectory)
    }

    /// The ink by page number, as `save` got it.
    public func load() -> [Int: Data] {
        var unreadable: Set<Int> = []
        return (try? load(unreadable: &unreadable)) ?? [:]
    }

    public func load(unreadable: inout Set<Int>) throws -> [Int: Data] {
        let files: [URL]
        do {
            files = try FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil)
        } catch let error as CocoaError where error.code == .fileNoSuchFile || error.code == .fileReadNoSuchFile {
            return [:]
        }
        var pages: [Int: Data] = [:]
        for file in files {
            guard file.pathExtension == "ink", let number = Int(file.deletingPathExtension().lastPathComponent) else { continue }
            do { pages[number] = try Data(contentsOf: file) }
            catch { unreadable.insert(number) }
        }
        return pages
    }

    /// Keep a page's ink; nil when it has none left.
    public func save(_ ink: Data?, page: Int) throws {
        Self.disk.lock()
        defer { Self.disk.unlock() }
        let file = folder.appending(path: "\(page).ink")
        guard let ink else {
            try Self.remove(file)
            return
        }
        try createFolder()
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

    /// The id to send `ink` with: the same for the same ink, words and signed choice, so a try whose answer was lost
    /// is not sent twice, while changing signed vs unsigned sends a fresh request. The ink is the caller's, never what
    /// is on disk: a page that could not be kept would pass for sent.
    public func mid(text: String, ink: [Int: Data], signed: Bool = false) throws -> String {
        var hash = SHA256()
        hash.update(data: Data("\(text)\u{0}\(signed ? "signed\u{0}" : "")".utf8))
        for (number, data) in ink.sorted(by: { $0.key < $1.key }) {
            hash.update(data: Data("\(number):\(data.count):".utf8))
            hash.update(data: data)
        }
        let digest = hash.finalize().map { String(format: "%02x", $0) }.joined()
        Self.disk.lock()
        defer { Self.disk.unlock() }
        if let last, last.digest == digest { return last.mid }
        let next = Sending(mid: OutgoingMessage.newMid(), digest: digest, text: text)
        try createFolder()
        try JSONEncoder().encode(next).write(to: folder.appending(path: "sending.json"), options: .atomic)
        return next.mid
    }

    public func clear() throws {
        try Self.disk.withLock { try Self.remove(folder) }
    }

    public func clear(sentPages: Set<Int>) throws {
        try Self.disk.withLock {
            for number in sentPages { try Self.remove(folder.appending(path: "\(number).ink")) }
            try Self.remove(folder.appending(path: "sending.json"))
        }
    }

    private func createFolder() throws {
        // An open PDF cannot recreate the server's marks folder after unpairing.
        do { try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: false) }
        catch let error as CocoaError where error.code == .fileWriteFileExists {}
    }

    private static func remove(_ url: URL) throws {
        do { try FileManager.default.removeItem(at: url) }
        catch let error as CocoaError where error.code == .fileNoSuchFile || error.code == .fileReadNoSuchFile {}
    }

    private static func marks(origin: URL, directory: URL?) throws -> URL {
        try LocalFiles.namespaced((directory ?? LocalFiles.root()).appending(path: "marks"), origin: origin)
    }

    static func removeAll(origin: URL, directory: URL?) throws {
        try disk.withLock { try remove(marks(origin: origin, directory: directory)) }
    }

    public static func pruneAll(directory: URL? = nil) {
        guard let root = try? (directory ?? LocalFiles.root()),
              let servers = try? FileManager.default.contentsOfDirectory(at: root.appending(path: "servers"),
                                                                          includingPropertiesForKeys: nil) else { return }
        let date = Date(timeIntervalSinceNow: -keep)
        for server in servers {
            let all = server.appending(path: "marks", directoryHint: .isDirectory)
            try? excludeFromBackup(all)
            prune(all, before: date)
        }
    }

    private static func excludeFromBackup(_ folder: URL) throws {
        var folder = folder
        var values = URLResourceValues()
        values.isExcludedFromBackup = true
        try folder.setResourceValues(values)
    }

    private static func prune(_ all: URL, before date: Date) {
        disk.lock()
        defer { disk.unlock() }
        let folders = (try? FileManager.default.contentsOfDirectory(at: all, includingPropertiesForKeys: nil)) ?? []
        for folder in folders {
            guard let files = try? FileManager.default.contentsOfDirectory(
                at: folder, includingPropertiesForKeys: [.contentModificationDateKey]) else { continue }
            let dates = files.compactMap { try? $0.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate }
            if dates.count == files.count, dates.allSatisfy({ $0 < date }) { try? remove(folder) }
        }
    }
}
