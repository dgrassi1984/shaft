import Foundation

/// A word written in the source.
public struct UXWord: ExpressibleByStringLiteral, Hashable, Sendable {
    let text: String
    public init(stringLiteral value: StaticString) { text = value.description }
}

public enum UXKind: String, Codable, Sendable {
    case session, screen, control, pointer, compose, wait, request, stall, voice, notice
}

public enum UXSurface: String, Codable, Sendable {
    case iphone, ipad, mac, carplay
}

public enum UXValue: Hashable, Sendable {
    case int(Int), number(Double), flag(Bool), word(UXWord)
}

struct UXFieldValue: Encodable {
    let value: UXValue

    func encode(to encoder: any Encoder) throws {
        var container = encoder.singleValueContainer()
        switch value {
        case .int(let integer): try container.encode(integer)
        case .number(let number): try container.encode(number)
        case .flag(let flag): try container.encode(flag)
        case .word(let word): try container.encode(word.text)
        }
    }
}

extension UXValue {
    var fitsWire: Bool {
        switch self {
        case .number(let number): number.isFinite
        case .word(let word): UXWire.matches(word.text, UXWire.word)
        default: true
        }
    }
}

/// A source location, for example `WorkScreen.swift:212 body`.
public struct UXPlace: Sendable {
    private let file: StaticString
    private let line: UInt
    private let function: StaticString

    public init(file: StaticString, line: UInt, function: StaticString) {
        self.file = file
        self.line = line
        self.function = function
    }

    var text: String? {
        let name = file.description.split(separator: "/").last.map(String.init) ?? ""
        let base = "\(name):\(line)"
        let location = base + " " + function.description
        if UXWire.matches(location, UXWire.place) { return location }
        return UXWire.matches(base, UXWire.place) ? base : nil
    }
}

/// A string-catalog key, including placeholders for its arguments.
public struct UXTitle: Hashable, Sendable {
    let text: String

    public init?(catalogKey: String) {
        guard !catalogKey.isEmpty, catalogKey.unicodeScalars.count <= 120,
              catalogKey.unicodeScalars.allSatisfy({
                  switch $0.properties.generalCategory {
                  case .control, .format, .surrogate, .privateUse, .unassigned, .lineSeparator, .paragraphSeparator:
                      return false
                  default:
                      return true
                  }
              }) else { return nil }
        text = catalogKey
    }
}

enum UXWire {
    static let name = try! NSRegularExpression(pattern: #"\A[A-Za-z0-9_.:/* -]{1,80}\z"#)
    static let place = try! NSRegularExpression(pattern: #"\A[A-Za-z0-9_+.-]+\.swift:[0-9]+( [A-Za-z0-9_(): ]{1,80})?\z"#)
    static let field = try! NSRegularExpression(pattern: #"\A[a-z][a-z0-9_]{0,23}\z"#)
    static let word = try! NSRegularExpression(pattern: #"\A[A-Za-z0-9_.-]{1,40}\z"#)

    static func matches(_ text: String, _ pattern: NSRegularExpression) -> Bool {
        pattern.firstMatch(in: text, range: NSRange(text.startIndex..., in: text)) != nil
    }

    static func milliseconds(_ seconds: TimeInterval) -> Int {
        guard seconds.isFinite else { return 0 }
        return Int(min(86_400_000, max(0, seconds * 1_000)))
    }

    static func milliseconds(_ duration: Duration) -> Int {
        let (seconds, attoseconds) = duration.components
        return milliseconds(Double(seconds) + Double(attoseconds) / 1e18)
    }
}

struct UXEvent: Encodable {
    let s: String
    let q: Int
    let t: Int64
    let k: UXKind
    let n: String
    let srf: UXSurface
    let scr: String?
    let at: String?
    let title: String?
    let ms: Int?
    let f: [String: UXFieldValue]?
}
