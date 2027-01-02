import AppKit
import SHAFTKit
import SwiftUI

// The Mac half of Shared's message-text seam (Shared/Platform/MessageText.swift): a message's text in AppKit text
// views that select natively, in place and across paragraphs and blocks. A selection shows ↩ Reply (+ Quote once a card waits)
// beside it, as the web's selection button does; its right-click menu has ↩ Reply / + Quote on the selection, the
// system's Copy and Look Up, then Copy and Reply for the whole message, Copy code inside a code block, and the thumbs.

/// An answer or a message the instance sent: its Markdown, rendered (MarkdownAttributed).
struct MessageMarkdown: View {
    let source: String

    var body: some View {
        MessageTextView(source: source, markdown: true)
    }
}

/// The operator's own message: its quotes, code and plain text.
struct MessageOperatorText: View {
    let text: String

    var body: some View {
        MessageTextView(source: text, markdown: false)
    }
}

/// A document's text drawn as a message's (DocumentMarkdown on the Mac), so it selects in place: 💬 Comment beside the
/// selection with dictation. Its menu also offers ↩ Reply quoting the document; a commented passage opens its threads.
struct MessageDocument {
    let actions: DocumentActions
    /// A comment on the selection: the text view's whole text, the selected range, and whether to start dictating.
    /// Nil in an earlier chat.
    var comment: ((_ text: String, _ range: NSRange, _ dictate: Bool) -> Void)?
    var opens: ([String]) -> Void
    /// A thread whose passage to scroll into view (the pop out's comments sidebar asks), with a count so the same one
    /// can be asked again.
    var reveal: DocumentReveal?
    /// The document's path in notes/docs/, against which its relative links resolve.
    var path: String? = nil
    /// The instance whose document it is.
    var instance: String? = nil
    /// ⌘F in the document (`PageFind`): this text is what its bar searches.
    var find: PageFind? = nil
    /// The document as shown: when it changes, what is being read stays in place.
    var version: DocumentDetail? = nil
    var selectionActionTitle: String? = nil
    var citation: CommentAnchor? = nil
}

struct MessageTextView: NSViewRepresentable {
    let source: String
    let markdown: Bool
    var document: MessageDocument?
    private var style = ReadingStyle()
    @Environment(\.messageMenu) private var menu
    @Environment(\.quoteSource) private var quoteSource
    @Environment(\.quoteInPlace) private var quoteInPlace
    @Environment(\.documentZoom) private var zoom
    @Environment(ChatScreenModel.self) private var screen: ChatScreenModel?
    @Environment(DocumentsStore.self) private var docs: DocumentsStore?
    @Environment(InstancesStore.self) private var instances: InstancesStore?
    @Environment(FilePreview.self) private var preview: FilePreview?
    @Environment(\.openWindow) private var openWindow

    func makeNSView(context: Context) -> MessageNSView {
        let view = MessageNSView()
        view.coordinator = context.coordinator
        context.coordinator.view = view
        return view
    }

    func updateNSView(_ view: MessageNSView, context: Context) {
        context.coordinator.screen = screen
        context.coordinator.docs = docs
        context.coordinator.client = instances?.client
        context.coordinator.preview = preview
        context.coordinator.openWindow = openWindow
        context.coordinator.menu = menu
        context.coordinator.quoteSource = quoteSource
        context.coordinator.inPlace = quoteInPlace
        context.coordinator.document = document
        if let find = document?.find {
            view.finder = find
            if find.engine !== view { find.engine = view }
        }
        // A suggestion declined changes no text, and takes the bar above it away.
        if let version = document?.version {
            if let before = context.coordinator.version, before != version { view.hold() }
            context.coordinator.version = version
        }
        context.coordinator.show(source, markdown: markdown, scale: style.size.scale * zoom,
                                 design: style.font.design.systemDesign)
        if let reveal = document?.reveal, reveal != context.coordinator.revealed {
            context.coordinator.revealed = reveal
            // After this update's layout: the text may have just been drawn at a new zoom.
            DispatchQueue.main.async { [weak view] in view?.reveal(thread: reveal.thread) }
        }
        if let citation = document?.citation, citation != context.coordinator.citation {
            context.coordinator.citation = citation
            DispatchQueue.main.async { [weak view] in view?.reveal(citation: citation) }
        }
    }

    func sizeThatFits(_ proposal: ProposedViewSize, nsView: MessageNSView, context: Context) -> CGSize? {
        nsView.size(for: proposal, hugging: !markdown, limit: style.measure * zoom)
    }

    func makeCoordinator() -> Coordinator { Coordinator(screen: screen, openWindow: openWindow) }

    @MainActor
    final class Coordinator: NSObject, NSTextViewDelegate {
        /// The chat screen and the message's menu, as of the last update.
        var screen: ChatScreenModel?
        var docs: DocumentsStore?
        var client: APIClient?
        var preview: FilePreview?
        var openWindow: OpenWindowAction
        var menu: MessageMenuContext?
        var quoteSource = ""
        /// Outside a chat (Unread): what Reply and Quote do there.
        var inPlace: QuoteInPlace?
        var document: MessageDocument?
        weak var view: MessageNSView?
        var revealed: DocumentReveal?
        var citation: CommentAnchor?
        var version: DocumentDetail?
        private var shown: (source: String, markdown: Bool, scale: CGFloat, design: NSFontDescriptor.SystemDesign)?

        init(screen: ChatScreenModel?, openWindow: OpenWindowAction) {
            self.screen = screen
            self.openWindow = openWindow
        }

        var quoteTitle: String {
            if let document { return document.actions.quoteTitle }
            if screen == nil, let inPlace {
                return inPlace.hasQuotes() ? String(localized: "+ Quote") : String(localized: "\u{21A9}\u{FE0E} Reply")
            }
            return screen?.chat.draft.quotes.isEmpty != false ? String(localized: "\u{21A9}\u{FE0E} Reply")
                                                               : String(localized: "+ Quote")
        }

        var canQuote: Bool {
            if let document { return !document.actions.archived }
            if screen == nil, let inPlace { return inPlace.canReply }
            return screen?.archived == false
        }

