import SHAFTKit
import SwiftUI
#if os(macOS)
import AppKit
#elseif os(iOS)
import UIKit
#endif

// The platform seams of text: the composer's field and the selectable text Select text shows. iOS has its own UIKit
// views here (the PWA's keyboard rules need key commands; a selection needs the edit menu). The Mac app has AppKit
// views of the same shape in macOS/MacTextViews.swift (ComposerTextView, SelectableTextView).

/// What Return asks of the composer.
enum ComposerKey {
    case send
    case queue
}

/// A reply's field outside the composer (Unread, a question's Other…), with the main field's keys: on a hardware
/// keyboard Return sends, Shift- or Option-Return is a new line at the caret, and an input method's Return only confirms.
struct ReplyField: View {
    let placeholder: LocalizedStringResource
    @Binding var text: String
    /// Its place among the fields the keyboard can go to.
    var focused: FocusState<Int?>.Binding?
    var index = 0
    /// How tall it is at least, and how tall it grows before it scrolls (iOS).
    var minHeight: CGFloat = 0
    var maxHeight: CGFloat = 180
    /// Each new value gives it the keyboard (iOS).
    var focusRequest = 0
    var send: () -> Void
    #if os(iOS)
    @Environment(\.isEnabled) private var isEnabled
    @State private var height: CGFloat = 40
    #endif

    var body: some View {
        if let focused { field.focused(focused, equals: index) } else { field }
    }

    private var field: some View {
        #if os(iOS)
        // Not a TextField: a hardware Return ends its editing even when it is handled, and what is typed next is lost.
        ComposerTextView(text: $text, height: $height, placeholder: String(localized: placeholder), maxHeight: maxHeight,
                         focusRequest: focusRequest, isEditable: isEnabled, onKey: { _ in send() })
            .frame(height: max(height, minHeight))
            .padding(.horizontal, -Design.Composer.horizontalInset)       // its text starts where a TextField's does
            .padding(.vertical, -Design.Composer.textInset)
        #else
        TextField(text: $text, axis: .vertical) { Text(placeholder) }
            .textFieldStyle(.plain)
            .lineLimit(1...8)
            .returnSends(send)
        #endif
    }
}

#if os(macOS)
enum FieldReturnAction: Equatable {
    case send, newLine, queue, pass

    static func resolve(modifiers: EventModifiers, composing: Bool) -> Self {
        if composing { return .pass }
        if modifiers.contains(.shift) || modifiers.contains(.option) { return .newLine }
        return modifiers.contains(.command) ? .queue : .send
    }
}

extension NSApplication {
    /// The key being handled is one held down: a keyboard shortcut gets its repeats too.
    var keyRepeats: Bool {
        guard let event = currentEvent, event.type == .keyDown else { return false }
        return event.isARepeat
    }
}

extension View {
    /// Return in a focused text field or editor, by the composer's rules. With no `queue`, Cmd-Return passes to the shortcuts.
    func returnSends(_ send: @escaping () -> Void, queue: (() -> Void)? = nil) -> some View {
        // Keypad Enter arrives as U+0003.
        onKeyPress(keys: [.return, "\u{3}"], phases: [.down, .repeat]) { press in
            let editor = (NSApp.currentEvent?.window ?? NSApp.keyWindow)?.firstResponder as? NSTextView
            switch FieldReturnAction.resolve(modifiers: press.modifiers, composing: editor?.hasMarkedText() ?? false) {
            case .pass:
                return .ignored
            case .queue:
                guard let queue else { return .ignored }
                if press.phase == .down { queue() }
            case .send:
                // A held Return is swallowed: its repeats would edit the text while Send waits for dictation.
                if press.phase == .down { send() }
            case .newLine:
                guard let editor else { return .ignored }
                // A text field's editor refuses a typed line break; a TextEditor's ignores the command.
                if editor.isFieldEditor { editor.insertNewlineIgnoringFieldEditor(nil) }
                else { editor.insertText("\n", replacementRange: editor.selectedRange()) }
            }
            return .handled
        }
    }
}

