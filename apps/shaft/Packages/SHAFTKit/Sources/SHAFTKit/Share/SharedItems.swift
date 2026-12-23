import Foundation

/// One shared representation, after the extension has copied any borrowed file into its own container.
public enum SharedItem: Sendable, Equatable {
    case text(String)
    case url(URL)
    case file(OutgoingFile)
    case unsupported(String)
    case refused(String)
}

/// The shared text in host order, with the operator's optional line first, and the files sent by the composer.
public struct SharedItems: Sendable, Equatable {
    public static let maxFiles = 10
    public static let maxFileBytes = 20 * 1024 * 1024

    public static func fileCountMessage(_ count: Int) -> String? {
        count > maxFiles ? "SHAFT takes up to \(maxFiles) files at a time; you shared \(count)." : nil
    }

    public static func fileSizeMessage(name: String, bytes: Int) -> String? {
        bytes > maxFileBytes ? "\(name) is larger than 20 MB." : nil
    }

    public let text: String
    public let files: [OutgoingFile]
    public let unsupportedMessages: [String]
    public let refusalMessages: [String]

    public init(_ items: [SharedItem], note: String = "") {
        var lines = note.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? [] : [note]
        var files: [OutgoingFile] = []
        var unsupported: [String] = []
        var refusals: [String] = []
        for item in items {
            switch item {
            case .text(let text):
                if !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                    // Quoted: with it in his own lines, someone else's words would read as the operator's request.
                    lines += text.split(omittingEmptySubsequences: false, whereSeparator: \.isNewline).map { "> \($0)" }
                }
            case .url(let url): lines.append(url.absoluteString)
            case .file(let file): files.append(file)
            case .refused(let message): refusals.append(message)
            case .unsupported(let description): unsupported.append("Could not share \(description).")
            }
        }
        self.text = lines.joined(separator: "\n")
        self.files = files
        unsupportedMessages = unsupported
        if let message = Self.fileCountMessage(files.count) { refusals.append(message) }
        refusalMessages = refusals
    }

    public var isSendable: Bool {
        refusalMessages.isEmpty && (!text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || !files.isEmpty)
    }
}
