import Foundation
import Testing

/// Bug, 2026-12-30: Return in a reply did not send.
struct ReturnSendsPinTests {
    private func source(_ path: String) throws -> String {
        let app = URL(filePath: #filePath)
            .deletingLastPathComponent()  // SHAFTKitTests
            .deletingLastPathComponent()  // Tests
            .deletingLastPathComponent()  // SHAFTKit
            .deletingLastPathComponent()  // Packages
            .deletingLastPathComponent()  // shaft
        return try String(contentsOf: app.appending(path: "Shared/" + path), encoding: .utf8)
    }

    @Test func replyFieldsUseTheSharedReturnHandler() throws {
        let unread = try source("Unread/UnreadScreen.swift")
        let question = try source("Feed/QuestionCard.swift")
        for (label, source) in [("Message", unread), ("Your answer to this", unread), ("Your answer", question)] {
            #expect(source.contains("ReplyField(placeholder: \"\(label)\", text: "), "\(label)")
        }
        #expect(!unread.contains("TextField("))
        #expect(!question.contains("TextField("))
    }

    /// Seen on a simulator with a hardware keyboard: Shift-Return in a TextField wrote its line, then the field lost the
    /// keyboard and the next letters.
    @Test func onIOSAReplyFieldIsTheComposersTextView() throws {
        let field = try source("Platform/TextViews.swift")
        let body = field[try #require(field.range(of: "struct ReplyField: View {")).upperBound...]
        let ios = body[try #require(body.range(of: "private var field: some View {\n        #if os(iOS)")).upperBound...]
        #expect(ios.prefix(400).contains("ComposerTextView("))
    }

    @Test func onIOSQuestionAnswerBlocksTypingWhileSendWaitsForDictation() throws {
        let field = try source("Platform/TextViews.swift")
        let reply = field[try #require(field.range(of: "struct ReplyField: View {")).upperBound...]
        #expect(reply.prefix(400).contains("@Environment(\\.isEnabled) private var isEnabled"))
        let ios = reply[try #require(reply.range(of: "private var field: some View {\n        #if os(iOS)")).upperBound...]
        #expect(ios.prefix(400).contains("isEditable: isEnabled"))

        let update = field[try #require(field.range(of: "func updateUIView(_ view: ComposerUITextView, context: Context) {")).upperBound...]
        #expect(update.prefix(250).contains("if view.isEditable != isEditable { view.isEditable = isEditable }"))
        #expect(field.contains("@objc private func newLine() {\n        guard isEditable else { return }"))

        let question = try source("Feed/QuestionCard.swift")
        #expect(question.contains(".disabled(finishing)"))
    }

    @Test func composerLetsTheEditorInsertTheNewline() throws {
        let composer = try source("Composer/ComposerView.swift")
        #expect(composer.contains(".returnSends("))
        #expect(composer.range(of: #"(?:\+\s*=?\s*|\.append\(\s*)"\\n""#, options: .regularExpression) == nil)
    }
}