        /// Draw `source` unless it is what is shown: a refresh of the feed keeps a selection made meanwhile.
        func show(_ source: String, markdown: Bool, scale: CGFloat, design: NSFontDescriptor.SystemDesign = .default) {
            guard shown?.source != source || shown?.markdown != markdown || shown?.scale != scale
                    || shown?.design != design, let view else {
                view?.updateReplyButton()
                return
            }
            shown = (source, markdown, scale, design)
            let appearance = view.effectiveAppearance
            let comments = document != nil
            view.isDocument = comments
            let key = RenderCache.Key(source: source, markdown: markdown, scale: scale, appearance: appearance.name,
                                      comments: comments, design: design)
            appearance.performAsCurrentDrawingAppearance {
                view.show(RenderCache.rendered(key) {
                    markdown ? MarkdownAttributed.render(source, scale: scale, design: design, comments: comments)
                             : MarkdownAttributed.operatorText(source, scale: scale, design: design)
                })
            }
        }

        /// Text blocks and attributed syntax colours must be rebuilt under the new effective appearance.
        func appearanceChanged() {
            guard let previous = shown else { return }
            shown = nil
            show(previous.source, markdown: previous.markdown, scale: previous.scale, design: previous.design)
        }

        func textView(_ textView: NSTextView, clickedOnLink link: Any, at charIndex: Int) -> Bool {
            follow(link, flags: NSApp.currentEvent?.modifierFlags ?? NSEvent.modifierFlags)
        }

        /// A click on a link: a document or an artifact opens in the app, in a tab, a tab behind or a window of its own
        /// by the keys held (`LinkClick`); a web link goes on to the system. False only for a link AppKit should open itself.
        func follow(_ link: Any, flags: NSEvent.ModifierFlags) -> Bool {
            let url = (link as? URL) ?? (link as? String).flatMap { URL(string: $0) }
            guard let url else { return true }
            UXLog.shared.record(.notice, "link")
            if let number = Footnotes.number(in: url) {
                view?.reveal(footnote: number)
                return true
            }
            if let document, let threads = CommentHighlight.threads(in: url) {
                document.opens(threads)
                return true
            }
            let instance = document?.instance ?? inPlace?.instance ?? screen?.instance
            let open: (@MainActor (String) -> Void)? = if document != nil || screen != nil || inPlace != nil {
                { [self] path in
                    if let document {
                        let click = LinkClick.of(flags)
                        if click != .tab, let instance = document.instance {
                            LinkWindows.follow(path, instance: instance, cid: docs?.cid, archived: document.actions.archived,
                                               click: click, using: openWindow)
                        } else {
                            document.actions.openDocument(path)
                        }
                    } else if let inPlace {
                        inPlace.openDocument(path)
                    } else {
                        screen?.openClickedTarget(path, using: openWindow, flags: flags)
                    }
                }
            } else {
                nil
            }
            return ChatLink.follow(url, instance: instance, from: document?.path, client: client,
                                   preview: preview, open: open)
        }

        func textViewDidChangeSelection(_ notification: Notification) {
            view?.updateReplyButton()
        }

        /// ↩ Reply / + Quote on the selection: a card in the composer, its answer focused; `dictate`, its 🎙: the answer
        /// starts dictating at once.
        func quoteSelection(dictate: Bool = false) {
            guard let view, let selected = view.selectedText else { return }
            if let document {
                document.actions.reply(selected)
            } else if let screen {
                screen.quote(Quote.selectionText(selected, source: quoteSource), dictate: dictate,
                             replyTo: screen.replyIdentity(file: menu?.file, k: menu?.k))
            } else {
                inPlace?.quote(Quote.selectionText(selected, source: quoteSource), dictate)
            }
            view.collapseSelection()
        }

        /// 💬 Comment on the selection of a document's text.
        func commentOnSelection(dictate: Bool) {
            guard let view, let comment = document?.comment, view.selectedText != nil,
                  let range = view.selectedRange else { return }
            let (shown, mapped) = DocumentSelection.withoutFootnotes(view.rendered.text, selecting: range)
            comment(shown, mapped, dictate)
        }

