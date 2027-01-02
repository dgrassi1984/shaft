import AppKit
import SwiftUI
import Testing

/// Bug, 2026-12-30: Return in a reply did not send.
@MainActor
struct ReturnSendsTests {
    @Test func modifiersAndMarkedTextDecideWhatReturnDoes() {
        let cases: [(EventModifiers, FieldReturnAction)] = [
            ([], .send),
            (.shift, .newLine),
            (.option, .newLine),
            ([.shift, .option], .newLine),
            (.command, .queue),
            ([.command, .shift], .newLine),
            (.control, .send),
            ([.control, .shift], .newLine),
        ]
        for (modifiers, action) in cases {
            #expect(FieldReturnAction.resolve(modifiers: modifiers, composing: false) == action)
            #expect(FieldReturnAction.resolve(modifiers: modifiers, composing: true) == .pass)
        }
    }

    /// Bug, 2026-12-30: Return in an email card's Cc selected the field, and the next letter replaced every recipient.
    @Test func returnInAnAddressListAddsASeparatorAndNeverReplacesAnAddress() {
        let cases: [(String, NSRange, String)] = [
            ("a@example.com", NSRange(location: 13, length: 0), "a@example.com, "),
            ("a@example.com, ", NSRange(location: 15, length: 0), "a@example.com, "),
            ("a@example.com;", NSRange(location: 14, length: 0), "a@example.com;"),
            ("a@example.com", NSRange(location: 0, length: 13), "a@example.com"),
            ("a@example.com", NSRange(location: 2, length: 11), "a@example.com, "),
            ("a@example.com", NSRange(location: 0, length: 0), "a@example.com"),
            ("", NSRange(location: 0, length: 0), ""),
        ]
        for (text, selection, expected) in cases {
            let view = NSTextView()
            view.string = text
            view.setSelectedRange(selection)
            view.endAddress()
            #expect(view.string == expected)
        }
    }

    @Test func returnSendsAndShiftReturnEditsAtTheCaret() async throws {
        try await pressesReturn { text, send in
            TextField("Reply", text: text, axis: .vertical)
                .textFieldStyle(.plain)
                .lineLimit(1...4)
                .returnSends(send)
        }
    }

    /// 2027-01-02: Return in a comment, or in a page's message, was a new line.
    @Test func returnSendsFromAnEditorToo() async throws {
        try await pressesReturn { text, send in TextEditor(text: text).returnSends(send) }
    }

    private func pressesReturn(@ViewBuilder in field: (Binding<String>, @escaping () -> Void) -> some View) async throws {
        let app = NSApplication.shared
        let window = NSWindow(contentRect: NSRect(x: -10000, y: -10000, width: 240, height: 100),
                              styleMask: .borderless, backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        defer { window.close() }

        var text = "abcd"
        var sends = 0
        let host = NSHostingView(rootView:
            field(Binding(get: { text }, set: { text = $0 }), { sends += 1 })
        )
        window.contentView = host
        // The window only hosts the field. Its events are dispatched locally.
        for _ in 0..<10 where editableView(in: host) == nil {
            host.layoutSubtreeIfNeeded()
            try await Task.sleep(for: .milliseconds(20))
        }
        let field = try #require(editableView(in: host))
        try #require(window.makeFirstResponder(field))
        (field as? NSTextField)?.selectText(nil)
        await Task.yield()
        let editor = try #require(window.firstResponder as? NSTextView)
        try #require(editor.string == "abcd")

        func pressReturn(_ modifiers: NSEvent.ModifierFlags = [], held: Bool = false, keypad: Bool = false) throws {
            let key = keypad ? "\u{3}" : "\r"
            let event = try #require(NSEvent.keyEvent(with: .keyDown, location: .zero, modifierFlags: modifiers,
                                                    timestamp: 0, windowNumber: window.windowNumber, context: nil,
                                                    characters: key, charactersIgnoringModifiers: key,
                                                    isARepeat: held, keyCode: keypad ? 76 : 36))
            // Pull this event through AppKit so the handler can find its window without a key window.
            app.postEvent(event, atStart: true)
            let next = try #require(app.nextEvent(matching: .keyDown, until: .distantPast,
                                                  inMode: .default, dequeue: true))
            try #require(next.window === window)
            window.sendEvent(next)
        }

        try pressReturn()
        #expect(sends == 1)
        #expect(editor.string == "abcd")
        try pressReturn(held: true)
        #expect(sends == 1)
        #expect(editor.string == "abcd")
        try pressReturn(keypad: true)
        #expect(sends == 2)
        #expect(editor.string == "abcd")

        editor.setSelectedRange(NSRange(location: 2, length: 0))
        try pressReturn(.shift)
        #expect(sends == 2)
        #expect(editor.string == "ab\ncd")
        #expect(text == "ab\ncd")
        try pressReturn(.option)
        #expect(sends == 2)
        #expect(text == "ab\n\ncd")

        editor.setMarkedText("字", selectedRange: NSRange(location: 1, length: 0),
                             replacementRange: NSRange(location: NSNotFound, length: 0))
        try #require(editor.hasMarkedText())
        try pressReturn()
        #expect(sends == 2)
    }

    /// 2027-01-02: Cmd-Return held since before a page opened its message: a keyboard shortcut gets the repeats, and one
    /// of them would have sent it once the sheet took keys.
    @Test func aHeldCommandReturnDoesNotSendFromItsShortcut() async throws {
        let window = NSWindow(contentRect: NSRect(x: -10000, y: -10000, width: 240, height: 100),
                              styleMask: .borderless, backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        defer { window.close() }
        var sends = 0, repeats = 0
        window.contentView = NSHostingView(rootView:
            Button("") { if NSApp.keyRepeats { repeats += 1 } else { sends += 1 } }
                .keyboardShortcut(.return, modifiers: .command))
        window.layoutIfNeeded()
        try await Task.sleep(for: .milliseconds(200))

        func press(held: Bool) throws {
            let event = try #require(NSEvent.keyEvent(with: .keyDown, location: .zero, modifierFlags: .command, timestamp: 0,
                                                      windowNumber: window.windowNumber, context: nil, characters: "\r",
                                                      charactersIgnoringModifiers: "\r", isARepeat: held, keyCode: 36))
            NSApplication.shared.postEvent(event, atStart: true)
            let next = try #require(NSApplication.shared.nextEvent(matching: .keyDown, until: .distantPast,
                                                                   inMode: .default, dequeue: true))
            _ = window.performKeyEquivalent(with: next)
        }
        try press(held: true)
        #expect(sends == 0)
        #expect(repeats == 1)
        try press(held: false)
        #expect(sends == 1)
    }

    private func editableView(in view: NSView) -> NSView? {
        if (view as? NSTextField)?.isEditable == true || (view as? NSTextView)?.isEditable == true {
            return view
        }
        for child in view.subviews {
            if let field = editableView(in: child) { return field }
        }
        return nil
    }
}