extension NSTextView {
    /// Return in a list of addresses: a separator after the one at the caret, ready for the next. Nothing before the
    /// first or after a separator, nor over a whole selected field (Tab selects it): it never replaces an address.
    func endAddress() {
        let end = NSRange(location: NSMaxRange(selectedRange()), length: 0)
        guard selectedRange().location > 0 else { return }
        let before = (string as NSString).substring(to: end.location).trimmingCharacters(in: .whitespaces)
        guard let last = before.last, !",;".contains(last) else { return }
        insertText(", ", replacementRange: end)
    }
}
#endif

#if os(iOS)

/// The composer's main field. The keyboard rules of the PWA: on the on-screen keyboard Return is a new line and the
/// Send arrow sends; on a hardware keyboard Return sends (after its autocorrection), Shift- or Option-Return is a new
/// line and Cmd-Return queues. It grows with its text up to `maxHeight`, then scrolls; a pasted picture, file or long text goes to
/// `onPaste`. Short text pastes stay inline.
struct ComposerTextView: UIViewRepresentable {
    @Binding var text: String
    @Binding var height: CGFloat
    var focused: Binding<Bool> = .constant(false)
    var placeholder: String
    var maxHeight: CGFloat
    var focusRequest: Int
    /// Whether the user can edit the text.
    var isEditable = true
    var onKey: (ComposerKey) -> Void
    /// nil: the field takes no attachments, and every paste is plain text.
    var onPaste: (([NSItemProvider]) -> Void)?

    func makeUIView(context: Context) -> ComposerUITextView {
        let view = ComposerUITextView()
        if !isEditable { view.isEditable = false }
        view.delegate = context.coordinator
        view.font = .preferredFont(forTextStyle: .body)
        view.adjustsFontForContentSizeCategory = true
        view.backgroundColor = .clear
        view.textColor = UIColor(Color.textPrimary)
        view.textContainerInset = UIEdgeInsets(top: Design.Composer.textInset, left: Design.Composer.horizontalInset,
                                               bottom: Design.Composer.textInset, right: Design.Composer.horizontalInset)
        view.textContainer.lineFragmentPadding = 0
        view.isScrollEnabled = false
        view.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        view.accessibilityLabel = placeholder
        view.text = text
        view.coordinator = context.coordinator
        return view
    }

    func updateUIView(_ view: ComposerUITextView, context: Context) {
        context.coordinator.parent = self
        if view.isEditable != isEditable { view.isEditable = isEditable }
        if view.text != text {
            view.text = text
        }
        view.placeholder.text = placeholder
        view.placeholder.isHidden = !text.isEmpty
        view.accessibilityLabel = placeholder
        if context.coordinator.lastFocusRequest != focusRequest {
            context.coordinator.lastFocusRequest = focusRequest
            DispatchQueue.main.async {
                if view.window == nil {
                    view.focusWhenInWindow = true
                } else {
                    view.becomeFirstResponder()
                }
            }
        }
        context.coordinator.measure(view)
    }

    func makeCoordinator() -> Coordinator { Coordinator(parent: self) }

    @MainActor
    final class Coordinator: NSObject, UITextViewDelegate {
        var parent: ComposerTextView
        var lastFocusRequest: Int

        init(parent: ComposerTextView) {
            self.parent = parent
            lastFocusRequest = parent.focusRequest
        }

        func textViewDidChange(_ textView: UITextView) {
            parent.text = textView.text
            (textView as? ComposerUITextView)?.placeholder.isHidden = !textView.text.isEmpty
            measure(textView)
        }

        func textViewDidBeginEditing(_ textView: UITextView) {
            if !parent.focused.wrappedValue { parent.focused.wrappedValue = true }
        }

        func textViewDidEndEditing(_ textView: UITextView) {
            if parent.focused.wrappedValue { parent.focused.wrappedValue = false }
        }

        func measure(_ view: UITextView) {
            let width = view.bounds.width > 0 ? view.bounds.width : 300
            let fitting = view.sizeThatFits(CGSize(width: width, height: .greatestFiniteMagnitude)).height
            let target = min(fitting, parent.maxHeight)
            let scrolls = fitting > parent.maxHeight
            if view.isScrollEnabled != scrolls { view.isScrollEnabled = scrolls }
            if abs(parent.height - target) > 0.5 {
                let binding = parent.$height
                DispatchQueue.main.async { binding.wrappedValue = target }
            }
        }