        func textView(_ view: NSTextView, menu: NSMenu, for event: NSEvent, at charIndex: Int) -> NSMenu? {
            ReadOnlyTextMenu.trim(menu)
            var top: [NSMenuItem] = []
            // A selection made before the right-click (not the word the click itself selects, for Look Up).
            if let message = self.view, message.selectedBeforeMenu, message.selectedText != nil {
                if document?.comment != nil, canQuote || document?.selectionActionTitle != nil {
                    let custom = document?.selectionActionTitle
                    top.append(MenuAction.item(custom ?? String(localized: "Comment"),
                                               symbol: custom == nil ? "text.bubble" : "quote") { [weak self] in
                        self?.commentOnSelection(dictate: false)
                    })
                    if custom == nil {
                        top.append(MenuAction.item(String(localized: "Dictate Comment"), symbol: "mic") { [weak self] in
                            self?.commentOnSelection(dictate: true)
                        })
                    }
                }
                if canQuote {
                    top.append(MenuAction.item(quoteTitle, symbol: "arrowshape.turn.up.left") { [weak self] in
                        self?.quoteSelection()
                    })
                    if document == nil {
                        top.append(MenuAction.item(String(localized: "Dictate Reply"), symbol: "mic") { [weak self] in
                            self?.quoteSelection(dictate: true)
                        })
                    }
                }
            }
            for (index, item) in top.enumerated() { menu.insertItem(item, at: index) }
            if !top.isEmpty { menu.insertItem(.separator(), at: top.count) }

            var bottom: [NSMenuItem] = []
            let rendered = self.view?.rendered ?? .empty
            let length = rendered.text.length
            if let code = rendered.codeBlocks.first(where: {
                NSLocationInRange(charIndex, NSIntersectionRange($0.range, NSRange(location: 0, length: length)))
            }) {
                bottom.append(MenuAction.item(String(localized: "Copy code"), symbol: "chevron.left.forwardslash.chevron.right") {
                    Clipboard.copy(code.code)
                })
            }
            if let context = self.menu, !context.source.isEmpty {
                let source = context.source
                bottom.append(MenuAction.item(String(localized: "Copy message"), symbol: "doc.on.doc") {
                    Clipboard.copy(source)
                })
                if screen?.archived == false {
                    bottom.append(MenuAction.item(String(localized: "Reply to message"), symbol: "arrowshape.turn.up.left") {
                        [weak self] in
                        guard let screen = self?.screen else { return }
                        screen.reply(with: source, file: screen.replyIdentity(file: context.file, k: context.k))
                    })
                    bottom.append(MenuAction.item(String(localized: "Reply by Dictating"), symbol: "mic") {
                        [weak self] in
                        guard let screen = self?.screen else { return }
                        screen.reply(with: source, file: screen.replyIdentity(file: context.file, k: context.k),
                                     dictate: true)
                    })
                } else if screen == nil, let inPlace, inPlace.canReply {
                    bottom.append(MenuAction.item(String(localized: "Reply to message"), symbol: "arrowshape.turn.up.left") {
                        inPlace.reply(source, false)
                    })
                    bottom.append(MenuAction.item(String(localized: "Reply by Dictating"), symbol: "mic") {
                        inPlace.reply(source, true)
                    })
                }
            }
            if let key = self.menu?.key, screen?.archived == false {
                bottom.append(MenuAction.item(String(localized: "New Thread From Here"), symbol: "arrow.triangle.branch") {
                    [weak self] in self?.screen?.fork(key: key)
                })
            }
            if let source = self.menu?.source, !source.isEmpty, screen?.archived == false, screen?.contextGroup != nil {
                let selected = self.view?.selectedBeforeMenu == true ? self.view?.selectedText : nil
                bottom.append(MenuAction.item(String(localized: "Confirm as Decision…"), symbol: "checkmark.circle") {
                    [weak self] in self?.screen?.decide(selected ?? source)
                })
                if screen?.canSaveQuestion == true {
                    bottom.append(MenuAction.item(String(localized: "Save as Open Question…"), symbol: "questionmark.circle") {
                        [weak self] in self?.screen?.saveQuestion(selected ?? source)
                    })
                }
            }
            if let cancel = self.menu?.cancel {
                bottom.append(MenuAction.item(String(localized: "Cancel"), symbol: "xmark") { cancel() })
            }
            if let item = self.menu?.reactionItem, let chat = screen?.chat, let target = chat.readTarget(for: item) {
                if chat.isRead(item) {
                    let read = NSMenuItem(title: String(localized: "Read"), action: nil, keyEquivalent: "")
                    read.image = NSImage(systemSymbolName: "checkmark", accessibilityDescription: nil)
                    read.isEnabled = false
                    bottom.append(read)
                } else {
                    bottom.append(MenuAction.item(String(localized: "Mark as Read")) { [weak chat] in
                        chat?.markRead(target)
                    })
                }
            }
            if let item = self.menu?.reactionItem, screen?.chat.canReact(to: item) == true {
                let current = item.reactions.first(where: { $0.by == "operator" })?.emoji
                let submenu = NSMenu()
                for emoji in ReactionMenu.emojis {
                    let choice = MenuAction.item(emoji) { [weak self] in self?.screen?.react(item, emoji: emoji) }
                    choice.state = emoji == current ? .on : .off
                    submenu.addItem(choice)
                }
                let react = NSMenuItem(title: String(localized: "React"), action: nil, keyEquivalent: "")
                react.submenu = submenu
                bottom.append(react)
                if current != nil {
                    bottom.append(MenuAction.item(String(localized: "Remove Reaction")) { [weak self] in
                        self?.screen?.react(item, emoji: "")
                    })
                }
            }
            if let context = self.menu, context.rateable {
                let rating = context.rating
                bottom.append(.separator())
                for thumb in ["up", "down"] {
                    let lit = rating?.thumb == thumb
                    let title = thumb == "up" ? (lit ? "Remove thumbs up" : "Thumbs up")
                                              : (lit ? "Remove thumbs down" : "Thumbs down")
                    bottom.append(MenuAction.item(String(localized: String.LocalizationValue(title)),
                                                  symbol: "hand.thumbs\(thumb)\(lit ? ".fill" : "")") { [weak self] in
                        self?.screen?.thumb(thumb, k: context.k, file: context.file, current: rating)
                    })
                }
            }
            if !bottom.isEmpty {
                menu.addItem(.separator())
                for item in bottom { menu.addItem(item) }
            }
            return menu
        }
    }
}

/// A message's text: one attributed string in one layout, in as many text views as it has segments
/// (`MarkdownAttributed.Segment`). Prose and document tables wrap to the column; code and chat tables can scroll
/// sideways inside their rounded `elevated` blocks. The views share their selection, as the views of one
/// layout do, so a selection still runs from a paragraph through a code block into the next.
final class MessageNSView: NSView {
    weak var coordinator: MessageTextView.Coordinator?
    /// The find bar searching this text, told when the text changes under it.
    weak var finder: PageFind?
    /// Find's matches in `storage`, and the current one.
    private var findMatches: [NSRange] = []
    private var findIndex = -1
    private(set) var rendered = MarkdownAttributed.Rendered.empty
    private var measure = MarkdownAttributed.Measure(.empty)
    private let storage = NSTextStorage()
    private let manager = MessageLayoutManager()
    private var parts: [Part] = []
    private var tableColumns: [NSRange: [CGFloat]] = [:]
    /// What the reader had in sight before a document's text changed, until the page is laid out again.
    private var held: Held?

    private struct Held {
        let place: ReadingPlace?
        /// How far down the window each character of the old text stood; nil for one that was not drawn.
        let height: (Int) -> CGFloat?
        /// The text's lower edge, from the top of what is in sight.
        let bottom: CGFloat
    }
    private let replyButton = SelectionReplyButton(title: "", target: nil, action: nil)
    private let dictateButton = SelectionReplyButton(title: "🎙", target: nil, action: nil)
    /// A document's text: links draw their own colour (a passage is a link too), and the button beside a selection
    /// is Comment, with a mic beside it.
    var isDocument = false {
        didSet {
            guard isDocument != oldValue else { return }
            for part in parts { style(part.text) }
        }
    }

    /// A segment's view: the text alone, or the text inside a block.
    private struct Part {
        let kind: MarkdownAttributed.Segment.Kind
        let container: MessageTextContainer
        let text: MessageNSTextView
        let block: MessageBlockView?
        var view: NSView { block ?? text }
    }

    override init(frame: NSRect) {
        super.init(frame: frame)
        storage.addLayoutManager(manager)
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("not from a nib") }

    override var isFlipped: Bool { true }

    override func viewDidChangeEffectiveAppearance() {
        super.viewDidChangeEffectiveAppearance()
        coordinator?.appearanceChanged()
        needsDisplay = true
    }

    func size(fitting width: CGFloat) -> CGSize {
        measure.layout(width: width).size
    }

    func size(for proposal: ProposedViewSize, hugging: Bool, limit: CGFloat = Design.measure) -> CGSize {
        measure.size(for: proposal, hugging: hugging, limit: limit)
    }

