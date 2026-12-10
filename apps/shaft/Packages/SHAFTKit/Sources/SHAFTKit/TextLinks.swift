import Foundation

public enum TextLinks {
    private static let detector = try? NSDataDetector(types: NSTextCheckingResult.CheckingType.link.rawValue)
    // The detector skips HTTP URLs with user info.
    private static let userInfo = try? NSRegularExpression(
        pattern: #"(?i)(?<![\w/@])https?://[^\s/<>?#@]+@[^\s<>]+"#
    )

    public static func attributed(_ text: String) -> AttributedString {
        var result = AttributedString(text)
        for (range, url) in matches(in: text) {
            if let range = Range(range, in: result) {
                result[range].link = url
            }
        }
        return result
    }

    public static func urls(in texts: String...) -> [URL] {
        var seen = Set<URL>()
        return texts.flatMap { matches(in: $0).map(\.url) }.filter { seen.insert($0).inserted }
    }

    public static func label(for url: URL) -> String {
        let host = url.host() ?? ""
        return host.lowercased().hasPrefix("www.") ? String(host.dropFirst(4)) : host
    }

    private static func matches(in text: String) -> [(range: Range<String.Index>, url: URL)] {
        let range = NSRange(text.startIndex..<text.endIndex, in: text)
        let explicit = userInfo?.matches(in: text, range: range) ?? []
        let detected = (detector?.matches(in: text, range: range) ?? []).filter { match in
            !explicit.contains { NSIntersectionRange($0.range, match.range).length > 0 }
        }
        return (explicit + detected).sorted { $0.range.location < $1.range.location }.compactMap { match in
            guard let range = Range(match.range, in: text) else { return nil }
            let detectedURL = match.url
            if let detectedURL {
                let scheme = detectedURL.scheme?.lowercased()
                guard scheme == "http" || scheme == "https" else { return nil }
            }
            let source = text[range]
            let trimmed = trimPunctuation(source)
            let url: URL?
            if trimmed == source, let detectedURL {
                url = detectedURL
            } else {
                let address = trimmed.lowercased()
                let prefix = address.hasPrefix("http://") || address.hasPrefix("https://") ? "" : "http://"
                url = URL(string: prefix + trimmed)
            }
            guard let url, let host = url.host(), !host.isEmpty else { return nil }
            return (trimmed.startIndex..<trimmed.endIndex, url)
        }
    }

    private static func trimPunctuation(_ source: Substring) -> Substring {
        var excessClosings = source.reduce(0) { count, character in
            if character == ")" { return count + 1 }
            if character == "(" { return count - 1 }
            return count
        }
        var result = source
        while let last = result.last {
            if last == ")", excessClosings > 0 {
                excessClosings -= 1
            } else if !".,;:!?'\"".contains(last) {
                break
            }
            result = result.dropLast()
        }
        return result
    }
}

extension Reminder {
    public var links: [URL] { TextLinks.urls(in: title, body ?? "") }
}
