import Foundation
import Testing

/// Bug, 2026-12-30: Return in a reply did not send.
struct ReturnSendsPinTests {
    /// 2027-01-02: Disabling a focused field on iOS accepts autocorrect and changes the last words.
    @Test func withNoDictationTheTextGoesBeforeItsFieldIsDisabled() throws {
        let comment = try source("Documents/CommentViews.swift")
        let submit = comment[try #require(comment.range(of: "private func submit() {")).upperBound...]
        let atOnce = try #require(submit.range(of: "guard dictating else { return submitFinished() }"))
        #expect(atOnce.lowerBound < (try #require(submit.range(of: "Task {"))).lowerBound)

        let page = try source("Artifacts/PageMessageSheet.swift")
        let send = page[try #require(page.range(of: "private func submit() {")).upperBound...]
        let now = try #require(send.range(of: "guard dictating else { return send(cleaned) }"))
        #expect(now.lowerBound < (try #require(send.range(of: "draft.finishing = true"))).lowerBound)

        let question = try source("Feed/QuestionCard.swift")
        let answer = question[try #require(question.range(of: "private func submit() {")).upperBound...]
        let otherAtSend = try #require(answer.range(of: "let textAtSend = dictation.phase == .idle ? otherText : nil"))
        #expect(otherAtSend.lowerBound < (try #require(answer.range(of: "finishing = true"))).lowerBound)

        let cycles = try source("Cycles/CyclesPanel.swift")
        let feedback = cycles[try #require(cycles.range(of: "private func send() {")).upperBound...]
        let feedbackAtSend = try #require(feedback.range(of: "let textAtSend = dictation.phase == .idle ? text.wrappedValue : nil"))
        #expect(feedbackAtSend.lowerBound < (try #require(feedback.range(of: "finishing = true"))).lowerBound)
    }

    /// 2027-01-02: while Send waits for dictation's last words its field is disabled, and a change iOS makes there is undone.
    @Test func aFieldThatWaitsForDictationIsHeld() throws {
        for path in ["Documents/CommentViews.swift", "Artifacts/PageMessageSheet.swift", "Artifacts/ArtifactsPanel.swift",
                     "Feed/QuestionCard.swift", "Feed/FeedRowsViews.swift", "Feed/DraftCard.swift", "Feed/MailDraftCard.swift",
                     "Cycles/CyclesPanel.swift", "Chat/ChatSheets.swift", "Settings/InstanceOrdersSection.swift",
                     "Root/GroupContextView.swift"] {
            let view = try source(path)
            let waits = view.components(separatedBy: "ictation.finishForSend(timeout:").count
            #expect(view.components(separatedBy: "ictation.hold(").count == waits, "\(path) waits without holding its field")
        }
        let field = try source("Composer/FieldDictation.swift")
        #expect(field.contains("if heldField != nil { return putBackHeld() }"))
        #expect(field.contains("flushing, let field else { return }\n        putBackHeld()"))
        #expect(field.contains("if awaited == 0 { releaseHeld() } else { putBackHeld() }"))
        // A start that Send ends keeps the field held until its caller reads it.
        #expect(field.contains("endRun()                                 // not stopNow"))
        #expect(field.contains("putBackHeld()\n            let current = target.wrappedValue"))
        // Held before it is disabled.
        let comment = try source("Documents/CommentViews.swift")
        #expect(comment.contains("dictation.hold($entry.text) }\n        entry.submitted = true"))
        #expect(try source("Artifacts/ArtifactsPanel.swift").contains("draft.finishing = false\n        draft.dictation.putBackHeld()"))
        // A mail goes with the addresses and the subject read at Send.
        let mail = try source("Feed/MailDraftCard.swift")
        #expect(mail.contains("let atSend = edit\n        dictation.hold(binding(\\.text))\n        finishing = true"))
        #expect(mail.contains("let current = atSend.finished(by: edit)"))
        #expect(mail.contains("guard !finishing || key == \\MailEdit.text else { return }"))
        // Cancel while a rating waits for its last words sends nothing.
        let rating = try source("Chat/ChatSheets.swift")
        #expect(rating.contains("finishForSend(timeout: .seconds(4)), !cancelled else"))
        #expect(rating.contains("Button(\"Cancel\", action: cancel)"))
        #expect(rating.contains("cancelled = true\n        dictation.stopNow()"))
        // Dictation begun in another field leaves a Send that waits alone.
        #expect(field.contains("other !== self, other.awaited == 0 { other.stopNow() }"))
        #expect(field.components(separatedBy: "\n        takeOver()\n").count == 3)
        #expect(field.contains("held.wrote(value)"))
    }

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
        let fields = reply[..<(try #require(reply.range(of: "var body: some View {"))).lowerBound]
        #expect(fields.contains("@Environment(\\.isEnabled) private var isEnabled"))
        let ios = reply[try #require(reply.range(of: "private var field: some View {\n        #if os(iOS)")).upperBound...]
        #expect(ios.prefix(400).contains("isEditable: isEnabled"))

        let update = field[try #require(field.range(of: "func updateUIView(_ view: ComposerUITextView, context: Context) {")).upperBound...]
        #expect(update.prefix(250).contains("if view.isEditable != isEditable { view.isEditable = isEditable }"))
        #expect(field.contains("@objc private func newLine() {\n        guard isEditable else { return }"))

        let question = try source("Feed/QuestionCard.swift")
        #expect(question.contains(".disabled(finishing)"))
    }

    /// 2027-01-02: Return in a comment or in a page's message was a new line. The page opens its sheet itself, so a
    /// Return already on its way must not send it: nothing goes before `ready`, and a held key sends once at most.
    @Test func commentsAndPageMessagesSendOnReturn() throws {
        let comment = try source("Documents/CommentViews.swift")
        #expect(comment.contains(".returnSends(submitIfAny)"))
        #expect(comment.contains("ReplyField(placeholder: \"Your comment\", text: $entry.text,"))
        let page = try source("Artifacts/PageMessageSheet.swift")
        #expect(page.contains(".returnSends(submit)"))
        // Cmd-Return goes another way, a keyboard shortcut, which gets a held key's repeats.
        for sheet in [comment, page] { #expect(sheet.contains("if NSApp.keyRepeats { return }")) }
        #expect(page.contains("onKey: { _ in submit() }"))
        #expect(page.contains("private func submit() {\n        guard canSend else { return }"))
        #expect(page.contains("private var canSend: Bool {\n        draft.ready && "))
        #expect(page.contains("try await Task.sleep(for: .milliseconds(600)) }\n        catch { return }\n        draft.ready = true"))
        let field = try source("Platform/TextViews.swift")
        #expect(field.contains("for command in [send, queue, ctrlQueue] { command.repeatBehavior = .nonRepeatable }"))
        #expect(field.contains("if press.phase == .down { send() }"))
    }

    @Test func composerLetsTheEditorInsertTheNewline() throws {
        let composer = try source("Composer/ComposerView.swift")
        #expect(composer.contains(".returnSends("))
        #expect(composer.range(of: #"(?:\+\s*=?\s*|\.append\(\s*)"\\n""#, options: .regularExpression) == nil)
    }
}