    func show(_ rendered: MarkdownAttributed.Rendered) {
        if isDocument { hold() }
        self.rendered = rendered
        measure = MarkdownAttributed.Measure(rendered, after: measure)
        reconcile(rendered.segments)
        for (index, (part, segment)) in zip(parts, rendered.segments).enumerated() {
            part.text.needsDisplay = true
            part.block?.needsDisplay = true
            part.container.end = index == parts.count - 1 ? .max : NSMaxRange(segment.range)
            part.block?.show(code: rendered.codeBlocks.first { $0.range == segment.range })
        }
        storage.setAttributedString(rendered.text)
        tableColumns.removeAll()
        needsLayout = true
        updateReplyButton()
        if !findMatches.isEmpty || finder?.shown == true {
            findMatches = []
            findIndex = -1
            finder?.contentChanged()
        }
    }

    /// A document's new version keeps what is being read where it is: the scroll view would keep its offset, and move
    /// the text by all that changed above it. Below the text, at its comments, their place is held instead.
    func hold() {
        guard held == nil, storage.length > 0, let clip = enclosingScrollView?.contentView,
              clip.bounds.minY + clip.contentInsets.top > 1 else { return }
        let top = clip.bounds.minY + clip.contentInsets.top
        let bottom = convert(bounds, to: clip).maxY - top
        var place: ReadingPlace?
        var heights: [Int: CGFloat] = [:]
        if bottom > 0, let first = character(at: convert(NSPoint(x: 0, y: top), from: clip).y) {
            let text = storage.string as NSString
            let last = max(first, character(at: convert(NSPoint(x: 0, y: clip.bounds.maxY), from: clip).y) ?? text.length)
            place = ReadingPlace(text: storage.string, at: first, through: last)
            var start = text.lineRange(for: NSRange(location: first, length: 0)).location
            while start < text.length, start <= last {
                heights[start] = lineTop(at: start).map { convert(NSPoint(x: 0, y: $0), to: clip).y - top }
                start = NSMaxRange(text.lineRange(for: NSRange(location: start, length: 0)))
            }
        }
        held = Held(place: place, height: { heights[$0] }, bottom: bottom)
        // After this update's layout, with whatever came or went above the text.
        DispatchQueue.main.async { [weak self] in self?.release() }
    }

    private func release() {
        guard let held else { return }
        self.held = nil
        guard let scroll = enclosingScrollView else { return }
        scroll.documentView?.layoutSubtreeIfNeeded()
        layoutSubtreeIfNeeded()
        let clip = scroll.contentView
        let top = clip.bounds.minY + clip.contentInsets.top
        var moved: CGFloat?
        if let place = held.place {
            if let found = place.found(in: storage.string), let before = held.height(found.old), let now = lineTop(at: found.new) {
                moved = convert(NSPoint(x: 0, y: now), to: clip).y - top - before
            }
        } else {
            moved = convert(bounds, to: clip).maxY - top - held.bottom
        }
        guard let moved, abs(moved) >= 1 else { return }
        var bounds = clip.bounds
        bounds.origin.y += moved
        clip.scroll(to: clip.constrainBoundsRect(bounds).origin)
        scroll.reflectScrolledClipView(clip)
    }

    /// The first character drawn at `y` or below it.
    private func character(at y: CGFloat) -> Int? {
        guard let part = parts.first(where: { $0.view.frame.maxY > y }) else { return nil }
        let point = part.text.convert(NSPoint(x: 0, y: max(y, part.view.frame.minY)), from: self)
        let glyph = manager.glyphIndex(for: NSPoint(x: 0, y: max(0, point.y - part.text.textContainerOrigin.y)), in: part.container)
        return glyph < manager.numberOfGlyphs ? manager.characterIndexForGlyph(at: glyph) : nil
    }

    /// Where the line that starts at a character is drawn.
    private func lineTop(at character: Int) -> CGFloat? {
        guard character < storage.length else { return nil }
        let glyph = manager.glyphIndexForCharacter(at: character)
        guard let container = manager.textContainer(forGlyphAt: glyph, effectiveRange: nil), let view = container.textView else {
            return nil
        }
        var origin = manager.lineFragmentRect(forGlyphAt: glyph, effectiveRange: nil).origin
        origin.y += view.textContainerOrigin.y
        return convert(origin, from: view).y
    }

    /// The views for these segments. A streaming reply only grows at its end: the views it has stay, so a selection
    /// or a block scrolled sideways does not jump with each token.
    private func reconcile(_ segments: [MarkdownAttributed.Segment]) {
        var same = 0
        while same < min(parts.count, segments.count), parts[same].kind == segments[same].kind { same += 1 }
        while parts.count > same {
            parts.removeLast().view.removeFromSuperview()
            manager.removeTextContainer(at: parts.count)
        }
        for segment in segments.dropFirst(same) { parts.append(makePart(segment.kind)) }
    }

    private func makePart(_ kind: MarkdownAttributed.Segment.Kind) -> Part {
        let container = MessageTextContainer()
        manager.addTextContainer(container)
        let text = MessageNSTextView(frame: .zero, textContainer: container)
        text.isEditable = false
        text.isSelectable = true
        text.isRichText = true
        text.writingToolsBehavior = .none        // see MacChrome.writingToolsAffordance
        text.drawsBackground = false
        text.textContainerInset = .zero
        text.isVerticallyResizable = false
        text.isHorizontallyResizable = false
        text.clipsToBounds = false
        style(text)
        text.delegate = coordinator
        text.message = self
        let block = kind == .prose ? nil : MessageBlockView(text: text, code: kind == .code)
        let part = Part(kind: kind, container: container, text: text, block: block)
        addSubview(part.view)
        for button in [replyButton, dictateButton] where button.superview === self {
            addSubview(button)       // stays on top
        }
        return part
    }

    private func style(_ text: MessageNSTextView) {
        text.linkTextAttributes = [.cursor: NSCursor.pointingHand]
    }

    override func layout() {
        super.layout()
        let placed = measure.layout(width: bounds.width).placed
        for (segment, place) in zip(rendered.segments, placed) {
            guard let columns = place.columns,
                  let table = rendered.tables.first(where: { $0.range == segment.range }),
                  columns != (tableColumns[table.range] ?? table.natural) else { continue }
            table.install(columns, in: storage, range: table.range)
            tableColumns[table.range] = columns
        }
        for (part, place) in zip(parts, placed) {
            if let block = part.block {
                part.container.limit = place.wraps ?? .greatestFiniteMagnitude
                block.frame = place.frame
                block.place(content: place.content)
            } else {
                part.container.limit = place.frame.width
                part.text.frame = place.frame
            }
        }
        updateReplyButton()
    }

