import Foundation

/// Markdown as plain text, as the rendered page reads (the document's text anchors live in, §10.2; what Select text
/// shows). Agent lists are normalized as in the page. Block breaks become newlines.
public enum RenderedText {
    public static func plain(_ markdown: String) -> String {
        let source = AgentMarkdown.normalized(markdown)
        let options = AttributedString.MarkdownParsingOptions(
            interpretedSyntax: .full, failurePolicy: .returnPartiallyParsedIfPossible,
            appliesSourcePositionAttributes: source.contains(Footnotes.scheme))
        guard let parsed = try? AttributedString(markdown: source, options: options) else { return markdown }
        let footnoteRule = Footnotes.splitDrawn(source).flatMap { _ in
            parsed.runs.reversed().lazy.compactMap { run -> Int? in
                guard let block = run.presentationIntent?.components.last,
                      case .thematicBreak = block.kind else { return nil }
                return block.identity
            }.first
        }
        var out = ""
        var lastBlock: Int?
        for run in parsed.runs {
            let text = String(parsed[run.range].characters)
            if Footnotes.referenceNumber(in: run.link, text: text) != nil { continue }
            let block = run.presentationIntent?.components.first?.identity
            if let footnoteRule, block == footnoteRule { continue }
            if let lastBlock, let block, block != lastBlock { out += "\n" }
            if let block { lastBlock = block }
            out += text
        }
        // A task list's box is drawn, not text: "[x] " and "[ ] " are not part of what the page reads.
        return out.split(separator: "\n", omittingEmptySubsequences: false).map { line -> String in
            for box in ["[x] ", "[X] ", "[ ] "] where line.hasPrefix(box) { return String(line.dropFirst(box.count)) }
            return String(line)
        }.joined(separator: "\n")
    }
}
