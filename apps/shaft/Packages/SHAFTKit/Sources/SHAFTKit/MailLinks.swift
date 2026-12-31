import Foundation

public enum MailLinks {
    public struct Box: Equatable, Sendable {
        public let url: URL
        public let label: String

        /// What the reply called the email, or nil when it wrote only the address. Not any URL scheme: "Re: hello" and
        /// "Invoice: March" read as one.
        public var name: String? {
            label.range(of: #"^https?://"#, options: [.regularExpression, .caseInsensitive]) == nil ? label : nil
        }
    }

    /// The same grammar as the server's `mail_preview.parse_link`: what one takes, so does the other.
    public static func isEmail(_ url: URL) -> Bool {
        guard url.scheme?.lowercased() == "https", url.host()?.lowercased() == "mail.google.com",
              url.user() == nil, url.password() == nil, url.port == nil,
              let parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
              parts.path.wholeMatch(of: /\/mail(?:\/u\/[^\/]+)?\/?/) != nil,
              let fragment = parts.fragment else { return false }
        let compose = parts.queryItems?.contains {
            let name = $0.name.lowercased()
            return name == "compose" || (name == "view" && $0.value?.lowercased() == "cm")
        } ?? false
        let segments = fragment.split(separator: "/", omittingEmptySubsequences: false)
        guard !compose, segments.count > 1, let folder = segments.first, !folder.isEmpty,
              !["drafts", "compose"].contains(folder.lowercased()),
              folder.lowercased() != "search" || segments.count > 2,
              let id = segments.last, (6...32).contains(id.utf8.count) else { return false }
        return id.utf8.allSatisfy { (48...57).contains($0) || (65...70).contains($0) || (97...102).contains($0) }
    }

    /// Take whole trailing paragraphs of standalone links. Keep the original text if there are too many.
    public static func split(_ markdown: String) -> (text: String, boxes: [Box]) {
        var boxes: [Box] = []
        var fence: (marker: Character, count: Int)?
        var paragraphAllowsBoxes = true
        var previousEnd = markdown.startIndex
        var textEnd = markdown.startIndex

        for line in markdown.split(omittingEmptySubsequences: false, whereSeparator: { $0 == "\n" || $0 == "\r" || $0 == "\r\n" }) {
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            let marker = trimmed.first
            let count = trimmed.prefix { $0 == marker }.count
            let suffix = trimmed.dropFirst(count)
            defer { if !trimmed.isEmpty { previousEnd = line.endIndex } }

            if let active = fence {
                if marker == active.marker, count >= active.count, suffix.allSatisfy(\.isWhitespace) {
                    fence = nil
                    paragraphAllowsBoxes = true
                }
                continue
            }
            if trimmed.isEmpty {
                paragraphAllowsBoxes = true
                continue
            }
            if let match = trimmed.wholeMatch(of: /^(?:(?:[-+*]|[0-9]{1,9}[.)])[ \t]+)?(`{3,}|~{3,})(.*)$/) {
                let run = match.1
                if let marker = run.first, marker == "~" || !match.2.contains("`") {
                    fence = (marker, run.count)
                }
            }

            if fence == nil, paragraphAllowsBoxes, !line.hasPrefix("    "), !line.hasPrefix("\t"),
               let box = standalone(trimmed) {
                if boxes.isEmpty { textEnd = previousEnd }
                if boxes.count <= 5 { boxes.append(box) }
            } else {
                paragraphAllowsBoxes = false
                boxes.removeAll()
            }
        }
        guard !boxes.isEmpty, boxes.count <= 5 else { return (markdown, []) }
        return (String(markdown[..<textEnd]), boxes)
    }

    private static func standalone(_ line: String) -> Box? {
        guard let match = line.wholeMatch(of: /^(?:[-+*][ \t]+)?(?:\[((?:[^\[\]\\]|\\.)+)\]\((?:<([^\s<>]+)>|([^\s<>()]+))\)|<([^\s<>]+)>|([^\s<>]+))$/),
              let address = match.2 ?? match.3 ?? match.4 ?? match.5,
              let url = URL(string: String(address), encodingInvalidCharacters: false),
              isEmail(url) else { return nil }
        return Box(url: url, label: match.1.map(String.init) ?? String(address))
    }
}
