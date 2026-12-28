import Foundation

/// The web addresses in plain text, found by the rule the web pages use (`web_md.linkify`): a written-out http(s)
/// address, without the punctuation that ends its sentence. Not NSDataDetector: it misses an address with a user name,
/// and then every address after it.
public enum TextLinks {
    private static let address = try? NSRegularExpression(pattern: #"(?<![\w/@="'])https?://[^\s<>]+"#,
                                                          options: .caseInsensitive)

    /// The text unchanged, its addresses as links: all of them, or those `allowed` takes.
    public static func attributed(_ text: String, allowed: (URL) -> Bool = { _ in true }) -> AttributedString {
        var result = AttributedString(text)
        for (range, url) in matches(in: text) {
            if allowed(url), let range = Range(range, in: result) {
                result[range].link = url
            }
        }
        return result
    }

    /// The distinct addresses, in order.
    public static func urls(in texts: String...) -> [URL] {
        var seen = Set<URL>()
        return texts.flatMap { matches(in: $0).map(\.url) }.filter { seen.insert($0).inserted }
    }

    /// Where the link goes: its real host, whatever a user name before it says.
    public static func label(for url: URL) -> String {
        let host = url.host(percentEncoded: false) ?? ""
        let short = host.dropFirst(4)
        return host.lowercased().hasPrefix("www.") && short.contains(".") ? String(short) : host
    }

    private static func matches(in text: String) -> [(range: Range<String.Index>, url: URL)] {
        let whole = NSRange(text.startIndex..<text.endIndex, in: text)
        return (address?.matches(in: text, range: whole) ?? []).compactMap { match in
            guard let range = Range(match.range, in: text) else { return nil }
            let found = trimmed(text[range])
            guard let url = URL(string: String(found)), let host = url.host(), !host.isEmpty else { return nil }
            return (found.startIndex..<found.endIndex, url)
        }
    }

    private static func trimmed(_ source: Substring) -> Substring {
        var result = source
        while let last = result.last,
              ".,;:!?'\"’”»…".contains(last)
                || last == ")" && result.count(where: { $0 == "(" }) < result.count(where: { $0 == ")" }) {
            result = result.dropLast()
        }
        return result
    }
}

extension Reminder {
    public var links: [URL] { TextLinks.urls(in: title, body ?? "") }
}