    /// Scrolls to the comment link and shows a Find indicator for the passage itself.
    func reveal(thread: CommentThread) {
        layoutSubtreeIfNeeded()
        if let mark = markedPassage(thread.id) {
            var loose = mark.loose
            if case .found(let place) = thread.place, place.loose { loose = true }
            reveal(range: mark.range, indicator: !loose)
        } else if let place = Anchoring.locate(thread, in: storage.string) {
            reveal(range: place.range, indicator: !place.loose)
        }
    }

    func reveal(citation: CommentAnchor) {
        layoutSubtreeIfNeeded()
        if let range = markedPassage("citation")?.range ?? Anchoring.locate(citation, in: storage.string) {
            reveal(range: range)
        }
    }

    private func markedPassage(_ id: String) -> (range: NSRange, loose: Bool)? {
        var found: NSRange?, loose = false
        storage.enumerateAttribute(.link, in: NSRange(location: 0, length: storage.length)) { value, range, stop in
            let url = (value as? URL) ?? (value as? String).flatMap { URL(string: $0) }
            if CommentHighlight.threads(in: url)?.contains(id) == true {
                found = found.map { NSUnionRange($0, range) } ?? range
                loose = loose || CommentHighlight.isLoose(url)
            } else if found != nil {
                stop.pointee = true
            }
        }
        return found.map { ($0, loose) }
    }

    /// Scrolls the enclosing scroll view to a footnote's item and bounces it as a commented passage does.
    func reveal(footnote: Int) {
        layoutSubtreeIfNeeded()
        var found: NSRange?
        storage.enumerateAttribute(.footnoteNote, in: NSRange(location: 0, length: storage.length)) { value, range, stop in
            if (value as? Int) == footnote {
                found = found.map { NSUnionRange($0, range) } ?? range
            } else if let other = value as? Int, other != footnote, found != nil {
                stop.pointee = true
            }
        }
        guard let found else { return }
        reveal(range: found)
    }