        func key(_ key: ComposerKey) { parent.onKey(key) }
        func paste(_ providers: [NSItemProvider]) { parent.onPaste?(providers) }
        var takesFiles: Bool { parent.onPaste != nil }
    }
}

final class ComposerUITextView: UITextView {
    weak var coordinator: ComposerTextView.Coordinator?
    var focusWhenInWindow = false
    let placeholder = UILabel()

    override func didMoveToWindow() {
        super.didMoveToWindow()
        if focusWhenInWindow && window != nil {
            focusWhenInWindow = false
            becomeFirstResponder()
        }
    }

    /// A field that does not scroll stays at the top: UIKit keeps an offset for the height a shrinking field had.
    override var contentOffset: CGPoint {
        get { super.contentOffset }
        set { super.contentOffset = isScrollEnabled ? newValue : .zero }
    }

    override init(frame: CGRect, textContainer: NSTextContainer?) {
        super.init(frame: frame, textContainer: textContainer)
        placeholder.font = .preferredFont(forTextStyle: .body)
        placeholder.adjustsFontForContentSizeCategory = true
        placeholder.textColor = UIColor(Color.textTertiary)
        placeholder.isAccessibilityElement = false
        // At the largest text "Message tundra" is wider than the field: it shrinks to fit rather than cut to "Messag…".
        placeholder.adjustsFontSizeToFitWidth = true
        placeholder.minimumScaleFactor = 0.4
        placeholder.baselineAdjustment = .alignCenters
        placeholder.translatesAutoresizingMaskIntoConstraints = false
        contentInsetAdjustmentBehavior = .never
        addSubview(placeholder)
        registerForTraitChanges([UITraitPreferredContentSizeCategory.self]) { (view: ComposerUITextView, _) in
            view.followTextSize()
        }
        // On the field's frame, where the first line sits: it never scrolls with the content.
        NSLayoutConstraint.activate([
            placeholder.leadingAnchor.constraint(equalTo: frameLayoutGuide.leadingAnchor, constant: Design.Composer.horizontalInset),
            placeholder.topAnchor.constraint(equalTo: frameLayoutGuide.topAnchor, constant: Design.Composer.textInset),
            placeholder.trailingAnchor.constraint(lessThanOrEqualTo: frameLayoutGuide.trailingAnchor, constant: -Design.Composer.horizontalInset),
        ])
    }

    required init?(coder: NSCoder) { fatalError("not from a storyboard") }

    /// The system rescales the text, but an empty field keeps its line at the old size. With the keyboard up, a change of
    /// text size (bug of 2026-11-04) left the capsule tall, or the placeholder and the caret sliced at its top: the empty
    /// line is made again at the new size, once the system has set `font`.
    private func followTextSize() {
        DispatchQueue.main.async { [weak self] in
            guard let self, self.text.isEmpty else { return }
            self.font = .preferredFont(forTextStyle: .body, compatibleWith: self.traitCollection)
            self.text = " "
            self.text = ""
            self.setNeedsLayout()
        }
    }

    override func layoutSubviews() {
        super.layoutSubviews()
        coordinator?.measure(self)
    }

