import SHAFTKit
import SwiftUI

#if os(macOS)
import AppKit
private typealias SystemView = NSView
private typealias SystemTextView = NSTextView
private typealias SystemRepresentable = NSViewRepresentable
#else
import UIKit
private typealias SystemView = UIView
private typealias SystemTextView = UITextView
private typealias SystemRepresentable = UIViewRepresentable
#endif

/// The text view of a `TextEditor`: a new text given to its binding replaces the whole, which sends the caret to the end
/// and drops a letter being composed. Here only what differs is changed, and the caret stays by its words.
@MainActor
final class EditorText {
    fileprivate weak var anchor: SystemView?
    /// The caret was put in it: its place counts also when a button has the keyboard.
    var entered = false

    /// Shows `text` in place of `read`. False: it holds something else, a letter is being composed, or the text view is not
    /// found, so that this cannot be told: the version is asked for again (`catchUp`), and saving goes on without it.
    ///
    /// `caret`: text put in at a caret goes before the words after it, and the caret stays behind. Standing at `from` (or
    /// with a selection that ends there), it goes to `to`.
    func replace(_ read: String, with text: String, caret follows: (from: Int, to: Int)? = nil) -> Bool {
        guard let view = textView else { return false }
        #if os(macOS)
        guard view.string == read, !view.hasMarkedText(), let storage = view.textStorage else { return false }
        #else
        guard view.text == read, view.markedTextRange == nil else { return false }
        let storage = view.textStorage
        view.inputDelegate?.textWillChange(view)
        #endif
        // From its own text: an accent may be written in two ways that compare as equal.
        let changes = TextChanges(from: storage.string, to: text)
        let follows = follows.flatMap { view.selectedRange.upperBound == $0.from ? $0 : nil }
        let selected = follows.map { NSRange(location: min($0.to, text.utf16.count), length: 0) }
            ?? changes.moved(view.selectedRange)
        let before = caret(in: view)
        storage.beginEditing()
        if changes.changes.count > 1000, let first = changes.changes.first, let last = changes.changes.last {
            // One by one these take seconds; the caret goes by each all the same.
            let new = text as NSString, start = first.range.location, after = storage.length - last.range.upperBound
            storage.replaceCharacters(in: NSRange(location: start, length: last.range.upperBound - start),
                                      with: new.substring(with: NSRange(location: start, length: new.length - after - start)))
        } else {
            for change in changes.changes.reversed() { storage.replaceCharacters(in: change.range, with: change.text) }
        }
        storage.endEditing()
        view.selectedRange = selected
        // Undo told from the old text would change other words.
        view.undoManager?.removeAllActions()
        #if os(macOS)
        view.didChangeText()
        view.layoutSubtreeIfNeeded()                            // else it tells the old places until the next turn
        #else
        view.inputDelegate?.textDidChange(view)
        view.delegate?.textViewDidChange?(view)
        view.layoutIfNeeded()
        #endif
        // What was put in above does not move the line being written.
        if let before {
            keep(view, at: before)
            // Again once the system has laid out the lines above, whose height it had guessed.
            let caret = view.selectedRange
            DispatchQueue.main.async { [weak self, weak view] in
                guard let self, let view, view.selectedRange == caret else { return }
                self.keep(view, at: before)
            }
        }
        return true
    }

    /// Where the caret is in `text`, after any selection; nil: never put there, or it shows something else.
    func caret(in text: String) -> Int? {
        guard let view = textView else { return nil }
        #if os(macOS)
        guard entered || view.window?.firstResponder === view, view.string.utf16.elementsEqual(text.utf16) else { return nil }
        #else
        guard entered || view.isFirstResponder, view.text.utf16.elementsEqual(text.utf16) else { return nil }
        #endif
        return view.selectedRange.upperBound
    }

    private func keep(_ view: SystemTextView, at place: CGFloat) {
        guard let now = caret(in: view), abs(now - place) > 0.5 else { return }
        scroll(view, by: now - place)
    }

    /// The nearest one to where this was put.
    private var textView: SystemTextView? {
        func inside(_ view: SystemView) -> SystemTextView? {
            view as? SystemTextView ?? view.subviews.lazy.compactMap { inside($0) }.first
        }
        var around = anchor
        while let view = around {
            if let found = inside(view) { return found }
            around = view.superview
        }
        return nil
    }

    #if os(macOS)
    /// How far down the caret is in what is shown; nil: not writing.
    private func caret(in view: NSTextView) -> CGFloat? {
        guard view.window?.firstResponder === view, let layout = view.textLayoutManager, let content = layout.textContentManager,
              let place = content.location(content.documentRange.location, offsetBy: view.selectedRange().location),
              let before = NSTextRange(location: content.documentRange.location, end: place) else { return nil }
        layout.ensureLayout(for: before)                        // a line out of sight is only guessed at
        layout.ensureLayout(for: NSTextRange(location: place))
        var line: CGFloat?
        layout.enumerateTextSegments(in: NSTextRange(location: place), type: .standard, options: .rangeNotRequired) { _, frame, _, _ in
            line = frame.minY
            return false
        }
        return line.map { $0 + view.textContainerOrigin.y - view.visibleRect.minY }
    }

    private func scroll(_ view: NSTextView, by distance: CGFloat) {
        view.scroll(NSPoint(x: view.visibleRect.minX, y: max(0, view.visibleRect.minY + distance)))
    }
    #else
    private func caret(in view: UITextView) -> CGFloat? {
        guard view.isFirstResponder, let range = view.selectedTextRange else { return nil }
        return view.caretRect(for: range.start).minY - view.contentOffset.y
    }

    private func scroll(_ view: UITextView, by distance: CGFloat) {
        view.contentOffset.y = max(-view.adjustedContentInset.top, view.contentOffset.y + distance)
    }
    #endif
}

extension View {
    /// On a `TextEditor`: `text` reaches its text view.
    func reached(by text: EditorText) -> some View { background(EditorTextAnchor(text: text)) }
}

private struct EditorTextAnchor: SystemRepresentable {
    let text: EditorText

    #if os(macOS)
    func makeNSView(context: Context) -> NSView { NSView() }
    func updateNSView(_ view: NSView, context: Context) { text.anchor = view }
    #else
    func makeUIView(context: Context) -> UIView {
        let view = UIView()
        view.isUserInteractionEnabled = false
        return view
    }
    func updateUIView(_ view: UIView, context: Context) { text.anchor = view }
    #endif
}
