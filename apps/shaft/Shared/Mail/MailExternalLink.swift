import Foundation
import SHAFTKit

/// The links in an email that may be offered to open, after the operator has seen the address.
enum MailExternalLink {
    /// Not an address that reads as another one: a user name before the host, or a line break in a mailto.
    static func allows(_ url: URL) -> Bool {
        switch url.scheme?.lowercased() {
        case "http", "https": url.host()?.isEmpty == false && url.user() == nil && url.password() == nil
        case "mailto", "tel": url.absoluteString.range(of: "%0[ad]", options: [.regularExpression, .caseInsensitive]) == nil
        default: false
        }
    }

    static func attributed(_ text: String) -> AttributedString {
        var attributed = TextLinks.attributed(text, allowed: allows)
        for match in text.matches(of: /(?i)(?:^|[^\w\/@])((?:mailto|tel):[^\s<>"']+)/) {
            let raw = match.1
            let address = raw.trimmingCharacters(in: CharacterSet(charactersIn: ".,;!?)]"))
            let end = text.index(raw.startIndex, offsetBy: address.count)
            guard let url = URL(string: address), allows(url),
                  let range = Range(raw.startIndex..<end, in: attributed),
                  attributed[range].runs.allSatisfy({ $0.link == nil }) else { continue }
            attributed[range].link = url
        }
        return attributed
    }
}
