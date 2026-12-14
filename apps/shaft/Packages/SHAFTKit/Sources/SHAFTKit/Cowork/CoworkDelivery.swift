import Foundation

/// The reply's delivery tag, as it comes in on the stream.
public enum CoworkDelivery {
    public enum Delivery: String, Sendable, CaseIterable {
        case done, voice, note
    }

    /// Nil until the beginning of the text says whether a tag is present.
    public static func parse(_ text: String) -> (Delivery?, body: String) {
        let start = text.drop(while: \.isWhitespace)
        let folded = start.lowercased()
        for delivery in Delivery.allCases {
            let tag = "[\(delivery.rawValue)]"
            if folded.hasPrefix(tag) {
                return (delivery, String(start.dropFirst(tag.count).drop(while: \.isWhitespace)))
            }
            if tag.hasPrefix(folded) { return (nil, text) }
        }
        return (.note, text)
    }
}