    // Hardware keyboard only: the on-screen keyboard's Return inserts text and never reaches a key command.
    override var keyCommands: [UIKeyCommand]? {
        let send = UIKeyCommand(input: "\r", modifierFlags: [], action: #selector(sendKey))
        let queue = UIKeyCommand(input: "\r", modifierFlags: .command, action: #selector(queueKey))
        queue.discoverabilityTitle = String(localized: "Queue after reply")
        let ctrlQueue = UIKeyCommand(input: "\r", modifierFlags: .control, action: #selector(queueKey))
        let shift = UIKeyCommand(input: "\r", modifierFlags: .shift, action: #selector(newLine))
        let option = UIKeyCommand(input: "\r", modifierFlags: .alternate, action: #selector(newLine))
        send.discoverabilityTitle = String(localized: "Send")
        for command in [send, queue, ctrlQueue, shift, option] { command.wantsPriorityOverSystemBehavior = true }
        for command in [send, queue, ctrlQueue] { command.repeatBehavior = .nonRepeatable }   // a held key sends once
        return [send, queue, ctrlQueue, shift, option]
    }

    @objc private func sendKey() {
        if markedTextRange != nil {               // an input method composing: Return confirms it, as typed
            unmarkText()
            return
        }
        coordinator?.key(.send)
    }

    @objc private func queueKey() {
        coordinator?.key(.queue)
    }

    @objc private func newLine() {
        guard isEditable else { return }
        insertText("\n")
    }

    // Pictures, files and long text pastes become attachments; short text stays inline.
    private var pasteHasFiles: Bool {
        guard coordinator?.takesFiles == true else { return false }
        let board = UIPasteboard.general
        return board.hasImages || (!board.hasStrings && !board.hasURLs && board.numberOfItems > 0)
    }

    override func canPerformAction(_ action: Selector, withSender sender: Any?) -> Bool {
        if action == #selector(paste(_:)) && pasteHasFiles { return true }
        return super.canPerformAction(action, withSender: sender)
    }

    override func paste(_ sender: Any?) {
        if pasteHasFiles {
            coordinator?.paste(UIPasteboard.general.itemProviders)
        } else if coordinator?.takesFiles == true, let text = UIPasteboard.general.string, PastedText.belongsInFile(text) {
            coordinator?.paste([ItemImport.textFile(text)])
        } else {
            super.paste(sender)
        }
    }
}

/// Text to select from (Select text, a document's text): a selection's edit menu offers ↩ Reply (or + Quote once a
/// card waits) and, for a document, 💬 Comment. `selection` follows what is selected, for the sheet's own buttons.
struct SelectableTextView: UIViewRepresentable {
    let text: String
    @Binding var selection: NSRange
    var quoteTitle: String
    /// The quote and whether its answer starts dictating (Dictate Reply).
    var onQuote: ((String, Bool) -> Void)?
    /// Dictate Reply is offered: not for a document, whose ↩ Reply goes to a chat that may not be on screen.
    var dictatesQuote = true
    var onComment: ((String, NSRange, Bool) -> Void)?

    func makeUIView(context: Context) -> UITextView {
        let view = UITextView()
        view.isEditable = false
        view.isSelectable = true
        view.font = .preferredFont(forTextStyle: .body)
        view.adjustsFontForContentSizeCategory = true
        view.backgroundColor = .clear
        view.textColor = UIColor(Color.textPrimary)
        view.textContainerInset = UIEdgeInsets(top: 12, left: 12, bottom: 12, right: 12)
        view.delegate = context.coordinator
        view.text = text
        view.dataDetectorTypes = []
        return view
    }

    func updateUIView(_ view: UITextView, context: Context) {
        context.coordinator.parent = self
        if view.text != text { view.text = text }
    }

    func makeCoordinator() -> Coordinator { Coordinator(parent: self) }

    @MainActor
    final class Coordinator: NSObject, UITextViewDelegate {
        var parent: SelectableTextView

        init(parent: SelectableTextView) { self.parent = parent }

        func textViewDidChangeSelection(_ textView: UITextView) {
            let range = textView.selectedRange
            let binding = parent.$selection
            DispatchQueue.main.async { binding.wrappedValue = range }
        }

        func textView(_ textView: UITextView, editMenuForTextIn range: NSRange,
                      suggestedActions: [UIMenuElement]) -> UIMenu? {
            let selected = (textView.text as NSString).substring(with: range)
            var mine: [UIMenuElement] = []
            if parent.onQuote != nil {
                mine.append(UIAction(title: parent.quoteTitle, image: UIImage(systemName: "arrowshape.turn.up.left")) {
                    [weak self] _ in self?.parent.onQuote?(selected, false)
                })
                if parent.dictatesQuote {
                    mine.append(UIAction(title: String(localized: "Dictate Reply"), image: UIImage(systemName: "mic")) {
                        [weak self] _ in self?.parent.onQuote?(selected, true)
                    })
                }
            }
            if let comment = parent.onComment {
                mine.append(UIAction(title: String(localized: "Comment"), image: UIImage(systemName: "text.bubble")) { _ in
                    comment(selected, range, false)
                })
                mine.append(UIAction(title: String(localized: "Dictate Comment"), image: UIImage(systemName: "mic")) { _ in
                    comment(selected, range, true)
                })
            }
            return UIMenu(children: mine + suggestedActions)
        }
    }
}

#endif
