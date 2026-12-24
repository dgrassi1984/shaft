import Foundation
import Testing

struct UXSourceTests {
    @Test func interactionNamesComeFromSource() throws {
        let app = URL(filePath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent()

        // Skip comments and strings when looking for calls. The argument checks are anchored just past the opening
        // parenthesis, so a literal followed by an expression does not pass.
        let comment = #"//[^\n]*|/\*(?s:.*?)\*/"#
        let quoted = ##""(?:\\.|[^"\\])*""##
        let multiline = ##""""(?s:.*?)""""##
        let raw = ##"(#+)(?:"""(?s:.*?)"""|"[^\n]*?")\1"##
        let literal = [raw, multiline, quoted].joined(separator: "|")
        let scan = try NSRegularExpression(pattern: """
            \(comment)|\(literal)|\\b(?<call>SwiftUI\\s*\\.\\s*(?:Button|Toggle|Picker|Link)\\s*\\(|LocalizedStringKey\\s*\\(|catalogKey\\s*:|uxScreen\\s*\\()
            """)
        let trivia = "(?:\\s|\(comment))*"
        let localizedArgument = try NSRegularExpression(pattern: "^\(trivia)(?:\(literal))\(trivia)\\)")
        let screenArgument = try NSRegularExpression(
            pattern: ##"^\##(trivia)(?:"[a-z0-9_.]+"|(?:[A-Za-z_][A-Za-z0-9_]*\s*\.\s*)*uxName)\##(trivia)[,)]"##
        )
        let literalScreen = #" /* screen */ "settings" )"#
        let runtimeScreen = " runtimeName)"
        #expect(screenArgument.firstMatch(in: literalScreen,
                                          range: NSRange(..<literalScreen.endIndex, in: literalScreen)) != nil)
        #expect(screenArgument.firstMatch(in: runtimeScreen,
                                          range: NSRange(..<runtimeScreen.endIndex, in: runtimeScreen)) == nil)

        var violations: [String] = []
        for directory in ["Shared", "iOS", "macOS"] {
            let folder = app.appending(path: directory)
            let files = try #require(FileManager.default.enumerator(at: folder, includingPropertiesForKeys: nil,
                                                                    options: .skipsHiddenFiles))
            for case let file as URL in files where file.pathExtension == "swift" {
                let path = String(file.path.dropFirst(app.path.count + 1))
                let source = try String(contentsOf: file, encoding: .utf8) as NSString
                let inUX = path.hasPrefix("Shared/UX/")
                for match in scan.matches(in: source as String, range: NSRange(location: 0, length: source.length)) {
                    let callRange = match.range(withName: "call")
                    guard callRange.location != NSNotFound else { continue }
                    let call = source.substring(with: callRange)
                    // Ignore the modifier's own declaration.
                    if call.hasPrefix("uxScreen"),
                       source.substring(to: match.range.location).hasSuffix("func ") { continue }
                    let argument = source.substring(from: NSMaxRange(match.range))
                    let range = NSRange(argument.startIndex..<argument.endIndex, in: argument)
                    let reason: String
                    if call.hasPrefix("LocalizedStringKey") {
                        guard localizedArgument.firstMatch(in: argument, range: range) == nil else { continue }
                        reason = "LocalizedStringKey requires a string literal"
                    } else if call.hasPrefix("uxScreen") {
                        guard screenArgument.firstMatch(in: argument, range: range) == nil else { continue }
                        reason = "uxScreen requires a lowercase literal or an uxName property"
                    } else {
                        guard !inUX else { continue }
                        reason = call.hasPrefix("catalogKey")
                            ? "catalogKey belongs in Shared/UX"
                            : "Use the app's logging control"
                    }
                    let line = source.substring(to: match.range.location).reduce(1) { $1 == "\n" ? $0 + 1 : $0 }
                    violations.append("\(path):\(line): \(reason)")
                }
            }
        }
        #expect(violations.isEmpty, "Unexpected UX calls:\n\(violations.sorted().joined(separator: "\n"))")
    }
}
