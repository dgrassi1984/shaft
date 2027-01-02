import AppKit
import SHAFTKit
import SwiftUI
import Testing

/// The Markdown sheet's field when a version of the instance's comes in: a real `TextEditor`, in a window never shown.
@MainActor
struct EditorTextTests {
    @MainActor @Observable final class Model { var text = "" }

    private struct Field: View {
        @Bindable var model: Model
        let editor: EditorText
        var body: some View { TextEditor(text: $model.text).reached(by: editor) }
    }

    @MainActor private struct Sheet {
        let model = Model()
        let editor = EditorText()
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 400, height: 300), styleMask: [.titled],
                              backing: .buffered, defer: false)
        let view: NSTextView

        init(_ text: String, caretAfter words: String) async throws {
            model.text = text
            window.isReleasedWhenClosed = false
            window.contentView = NSHostingView(rootView: Field(model: model, editor: editor))
            window.layoutIfNeeded()
            try await Task.sleep(for: .milliseconds(200))
            func inside(_ view: NSView) -> NSTextView? { view as? NSTextView ?? view.subviews.lazy.compactMap { inside($0) }.first }
            view = try #require(window.contentView.flatMap(inside))
            window.makeFirstResponder(view)
            view.setSelectedRange(NSRange(location: (text as NSString).range(of: words).upperBound, length: 0))
        }

        func type(_ text: String) { view.insertText(text, replacementRange: NSRange(location: NSNotFound, length: 0)) }
        func settle() async throws { try await Task.sleep(for: .milliseconds(150)) }
    }

    /// The bug: the caret went to the end, and the words typed next with it.
    @Test func whatIsTypedNextGoesWhereTheCaretWas() async throws {
        let sheet = try await Sheet("# A\n\nThe path is long.\n\nEnd\n", caretAfter: "path")
        let new = "# A longer title\n\nA line.\n\nThe path is long.\n\nThe end\n"
        #expect(sheet.editor.replace(sheet.model.text, with: new) == true)
        sheet.model.text = new
        try await sheet.settle()
        sheet.type(" here")
        try await sheet.settle()
        #expect(sheet.model.text == new.replacingOccurrences(of: "path", with: "path here"))
        #expect(sheet.view.string == sheet.model.text)
    }

    /// The bug: the accent waiting for its letter was dropped.
    @Test func aLetterBeingComposedIsNotTouched() async throws {
        let sheet = try await Sheet("The caf is open.\n", caretAfter: "caf")
        let read = sheet.model.text
        sheet.view.setMarkedText("\u{b4}", selectedRange: NSRange(location: 1, length: 0),
                                 replacementRange: NSRange(location: NSNotFound, length: 0))
        #expect(sheet.editor.replace(read, with: "New.\n" + read) == false)
        #expect(sheet.view.hasMarkedText())
        sheet.type("\u{e9}")
        try await sheet.settle()
        #expect(sheet.model.text == "The caf\u{e9} is open.\n")
        #expect(sheet.editor.replace(sheet.model.text, with: "New.\n" + sheet.model.text) == true)
        try await sheet.settle()
        #expect(sheet.model.text == "New.\nThe caf\u{e9} is open.\n")
    }

    @Test func aTextTypedOverIsLeft() async throws {
        let sheet = try await Sheet("one\n", caretAfter: "one")
        sheet.type("!")
        #expect(sheet.editor.replace("one\n", with: "two\n") == false)
        #expect(sheet.view.string == "one!\n")
    }

    /// Undo after a version came in would change other words: there is none to go back to.
    @Test func undoDoesNotTakeTheInstancesWords() async throws {
        let sheet = try await Sheet("one\n", caretAfter: "one")
        sheet.type("!")
        try await sheet.settle()
        #expect(sheet.editor.replace("one!\n", with: "zero\none!\n") == true)
        sheet.view.undoManager?.undo()
        #expect(sheet.view.string == "zero\none!\n")
    }

    @Test func theLineBeingWrittenStaysWhereItIsOnScreen() async throws {
        let text = (1...200).map { "Line \($0)\n" }.joined()
        let sheet = try await Sheet(text, caretAfter: "Line 100")
        sheet.view.scrollRangeToVisible(sheet.view.selectedRange())
        try await sheet.settle()
        func place() -> CGFloat {
            sheet.view.firstRect(forCharacterRange: sheet.view.selectedRange(), actualRange: nil).minY
        }
        let before = place()
        #expect(before != 0)                                    // what is out of sight is told as nothing
        #expect(sheet.editor.replace(text, with: (1...40).map { "New \($0)\n" }.joined() + text) == true)
        try await sheet.settle()
        #expect(abs(place() - before) < 2)
    }

    /// The two ways to write an accent compare as equal and are not as long: the places are those of the field's own text.
    @Test func anAccentWrittenTheOtherWay() async throws {
        let sheet = try await Sheet("caf\u{e9}\n", caretAfter: "caf")
        #expect(sheet.editor.replace("cafe\u{301}\n", with: "cafe\u{301}\nnext\n") == true)
        #expect(sheet.view.string == "cafe\u{301}\nnext\n")
    }

    /// The bug: what the instance wrote right after a selected line got selected too, and the next key deleted both.
    @Test func whatIsSelectedStaysTheSame() async throws {
        let sheet = try await Sheet("one\ntwo\n", caretAfter: "one")
        sheet.view.setSelectedRange(NSRange(location: 0, length: 4))
        #expect(sheet.editor.replace("one\ntwo\n", with: "one\nnew\ntwo\n"))
        sheet.model.text = "one\nnew\ntwo\n"
        try await sheet.settle()
        sheet.type("1\n")
        try await sheet.settle()
        #expect(sheet.model.text == "1\nnew\ntwo\n")
    }

    /// Words dictated at the caret, as they are heard: the caret goes on after them, and nothing there before is lost.
    @Test func theCaretFollowsWhatIsDictatedAtIt() async throws {
        let sheet = try await Sheet("Bring the chairs.\n", caretAfter: "the")
        #expect(sheet.editor.caret(in: sheet.model.text) == 9)
        #expect(sheet.editor.caret(in: "something else") == nil)
        #expect(sheet.editor.replace("Bring the chairs.\n", with: "Bring the gre chairs.\n", caret: (9, 13)))
        #expect(sheet.editor.replace("Bring the gre chairs.\n", with: "Bring the green chairs.\n", caret: (13, 15)))
        try await sheet.settle()
        sheet.type(" garden")
        try await sheet.settle()
        #expect(sheet.model.text == "Bring the green garden chairs.\n")
    }

    /// Dictating with words selected puts the new ones after them: what is typed next must not replace the selection.
    @Test func dictationAfterASelectionKeepsIt() async throws {
        let sheet = try await Sheet("one two\n", caretAfter: "one")
        sheet.view.setSelectedRange(NSRange(location: 0, length: 3))
        #expect(sheet.editor.caret(in: sheet.model.text) == 3)
        #expect(sheet.editor.replace("one two\n", with: "one new two\n", caret: (3, 7)))
        #expect(sheet.view.selectedRange() == NSRange(location: 7, length: 0))
    }

    /// A caret moved elsewhere while the words come stays there.
    @Test func aCaretMovedAwayDoesNotFollow() async throws {
        let sheet = try await Sheet("one two\n", caretAfter: "two")
        #expect(sheet.editor.replace("one two\n", with: "one new two\n", caret: (3, 7)))
        #expect(sheet.view.selectedRange().location == 11)
    }

    /// Every line end changed in a long document: each is a change of its own, and it still takes no time to notice.
    @Test func everyLineEndOfALongDocument() async throws {
        let lines = (1...8000).map { "Line \($0) of the garden" }
        let sheet = try await Sheet(lines.joined(separator: "\r\n"), caretAfter: "Line 5001")
        let began = ContinuousClock.now
        #expect(sheet.editor.replace(lines.joined(separator: "\r\n"), with: lines.joined(separator: "\n")))
        #expect(ContinuousClock.now - began < .seconds(10))
        #expect(sheet.view.string == lines.joined(separator: "\n"))
        #expect(sheet.view.selectedRange().location == (sheet.view.string as NSString).range(of: "Line 5001").upperBound)
    }

    /// The bug: with the field not found everything was replaced, a letter being composed too.
    @Test func withNoFieldNothingIsReplaced() {
        #expect(!EditorText().replace("one", with: "two"))
    }
}
