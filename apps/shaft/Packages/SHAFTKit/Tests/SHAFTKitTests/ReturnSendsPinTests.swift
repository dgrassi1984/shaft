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
            let field = #"TextField\("\#(label)",[^\n]*axis: \.vertical\)(?:\n[ \t]+\.[^\n]*)*?\n[ \t]+\.returnSends\("#
            #expect(source.range(of: field, options: .regularExpression) != nil, "\(label)")
        }
    }

    @Test func composerLetsTheEditorInsertTheNewline() throws {
        let composer = try source("Composer/ComposerView.swift")
        #expect(composer.contains(".returnSends("))
        #expect(composer.range(of: #"(?:\+\s*=?\s*|\.append\(\s*)"\\n""#, options: .regularExpression) == nil)
    }
}