    private func reveal(range found: NSRange, indicator: Bool = true) {
        let glyphs = manager.glyphRange(forCharacterRange: found, actualCharacterRange: nil)
        var rect = NSRect.null
        var first: (text: MessageNSTextView, range: NSRange)?
        for part in parts {
            let inPart = manager.glyphRange(for: part.container)
            let shared = NSIntersectionRange(glyphs, inPart)
            guard shared.length > 0 else { continue }
            let box = manager.boundingRect(forGlyphRange: shared, in: part.container)
            rect = rect.union(convert(box, from: part.text))
            if first == nil { first = (part.text, manager.characterRange(forGlyphRange: shared, actualGlyphRange: nil)) }
        }
        guard !rect.isNull else { return }
        // Leave a few lines above it, as a scroll to a heading does.
        scrollToVisible(rect.insetBy(dx: 0, dy: -80))
        guard indicator else { return }
        // After the scroll has settled, or the indicator is drawn where the text was.
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) {
            if let first { first.text.showFindIndicator(for: first.range) }
        }
    }

    // MARK: Selection

    /// The selected text, trimmed; nil when nothing is selected.
    var selectedText: String? { parts.first?.text.selectedText }

    /// The selection's range in the text (the views of one layout share it).
    var selectedRange: NSRange? {
        guard let range = parts.first?.text.selectedRange(), range.length > 0 else { return nil }
        return range
    }

    /// Whether text was selected when the right-click came (a right-click on a word selects it, for Look Up).
    var selectedBeforeMenu = false

    func collapseSelection() {
        guard let text = parts.first?.text else { return }
        text.setSelectedRange(NSRange(location: NSMaxRange(text.selectedRange()), length: 0))
        updateReplyButton()
    }

    /// The keyboard has gone: from a view of this message to another of it (a right-click on the selection), or away.
    func keyboardLeft() {
        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            if !self.holdsKeyboard, let text = self.parts.first?.text {
                text.setSelectedRange(NSRange(location: text.selectedRange().location, length: 0))
            }
            self.updateReplyButton()
        }
    }

    private var holdsKeyboard: Bool {
        guard let first = window?.firstResponder as? MessageNSTextView else { return false }
        return first.message === self
    }

    @objc private func replyClicked(_ sender: Any?) {
        UXControlLog.used("selection_reply", title: nil, at: UXPlace(file: #fileID, line: #line, function: #function))
        coordinator?.quoteSelection()
    }

    @objc private func commentClicked(_ sender: Any?) {
        UXControlLog.used("selection_comment", title: nil, at: UXPlace(file: #fileID, line: #line, function: #function))
        coordinator?.commentOnSelection(dictate: false)
    }

    @objc private func dictateClicked(_ sender: Any?) {
        UXControlLog.used("selection_dictate", title: nil, at: UXPlace(file: #fileID, line: #line, function: #function))
        coordinator?.commentOnSelection(dictate: true)
    }

    @objc private func dictateReplyClicked(_ sender: Any?) {
        UXControlLog.used("selection_dictate_reply", title: nil, at: UXPlace(file: #fileID, line: #line, function: #function))
        coordinator?.quoteSelection(dictate: true)
    }

    /// Show Reply (or Quote) beside a chat selection, or Comment and dictation beside a document selection.
    func updateReplyButton() {
        guard let coordinator, coordinator.canQuote || coordinator.document?.selectionActionTitle != nil,
              let range = selectedRange, selectedText != nil, holdsKeyboard
        else {
            hideReplyButtons()
            return
        }
        let glyphs = manager.glyphRange(forCharacterRange: NSRange(location: max(NSMaxRange(range) - 1, range.location),
                                                                   length: 1), actualCharacterRange: nil)
        guard glyphs.length > 0, let container = manager.textContainer(forGlyphAt: glyphs.location, effectiveRange: nil),
              let view = container.textView else {
            hideReplyButtons()
            return
        }
        let rect = convert(manager.boundingRect(forGlyphRange: glyphs, in: container), from: view)
        // In a document the selection is there to be commented on (↩ Reply stays in its right-click menu).
        let comments = coordinator.document?.comment != nil
        let custom = coordinator.document?.selectionActionTitle
        let title = custom ?? (comments ? String(localized: "Comment") : coordinator.quoteTitle)
        replyButton.title = title
        replyButton.refusesFirstResponder = true
        replyButton.target = self
        replyButton.action = comments ? #selector(commentClicked(_:)) : #selector(replyClicked(_:))
        replyButton.setAccessibilityLabel(title)
        replyButton.toolTip = custom ?? (comments ? String(localized: "Comment on the selection")
                                                  : String(localized: "Quote the selection in your message"))
        replyButton.sizeToFit()
        let size = replyButton.frame.size
        let gap: CGFloat = 4
        let micWidth = dictateButton.intrinsicContentSize.width
        // The 🎙 stands beside every Reply, Quote and Comment (2026-12-21); a document's ↩ Reply goes to another chat
        // and has none.
        let mic = custom == nil && (comments || coordinator.document == nil)
        let width = mic ? size.width + gap + micWidth : size.width
        let x = min(max(0, rect.maxX - width / 2), max(0, bounds.width - width))
        let below = rect.maxY + gap
        let y = comments && below + size.height > bounds.height ? max(0, rect.minY - gap - size.height) : below
        replyButton.frame = NSRect(x: x, y: y, width: size.width, height: size.height)
        if replyButton.superview !== self { addSubview(replyButton) }
        guard mic else {
            dictateButton.removeFromSuperview()
            return
        }
        dictateButton.target = self
        dictateButton.action = comments ? #selector(dictateClicked(_:)) : #selector(dictateReplyClicked(_:))
        dictateButton.setAccessibilityLabel(comments ? String(localized: "Dictate a comment")
                                                     : String(localized: "Reply by dictating"))
        dictateButton.toolTip = comments ? String(localized: "Comment on the selection by dictating")
                                         : String(localized: "Quote the selection and dictate your answer")
        dictateButton.frame = NSRect(x: x + size.width + gap, y: y, width: micWidth, height: size.height)
        if dictateButton.superview !== self { addSubview(dictateButton) }
    }

    private func hideReplyButtons() {
        replyButton.removeFromSuperview()
        dictateButton.removeFromSuperview()
    }
}

/// The layout of a message: an inline code's background is a pill, a Markdown rule a hairline across the column.
/// Find in a document drawn here (the Mac's side panel): every match tinted, the current one stronger, scrolled to and
/// bounced as Find does. The tints are the layout manager's temporary attributes: the text itself is not touched.
extension MessageNSView: FindEngine {
    var available: Bool { true }

    func search(_ query: String) async -> FindState? {
        let text = storage.string as NSString
        var matches: [NSRange] = []
        var from = 0
        while from < text.length {
            let found = text.range(of: query, options: [.caseInsensitive], range: NSRange(location: from, length: text.length - from))
            guard found.location != NSNotFound, found.length > 0 else { break }
            matches.append(found)
            from = NSMaxRange(found)
        }
        findMatches = matches
        // The first match from the top of what shows, as Find starts where the reader is.
        let top = visibleRect.minY
        findIndex = matches.isEmpty ? -1 : (matches.firstIndex { (findRect($0)?.minY ?? 0) >= top } ?? 0)
        paintFind()
        scrollToFound()
        return FindState(count: matches.count, index: findIndex)
    }

    func step(forward: Bool) async -> FindState? {
        guard !findMatches.isEmpty else { return FindState(count: 0, index: -1) }
        findIndex = (findIndex + (forward ? 1 : -1) + findMatches.count) % findMatches.count
        paintFind()
        scrollToFound()
        return FindState(count: findMatches.count, index: findIndex)
    }

    func clear() {
        findMatches = []
        findIndex = -1
        paintFind()
    }

    func shown(_ shown: Bool) {}

    func focusContent() {}

    private func paintFind() {
        let all = NSRange(location: 0, length: storage.length)
        manager.removeTemporaryAttribute(.backgroundColor, forCharacterRange: all)
        manager.removeTemporaryAttribute(.foregroundColor, forCharacterRange: all)
        for (index, range) in findMatches.enumerated() where NSMaxRange(range) <= storage.length {
            // The current match as Find marks it, dark text on yellow in either appearance; the others tinted.
            manager.addTemporaryAttributes(index == findIndex
                                           ? [.backgroundColor: NSColor.findHighlightColor, .foregroundColor: NSColor.black]
                                           : [.backgroundColor: NSColor.systemYellow.withAlphaComponent(0.35)],
                                           forCharacterRange: range)
        }
        for part in parts { part.text.needsDisplay = true }
    }

    /// Where `range` is drawn, in this view, and the text view that draws its start.
    private func findRect(_ range: NSRange) -> NSRect? {
        layoutSubtreeIfNeeded()
        let glyphs = manager.glyphRange(forCharacterRange: range, actualCharacterRange: nil)
        var rect = NSRect.null
        for part in parts {
            let shared = NSIntersectionRange(glyphs, manager.glyphRange(for: part.container))
            guard shared.length > 0 else { continue }
            rect = rect.union(convert(manager.boundingRect(forGlyphRange: shared, in: part.container), from: part.text))
        }
        return rect.isNull ? nil : rect
    }

    private func scrollToFound() {
        guard findMatches.indices.contains(findIndex), let rect = findRect(findMatches[findIndex]) else { return }
        if !visibleRect.contains(rect) { scrollToVisible(rect.insetBy(dx: 0, dy: -80)) }
        let range = findMatches[findIndex]
        let glyphs = manager.glyphRange(forCharacterRange: range, actualCharacterRange: nil)
        guard let part = parts.first(where: { NSIntersectionRange(glyphs, manager.glyphRange(for: $0.container)).length > 0 })
        else { return }
        // After the scroll has settled, or the indicator is drawn where the text was.
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) { part.text.showFindIndicator(for: range) }
    }
}

final class MessageLayoutManager: NSLayoutManager {
    override func drawBackground(forGlyphRange glyphsToShow: NSRange, at origin: NSPoint) {
        super.drawBackground(forGlyphRange: glyphsToShow, at: origin)
        guard let storage = textStorage else { return }
        let characters = characterRange(forGlyphRange: glyphsToShow, actualGlyphRange: nil)
        storage.enumerateAttribute(.thematicRule, in: characters) { value, range, _ in
            guard value != nil else { return }
            let glyphs = glyphRange(forCharacterRange: range, actualCharacterRange: nil)
            enumerateLineFragments(forGlyphRange: glyphs) { rect, _, _, _, _ in
                MacColor.hairline.setFill()
                NSRect(x: origin.x + rect.minX, y: (origin.y + rect.midY).rounded(.down), width: rect.width, height: 1).fill()
            }
        }
    }

    override func fillBackgroundRectArray(_ rectArray: UnsafePointer<NSRect>, count rectCount: Int,
                                          forCharacterRange charRange: NSRange, color: NSColor) {
        guard let storage = textStorage, charRange.location < storage.length,
              storage.attribute(.inlineCode, at: charRange.location, effectiveRange: nil) != nil,
              color == MacColor.elevated else {
            super.fillBackgroundRectArray(rectArray, count: rectCount, forCharacterRange: charRange, color: color)
            return
        }
        color.setFill()
        for index in 0..<rectCount {
            let rect = rectArray[index].insetBy(dx: -Design.Space.s4 / 2, dy: 0)
            NSBezierPath(roundedRect: rect, xRadius: Design.Radius.pill, yRadius: Design.Radius.pill).fill()
        }
    }
}

/// A code block or a table: an `elevated` rounded block whose text scrolls sideways inside it, and for code a header
/// row with the language at its left and Copy at its right (spec §3), which stay in place while the code scrolls.
final class MessageBlockView: NSView {
    private let text: MessageNSTextView
    private let scroll = MessageBlockScrollView()
    private let language = NSTextField(labelWithString: "")
    private let copyButton = NSButton(title: "", target: nil, action: nil)
    private let rule = NSBox()
    private let isCode: Bool
    private var code = ""
    private var copied: Task<Void, Never>?

    init(text: MessageNSTextView, code: Bool) {
        self.text = text
        isCode = code
        super.init(frame: .zero)
        wantsLayer = true
        layer?.cornerRadius = Design.Radius.card
        layer?.cornerCurve = .continuous
        layer?.masksToBounds = true
        scroll.drawsBackground = false
        scroll.automaticallyAdjustsContentInsets = false     // the window's insets are the feed's, not a block's
        scroll.hasHorizontalScroller = true
        scroll.hasVerticalScroller = false
        scroll.autohidesScrollers = true
        scroll.scrollerStyle = .overlay
        scroll.horizontalScrollElasticity = .allowed
        scroll.verticalScrollElasticity = .none
        scroll.borderType = .noBorder
        scroll.documentView = text
        addSubview(scroll)
        guard code else { return }
        let padding = MarkdownAttributed.blockPadding
        text.textContainerInset = NSSize(width: padding, height: padding)
        language.font = .systemFont(ofSize: NSFont.preferredFont(forTextStyle: .caption1).pointSize, weight: .medium)
        language.textColor = MacColor.textSecondary
        language.lineBreakMode = .byTruncatingTail
        addSubview(language)
        rule.boxType = .custom
        rule.borderWidth = 0
        rule.fillColor = MacColor.hairline
        addSubview(rule)
        copyButton.isBordered = false
        copyButton.imagePosition = .imageOnly
        copyButton.contentTintColor = MacColor.textTertiary
        copyButton.refusesFirstResponder = true
        copyButton.target = self
        copyButton.action = #selector(copyClicked(_:))
        copyButton.toolTip = String(localized: "Copy code")
        showCopy(done: false)
        addSubview(copyButton)
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("not from a nib") }

    override var isFlipped: Bool { true }
    override var wantsUpdateLayer: Bool { true }

    override func viewDidChangeEffectiveAppearance() {
        super.viewDidChangeEffectiveAppearance()
        needsDisplay = true
    }

    override func updateLayer() {
        effectiveAppearance.performAsCurrentDrawingAppearance {
            layer?.backgroundColor = MacColor.elevated.cgColor
        }
    }

    func show(code block: MarkdownAttributed.CodeBlock?) {
        code = block?.code ?? ""
        // The same header as iOS's `CodeBlock`: the fence's language, "text" when it names none.
        language.stringValue = CodeColours.label(block?.language)
    }

    /// Lays the block out inside its frame, for text of this size.
    func place(content: CGSize) {
        guard isCode else {
            scroll.frame = bounds
            text.frame = NSRect(x: 0, y: 0, width: max(content.width, bounds.width), height: content.height)
            scroll.scrollsSideways = content.width > bounds.width
            keepScrollInside(width: content.width)
            return
        }
        let header = MarkdownAttributed.codeHeader
        let side = MarkdownAttributed.blockPadding
        rule.frame = NSRect(x: 0, y: header, width: bounds.width, height: 1)
        scroll.frame = NSRect(x: 0, y: header + 1, width: bounds.width, height: bounds.height - header - 1)
        let wide = content.width + side * 2
        text.frame = NSRect(x: 0, y: 0, width: max(wide, bounds.width), height: scroll.frame.height)
        scroll.scrollsSideways = wide > bounds.width
        keepScrollInside(width: wide)
        let button = NSSize(width: Design.Space.s24 + Design.Space.s12, height: header)
        copyButton.frame = NSRect(x: bounds.width - Design.Space.s4 - button.width, y: 0, width: button.width,
                                  height: button.height)
        language.sizeToFit()
        let height = language.frame.height
        language.frame = NSRect(x: side, y: (header - height) / 2, width: max(0, copyButton.frame.minX - side * 2),
                                height: height)
    }

    /// A block that got narrower or wider (the documents opened beside the chat) keeps its text in view: never a scroll
    /// past either end of it.
    private func keepScrollInside(width: CGFloat) {
        let clip = scroll.contentView
        let x = min(max(clip.bounds.minX, 0), max(0, width - bounds.width))
        guard clip.bounds.minX != x else { return }
        clip.scroll(to: NSPoint(x: x, y: clip.bounds.minY))
        scroll.reflectScrolledClipView(clip)
    }

    @objc private func copyClicked(_ sender: Any?) {
        UXControlLog.used("copy_code", title: nil, at: UXPlace(file: #fileID, line: #line, function: #function))
        Clipboard.copy(code)
        showCopy(done: true)
        copied?.cancel()
        copied = Task { [weak self] in
            try? await Task.sleep(for: .seconds(1.5))
            guard !Task.isCancelled else { return }
            self?.showCopy(done: false)
        }
    }

    /// Copy, or a check for a moment.
    private func showCopy(done: Bool) {
        let size = NSFont.preferredFont(forTextStyle: .footnote).pointSize
        copyButton.image = NSImage(systemSymbolName: done ? "checkmark" : "doc.on.doc", accessibilityDescription: nil)?
            .withSymbolConfiguration(.init(pointSize: size, weight: .regular))
        copyButton.setAccessibilityLabel(done ? String(localized: "Copied") : String(localized: "Copy code"))
    }
}

/// A block's sideways scroll. The wheel moves it only along its own axis: a gesture that starts up or down goes on to
/// the feed, whole, so a long chat scrolls past a wide table without catching on it. Its text fades at an edge with more
/// beyond it, since an overlay scroller only shows while scrolling.
final class MessageBlockScrollView: NSScrollView {
    var scrollsSideways = false {
        didSet { if scrollsSideways != oldValue { updateFade() } }
    }
    private(set) var passing = false
    private let fade = CAGradientLayer()

    override init(frame: NSRect) {
        super.init(frame: frame)
        wantsLayer = true
        fade.startPoint = CGPoint(x: 0, y: 0.5)
        fade.endPoint = CGPoint(x: 1, y: 0.5)
        contentView.postsBoundsChangedNotifications = true
        NotificationCenter.default.addObserver(self, selector: #selector(clipMoved(_:)),
                                               name: NSView.boundsDidChangeNotification, object: contentView)
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("not from a nib") }

    override func scrollWheel(with event: NSEvent) {
        if event.phase == .began || (event.phase == [] && event.momentumPhase == []) {
            passing = !scrollsSideways || abs(event.scrollingDeltaY) >= abs(event.scrollingDeltaX)
        }
        if passing {
            nextResponder?.scrollWheel(with: event)
        } else {
            super.scrollWheel(with: event)
        }
    }

    override func layout() {
        super.layout()
        updateFade()
    }

    @objc private func clipMoved(_ note: Notification) {
        updateFade()
    }

    private func updateFade() {
        guard scrollsSideways, let width = documentView?.frame.width, bounds.width > 0 else {
            layer?.mask = nil
            return
        }
        let x = contentView.bounds.minX
        let edge = min(Design.Space.s24 / bounds.width, 0.5)
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        fade.frame = bounds
        fade.locations = [0, NSNumber(value: Double(edge)), NSNumber(value: Double(1 - edge)), 1]
        let opaque = CGColor(gray: 0, alpha: 1), clear = CGColor(gray: 0, alpha: 0)
        fade.colors = [x > 1 ? clear : opaque, opaque, opaque, x + bounds.width < width - 1 ? clear : opaque]
        layer?.mask = fade
        CATransaction.commit()
    }
}

/// A text view of a message. The ↩ Reply button and the selection's end of life are the message's (`MessageNSView`).
final class MessageNSTextView: NSTextView {
    weak var message: MessageNSView?

    /// The selected text, trimmed; nil when nothing is selected.
    var selectedText: String? {
        let range = selectedRange()
        guard range.length > 0, NSMaxRange(range) <= (string as NSString).length else { return nil }
        let text = (string as NSString).substring(with: range).trimmingCharacters(in: .whitespacesAndNewlines)
        return text.isEmpty ? nil : text
    }

    /// Command-click on a link opens it in a tab behind, Option-click in a window of its own: NSTextView takes both for
    /// a selection and never asks its delegate about the link. A web link held with Command still opens in the browser.
    override func mouseDown(with event: NSEvent) {
        if LinkClick.of(event.modifierFlags) != .tab, let (link, index) = link(at: event),
           let coordinator = message?.coordinator {
            // Followed when the button comes up on the same link, as a plain click is: a drag off it opens nothing
            while let next = window?.nextEvent(matching: [.leftMouseUp, .leftMouseDragged]) {
                guard next.type == .leftMouseUp else { continue }
                guard let (upLink, _) = self.link(at: next), (upLink as AnyObject).isEqual(link) else { return }
                if !coordinator.follow(link, flags: event.modifierFlags) { super.clicked(onLink: link, at: index) }
                return
            }
            return
        }
        super.mouseDown(with: event)
    }

    /// The link under the event's point, and the index of the character it is on; nil off a link or past a line's end.
    func link(at event: NSEvent) -> (Any, Int)? {
        guard let window, let storage = textStorage, storage.length > 0 else { return nil }
        let screen = window.convertPoint(toScreen: event.locationInWindow)
        let index = characterIndex(for: screen)
        guard index != NSNotFound, index < storage.length,
              let link = storage.attribute(.link, at: index, effectiveRange: nil) else { return nil }
        // characterIndex(for:) gives the nearest character, also for a point beside the text: the click must be on it
        let rect = firstRect(forCharacterRange: NSRange(location: index, length: 1), actualRange: nil)
        guard rect.insetBy(dx: -2, dy: -2).contains(screen) else { return nil }
        return (link, index)
    }

    override func menu(for event: NSEvent) -> NSMenu? {
        message?.selectedBeforeMenu = selectedText != nil
        return super.menu(for: event)
    }

    override func resignFirstResponder() -> Bool {
        let resigned = super.resignFirstResponder()
        if resigned { message?.keyboardLeft() }
        return resigned
    }

    /// At the end of a live resize (the documents sliding open) AppKit brings the selection into view, which scrolled a
    /// code block by itself, past its first letters. Only the operator scrolls.
    override func viewDidEndLiveResize() {
        let clip = enclosingScrollView?.contentView
        let origin = clip?.bounds.origin
        super.viewDidEndLiveResize()
        if let clip, let origin, clip.bounds.origin != origin {
            clip.scroll(to: origin)
            enclosingScrollView?.reflectScrolledClipView(clip)
        }
    }

    // The feed scrolls, not the message: a wheel over the text goes on to the feed (or the block's sideways scroll).
    override func scrollWheel(with event: NSEvent) {
        nextResponder?.scrollWheel(with: event)
    }
}

#if DEBUG
extension MessageBlockView {
    /// What the script driver logs of a block.
    var driveDescription: String {
        let clip = subviews.compactMap { $0 as? NSScrollView }.first
        let document = clip?.documentView
        return "frame \(Int(frame.width))x\(Int(frame.height)) text \(Int(document?.frame.width ?? 0))x\(Int(document?.frame.height ?? 0)) at \(Int(clip?.contentView.bounds.minX ?? 0))"
    }

    var drivePassing: Bool { subviews.compactMap { $0 as? MessageBlockScrollView }.first?.passing ?? false }
    var driveText: NSView? { subviews.compactMap { ($0 as? NSScrollView)?.documentView }.first }

    func scrollSideways(to x: CGFloat) {
        guard let scroll = subviews.compactMap({ $0 as? NSScrollView }).first else { return }
        scroll.contentView.scroll(to: NSPoint(x: x, y: 0))
        scroll.reflectScrolledClipView(scroll.contentView)
    }
}
#endif
