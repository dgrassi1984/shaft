import Foundation

/// The reply's delivery tag, as it comes in on the stream.
public enum CoworkDelivery {
    public enum Delivery: String, Sendable, CaseIterable {
        case done, voice, note
    }

    fileprivate static let tags: [(Delivery, String)] = {
        let names: [(Delivery, String)] = [
            (.voice, "voice"), (.voice, "voce"), (.done, "done"),
            (.done, "fatto"), (.note, "note"), (.note, "nota")
        ]
        return names.flatMap { delivery, name in [(delivery, "[\(name)]"), (delivery, "**[\(name)]**")] }
    }()

    /// Nil until the beginning of the text says whether a tag is present.
    public static func parse(_ text: String) -> (Delivery?, body: String) {
        let start = text.drop(while: \.isWhitespace)
        let folded = start.lowercased()
        for (delivery, tag) in tags {
            if folded.hasPrefix(tag) {
                return (delivery, String(start.dropFirst(tag.count).drop(while: \.isWhitespace)))
            }
            if tag.hasPrefix(folded) { return (nil, text) }
        }
        return (.note, text)
    }
}

/// Hides the delivery tag in speech, waiting one more character to distinguish a Markdown link.
struct SpokenDeliveryPrefix: Sendable {
    private enum State: Sendable {
        case prefix(String), whitespace, body
    }

    private var state = State.prefix("")

    mutating func feed(_ text: String, final: Bool = false) -> String {
        switch state {
        case .body:
            return text
        case .whitespace:
            return afterTag(text)
        case .prefix(let held):
            let combined = held + text
            let start = combined.drop(while: \.isWhitespace)
            let folded = start.lowercased()
            for (_, tag) in CoworkDelivery.tags {
                if folded.hasPrefix(tag) {
                    let rest = start.dropFirst(tag.count)
                    if rest.isEmpty && !final {
                        state = .prefix(combined)
                        return ""
                    }
                    if rest.first != "(" || tag.hasPrefix("**") { return afterTag(String(rest)) }
                    break
                }
                if tag.hasPrefix(folded) && !final {
                    state = .prefix(combined)
                    return ""
                }
            }
            state = .body
            return combined
        }
    }

    private mutating func afterTag(_ text: String) -> String {
        let body = text.drop(while: \.isWhitespace)
        state = body.isEmpty ? .whitespace : .body
        return String(body)
    }
}
