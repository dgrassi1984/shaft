import Foundation

public enum PageMessage {
    public static let limit = 4000

    public static func clean(_ text: String) -> String {
        var result = String.UnicodeScalarView()
        var previousWasCR = false
        var newlines = 0
        for scalar in text.unicodeScalars {
            let followsCR = previousWasCR
            previousWasCR = scalar == "\r"
            if scalar == "\n" && followsCR { continue }
            switch scalar {
            case "\r", "\n", "\u{2028}", "\u{2029}", "\u{0085}", "\u{000B}", "\u{000C}":
                if result.last == " " { result.removeLast() }
                if !result.isEmpty, newlines < 2 {
                    result.append("\n")
                    newlines += 1
                }
            default:
                if scalar.properties.isDefaultIgnorableCodePoint || scalar == "\u{2800}" { continue }
                if scalar == "\t" || scalar.properties.generalCategory == .spaceSeparator {
                    if !result.isEmpty, newlines == 0, result.last != " " { result.append(" ") }
                    continue
                }
                switch scalar.properties.generalCategory {
                case .control, .format, .surrogate, .privateUse, .unassigned: continue
                default:
                    result.append(scalar)
                    newlines = 0
                }
            }
        }
        while result.last == " " || result.last == "\n" { result.removeLast() }
        return String(result)
    }

    public enum Refusal: String, Error {
        case noTouch = "Press a button on the page first."
        case open = "A message is already open for review."
        case cooldown = "Wait a moment and press the page button again."
        case empty = "The message is empty."
        case tooLong = "The message is longer than 4,000 characters."
    }

    public struct Gate {
        private var touch: TimeInterval?
        private var closed: TimeInterval?
        private var isOpen = false

        public init() {}

        public mutating func recordTouch(at now: TimeInterval) {
            if !isOpen { touch = now }
        }

        public mutating func resetTouch() { touch = nil }

        public mutating func propose(_ text: String, at now: TimeInterval) -> Result<String, Refusal> {
            guard !isOpen else { return .failure(.open) }
            guard closed.map({ now - $0 >= 2 }) ?? true else { return .failure(.cooldown) }
            guard let touch, (0...5).contains(now - touch) else { return .failure(.noTouch) }
            let clean = PageMessage.clean(text)
            guard !clean.isEmpty else { return .failure(.empty) }
            guard clean.unicodeScalars.count <= PageMessage.limit else { return .failure(.tooLong) }
            resetTouch()
            isOpen = true
            return .success(clean)
        }

        public mutating func close(at now: TimeInterval) {
            guard isOpen else { return }
            isOpen = false
            closed = now
        }
    }
}
